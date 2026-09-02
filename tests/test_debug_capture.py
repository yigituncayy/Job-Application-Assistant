"""A debug bundle has to contain the form, or the failure cannot be replayed.

`page.content()` is the MAIN frame alone. A Workday bundle opened the day
after the run that produced it held the job-posting chrome and not one input,
so the failure it was taken for could only be diagnosed on the live site --
and plenty of ATSes (SuccessFactors, iCIMS, embedded Greenhouse) put the whole
application in an iframe, where the same bundle is empty for a different
reason.

Served from a local port, so nothing here touches an employer.
"""

from __future__ import annotations

import http.server
import json
import shutil
import socketserver
import threading
from pathlib import Path

import pytest

playwright_api = pytest.importorskip("playwright.sync_api")

OUTER = """<!doctype html><html><body>
<h1>Careers</h1><p>Application below.</p>
<iframe src="inner.html" width="600" height="400" title="application"></iframe>
</body></html>"""

INNER = """<!doctype html><html><body>
<h2>Apply</h2>
<form>
  <label for="fn">First Name</label><input id="fn" name="first">
  <label for="ln">Last Name</label><input id="ln" name="last">
  <label for="em">Email</label><input id="em" type="email">
  <select id="country"><option>Select One</option><option>Türkiye</option></select>
  <textarea id="why"></textarea>
</form></body></html>"""


@pytest.fixture(scope="module")
def served(tmp_path_factory):
    root = tmp_path_factory.mktemp("site")
    (root / "outer.html").write_text(OUTER, encoding="utf-8")
    (root / "inner.html").write_text(INNER, encoding="utf-8")

    def handler(*args, **kwargs):
        return http.server.SimpleHTTPRequestHandler(*args, directory=str(root), **kwargs)

    with socketserver.TCPServer(("127.0.0.1", 0), handler) as httpd:
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{httpd.server_address[1]}"
        finally:
            httpd.shutdown()


@pytest.fixture(scope="module")
def bundle(served, tmp_path_factory):
    if shutil.which("node") is None and not _chromium_available():
        pytest.skip("no browser available")
    from app.external.local_engine.debug_capture import DebugCapture
    from app.external.local_engine.models import JobContext

    out = tmp_path_factory.mktemp("bundles")
    capture = DebugCapture(out)
    job = JobContext(job_id="capture-1", title="T", company="C", location="L")

    with playwright_api.sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        try:
            page = browser.new_page()
            page.goto(f"{served}/outer.html", wait_until="load")
            page.wait_for_timeout(250)
            path = capture.capture(page, job=job, stage="iframe_form")
        finally:
            browser.close()
    return path


def _chromium_available() -> bool:
    try:
        with playwright_api.sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            browser.close()
        return True
    except Exception:
        return False


def test_the_bundle_records_every_frame_and_its_control_count(bundle):
    meta = json.loads(bundle.read_text(encoding="utf-8"))
    frames = meta.get("frame_captures")
    assert frames, "a bundle with no frame record cannot say where the form was"
    assert frames[0]["controls"] == 0, "the outer page holds no form"
    inner = [frame for frame in frames[1:] if frame.get("controls")]
    assert inner, "the frame that held the form was not recorded"
    assert inner[0]["controls"] == 5


def test_the_form_itself_is_in_the_bundle(bundle):
    """The main HTML is empty here -- exactly the Workday capture's failure."""
    main_html = bundle.with_suffix(".html").read_text(encoding="utf-8", errors="replace")
    assert main_html.count("<input") == 0

    meta = json.loads(bundle.read_text(encoding="utf-8"))
    saved = [frame["html"] for frame in meta["frame_captures"] if frame.get("html")]
    assert saved, "no frame HTML was written"
    frame_html = (bundle.parent / saved[0]).read_text(encoding="utf-8", errors="replace")
    assert frame_html.count("<input") == 3
    assert "First Name" in frame_html and "Email" in frame_html


def test_an_empty_frame_is_not_written(bundle):
    """Only frames that actually hold controls earn a file."""
    meta = json.loads(bundle.read_text(encoding="utf-8"))
    for frame in meta["frame_captures"]:
        if not frame.get("controls"):
            assert "html" not in frame
