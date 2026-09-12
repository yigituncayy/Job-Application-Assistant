"""The HTTP contract, measured against a real local slow server, not an ATS stub."""
import multiprocessing
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from app.external.local_engine.ai.provider import UrllibTransport, ProviderTimeout, ProviderCancelled


@pytest.fixture
def server():
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            try:
                if self.path == "/headers":
                    time.sleep(2)
                self.send_response(429 if self.path == "/rate" else 503 if self.path == "/outage" else 200)
                self.send_header("Retry-After", "1")
                self.end_headers()
                if self.path == "/drip":
                    for _ in range(100):
                        self.wfile.write(b"x")
                        self.wfile.flush()
                        time.sleep(0.05)
                else:
                    self.wfile.write(b"ok")
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                pass

    http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=http.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{http.server_port}"
    http.shutdown()
    http.server_close()
    thread.join(timeout=2)


@pytest.mark.parametrize("path", ["/headers", "/drip"])
def test_total_deadline_stops_worker_and_next_call_is_independent(server, path):
    transport = UrllibTransport(disable_system_proxy=True)
    previous = {p.pid for p in multiprocessing.active_children()}
    started = time.monotonic()
    with pytest.raises(ProviderTimeout):
        transport.post(server + path, headers={}, body=b"{}", timeout=0.8)
    assert time.monotonic() - started < 1.8  # includes bounded Windows process cleanup
    assert {p.pid for p in multiprocessing.active_children()} == previous
    assert transport.post(server + "/ok", headers={}, body=b"{}", timeout=3).body == b"ok"


def test_cancellation_terminates_inflight_http(server):
    stop = threading.Event()
    timer = threading.Timer(0.4, stop.set)
    timer.start()
    try:
        with pytest.raises(ProviderCancelled):
            UrllibTransport().post(server + "/drip", headers={}, body=b"{}", timeout=5, cancel_event=stop)
    finally:
        timer.cancel()
        timer.join()


@pytest.mark.parametrize("path,status", [("/rate", 429), ("/outage", 503)])
def test_error_response_and_retry_after_survive_worker(server, path, status):
    result = UrllibTransport().post(server + path, headers={}, body=b"{}", timeout=3)
    assert result.status == status
    assert result.headers["retry-after"] == "1"


def test_coordinator_cancellation_reaches_provider_without_http(tmp_path):
    from app.external.local_engine.ai.config import AIConfig, ModelConfig
    from app.external.local_engine.ai.runtime import RecoveryCoordinator
    stop = threading.Event()
    stop.set()
    coordinator = RecoveryCoordinator(AIConfig(), project_root=tmp_path, cancel_event=stop)
    provider = coordinator._provider_factory()("test", ModelConfig(base_url="http://127.0.0.1:1", model="test"))
    with pytest.raises(ProviderCancelled):
        provider.complete([{"role": "user", "content": "test"}])
