"""Pin actual inbox mistakes and the uncertainty/cost boundaries."""
from datetime import datetime
from app.mailbox.models import MailMessage, Triage, TriagedMail
from app.mailbox.rules import analyze
from app.mailbox.ai_review import MailReviewer, should_review
from app.mailbox.database import MailDatabase, row_to_item


def test_live_hyundai_receipt_is_not_rejection():
    mail = MailMessage(uid=1, from_email="no-reply@example.com", body=(
        "Thank you for your interest in employment at Hyundai Autoever America. "
        "If your qualifications match our needs, we will contact you to learn more about your fit in this position."
    ))
    result = analyze(mail)
    assert result.category == "RECEIVED"
    assert not should_review(mail, result)


def test_live_seneca_screening_is_an_action():
    mail = MailMessage(uid=2, body=(
        "Thank you for applying for the Systems Administrator II / SOC Helpdesk position! "
        "When you are ready, please click the button below: Start Screening"
    ))
    assert analyze(mail).category == "ASSESSMENT"


def test_live_micro1_recorded_interview_is_not_a_meeting():
    assert analyze(MailMessage(uid=3, body=(
        "This is a final reminder to complete your AI interview. Start interview"
    ))).category in ("ASSESSMENT", "INCOMPLETE")


def test_ai_cannot_hide_a_persons_invitation_or_one_its_subject_names():
    answer = {"category": "RECEIVED", "confidence": .99, "importance": 20, "summary": "No action", "action": ""}
    for triage in (
        Triage(category="INTERVIEW", score=92, person=True),
        Triage(category="ASSESSMENT", score=86, signals=["subject_invitation"]),
    ):
        before = triage.score
        result = MailReviewer.merge(triage, dict(answer))
        assert result.category in ("INTERVIEW", "ASSESSMENT") and result.score >= before
        assert "ai_category_refused:RECEIVED" in result.signals


def test_ai_needs_near_certainty_to_clear_a_template_false_alarm():
    unsure = MailReviewer.merge(Triage(category="INTERVIEW", score=92), {"category": "RECEIVED", "confidence": .85})
    assert unsure.category == "INTERVIEW" and unsure.score >= 92
    sure = MailReviewer.merge(Triage(category="INTERVIEW", score=92), {"category": "RECEIVED", "confidence": .98, "importance": 20})
    assert sure.category == "RECEIVED" and sure.score < 55


def test_ai_score_follows_the_category_it_settles_on():
    result = MailReviewer.merge(Triage(category="REVIEW", score=61), {"category": "ACCOUNT", "confidence": .9, "importance": 80})
    assert result.category == "ACCOUNT" and result.score < 55
    result = MailReviewer.merge(Triage(category="RECEIVED", score=15, signals=["suspect"]), {"category": "INTERVIEW", "confidence": .9, "importance": 30})
    assert result.category == "INTERVIEW" and result.score >= 85


def test_ai_keeps_a_meeting_score():
    result = MailReviewer.merge(Triage(category="MEETING", score=100), {
        "category": "MEETING", "confidence": .99, "importance": 60,
    })
    assert result.score == 100


def test_pending_retry_delay_and_visible_state_survive_database(tmp_path):
    db = MailDatabase(tmp_path / "mail.db")
    try:
        db.save(TriagedMail(MailMessage(uid=7, message_id="pending", uid_validity=1),
                           Triage(category="REVIEW", score=65, ai_pending=True)))
        assert 7 in db.known_uids("INBOX", 1, retry_minutes=120)
        assert 7 not in db.known_uids("INBOX", 1)
        assert row_to_item(db.load(["pending"])["pending"]).triage.ai_pending
    finally:
        db.close()


def test_exact_cache_requires_no_second_provider_call(tmp_path):
    class Model:
        key_available = True
    class Response:
        def json(self):
            return {"category": "INTERVIEW", "confidence": .95, "importance": 88}
    class Provider:
        calls = 0
        def complete(self, *args, **kwargs):
            self.calls += 1
            return Response()
    provider = Provider()
    reviewer = MailReviewer(model=Model(), provider=provider, cache_path=tmp_path / "cache.db")
    mail = MailMessage(uid=8, body="Please send your availability for an interview.")
    for _ in range(2):
        reviewer.review(mail, Triage(category="INTERVIEW", score=86))
    assert provider.calls == 1 and reviewer.last_cache_hit


def test_cancelled_calendar_is_never_a_missed_meeting():
    from app.mailbox.models import CalendarEvent
    result = analyze(MailMessage(uid=9, events=[CalendarEvent(
        start=datetime(2026, 9, 10, 12), method="CANCEL", summary="Interview")]),
        now=datetime(2026, 9, 14, 12))
    assert not result.missed
    assert "ics_cancelled" in result.signals


def test_different_requests_with_same_subject_are_not_hidden():
    from app.mailbox.report import collapse_duplicates
    rows = [TriagedMail(MailMessage(uid=n, subject="Application", from_email="hr@example.com", body=body),
                       Triage(category="ACTION", score=80))
            for n, body in enumerate(["Please upload your CV", "Please complete the assessment"])]
    assert len(collapse_duplicates(rows)) == 2


def test_german_apology_and_receipt_do_not_hide_direct_invitation():
    result = analyze(MailMessage(uid=11, body=(
        "Vielen Dank fur Ihre Bewerbung. Leider war ich krank. "
        "Wir mochten Sie einladen zu einem Vorstellungsgesprach.")))
    assert result.category == "INTERVIEW"
