"""Which Easy Apply screen is the END of an application.

A run stopped with the application still on screen:

    Adım 3: REVIEW (%33)
      Başvuru gönderildi; başarı ekranı bekleniyor...
    Manuel müdahale gerekiyor: Gönderim sonrası başarı doğrulanamadı.

Nothing had been sent. LinkedIn parses the CV into "Work experience" and
"Education" cards and asks the applicant to confirm them; the values are
rendered as TEXT beside Edit and Remove buttons, so the screen holds no field
at all, and its button is Next. ``_detect_stage`` ended with

    # Alan kalmadıysa ve sağ altta birincil aksiyon varsa bu son özet ekranıdır.
    if self._find_action_button(root, "primary") is not None:
        return "REVIEW"

-- concluding "summary" from the ABSENCE of fields -- so ``_submit`` pressed
Next, announced the application as sent and waited ten seconds for a success
screen that was never coming. Twelve of the ``submit_unconfirmed`` captures in
``data/debug`` are this one screen.

The page settles it without any wording: LinkedIn stamps its own footer button
with what that button does. Taken verbatim from
``20260906_144953_285690_4457115017_submit_unconfirmed.html``::

    <button aria-label="Continue to next step" class="artdeco-button--primary"
            data-easy-apply-next-button=""
            data-live-test-easy-apply-next-button="" type="button">
      <span class="artdeco-button__text">Next</span></button>

An unmarked button is a real LinkedIn variant that has always worked, so a
missing marker must keep meaning "decide the old way" and never "not a submit".
"""

from __future__ import annotations

import pytest

from app.linkedin import APPLY_BUTTON_MARKERS, LinkedInApplyBot, ManualIntervention


class FakeButton:
    """A footer button carrying only the attributes LinkedIn puts on it."""

    def __init__(self, **attributes):
        self.attributes = {k.replace("_", "-"): v for k, v in attributes.items()}

    def get_attribute(self, name):
        return self.attributes.get(name)


class FakeCount:
    def __init__(self, n):
        self.n = n

    def count(self):
        return self.n


class FakeRoot:
    """Just enough of a Locator for _detect_stage to run without a browser."""

    def __init__(self, text="", fields=0, contact_inputs=0, unanswered=0):
        self.text = text
        self.fields = fields
        self.contact_inputs = contact_inputs
        self.unanswered = unanswered

    def inner_text(self):
        return self.text

    def locator(self, selector):
        if "email" in selector or "tel" in selector:
            return FakeCount(self.contact_inputs)
        if "radio" in selector and "type=\"radio\"" in selector.replace("'", '"'):
            return FakeCount(self.fields)
        return FakeCount(self.fields)

    def evaluate(self, _script):
        return self.unanswered


def bot_for(button, root_kwargs=None):
    bot = LinkedInApplyBot.__new__(LinkedInApplyBot)

    def marked(root, action):
        if button is None:
            return None
        declared = LinkedInApplyBot._declared_action(button)
        if not declared:
            return None
        return button if action in ("primary", declared) else None

    bot._marked_action_button = marked  # noqa: SLF001
    bot._find_action_button = lambda root, action: marked(root, action) or button
    return bot, FakeRoot(**(root_kwargs or {}))


#: The screen the operator hit: a confirm-your-details card, nothing to answer.
CARD_TEXT = (
    "Apply to American Iron & Metal (AIM) 50% Education School "
    "Anadolu Üniversitesi City – – Degree Lisans Derecesi 1 of 1 Add more"
)


class TestDeclaredAction:
    def test_each_marker_is_read(self):
        for action, attributes in APPLY_BUTTON_MARKERS:
            for attribute in attributes:
                button = FakeButton(**{attribute.replace("-", "_"): ""})
                assert LinkedInApplyBot._declared_action(button) == action

    def test_an_unmarked_button_declares_nothing(self):
        assert LinkedInApplyBot._declared_action(FakeButton()) == ""
        assert LinkedInApplyBot._declared_action(None) == ""


class TestStage:
    @pytest.mark.parametrize(
        "marker",
        ["data-easy-apply-next-button", "data-live-test-easy-apply-next-button"],
    )
    def test_a_next_marked_card_is_not_the_summary(self, marker):
        # The captured failure, twice over: no field on screen, button is Next.
        bot, root = bot_for(
            FakeButton(**{marker.replace("-", "_"): ""}),
            {"text": CARD_TEXT, "fields": 0},
        )
        assert bot._detect_stage(root) == "ADVANCE"

    def test_a_review_marked_card_is_not_the_summary_either(self):
        # 20260905_210812_..._4462846540: the same card at 75%, button "Review".
        # Pressing it walks to the summary; it does not send anything, so
        # waiting for a success screen fails exactly as the Next case did.
        bot, root = bot_for(
            FakeButton(data_live_test_easy_apply_review_button=""),
            {"text": CARD_TEXT, "fields": 0},
        )
        assert bot._detect_stage(root) == "ADVANCE"

    def test_the_submit_marked_screen_is_the_summary(self):
        bot, root = bot_for(
            FakeButton(data_live_test_easy_apply_submit_button=""),
            {"text": "Review your application", "fields": 0},
        )
        assert bot._detect_stage(root) == "REVIEW"

    def test_an_unmarked_screen_keeps_the_old_answer(self):
        # This variant exists and has always worked. A missing marker may not
        # become a reason to stop.
        bot, root = bot_for(FakeButton(), {"text": "Review your application"})
        assert bot._detect_stage(root) == "REVIEW"

    def test_review_wording_does_not_beat_a_next_button(self):
        bot, root = bot_for(
            FakeButton(data_easy_apply_next_button=""),
            {"text": "Review your application", "fields": 0},
        )
        assert bot._detect_stage(root) == "ADVANCE"

    def test_a_screen_with_fields_is_still_questions(self):
        bot, root = bot_for(
            FakeButton(data_live_test_easy_apply_review_button=""),
            {"text": "Additional Questions", "fields": 11, "unanswered": 7},
        )
        assert bot._detect_stage(root) == "QUESTIONS"


class TestTheButtonOutsideThePanel:
    def test_a_named_button_is_found_even_when_geometry_cannot(self):
        """A Work experience step with three cards is 1486px of content in an
        888px panel, so its Next button is 500px below the panel's bottom edge
        and the geometric pass filters it out -- the panel then has no action
        button at all. That is the whole reason the first fix did not take:
        the marker was being read off a button nobody could find.
        """
        bot = LinkedInApplyBot.__new__(LinkedInApplyBot)
        button = FakeButton(data_easy_apply_next_button="")
        seen = []

        class Root(FakeRoot):
            def locator(self, selector):
                if "data-easy-apply-next-button" in selector:
                    seen.append(selector)
                    return button
                return super().locator(selector)

        button.count = lambda: 1
        button.first = button
        button.is_visible = lambda: True
        button.is_enabled = lambda: True

        assert bot._marked_action_button(Root(), "primary") is button
        assert seen, "the marker must be looked up by selector, not by position"


class TestActionExists:
    def test_a_marked_button_answers_only_its_own_action(self):
        bot, root = bot_for(FakeButton(data_easy_apply_next_button=""))
        assert bot._action_exists(root, "next")
        assert not bot._action_exists(root, "review")
        assert not bot._action_exists(root, "submit")

    def test_an_unmarked_button_answers_every_action(self):
        # _find_action_button picks by position and colour; with no marker it
        # cannot tell them apart, and that is what every caller assumed.
        bot, root = bot_for(FakeButton())
        assert all(bot._action_exists(root, a) for a in ("next", "review", "submit"))


class TestSubmitGuard:
    @pytest.mark.parametrize(
        "attribute",
        ["data_easy_apply_next_button", "data_live_test_easy_apply_review_button"],
    )
    def test_submit_refuses_a_button_that_does_not_send(self, attribute, tmp_path):
        """However the screen was classified, Next is never a submission.

        Announcing "başvuru gönderildi" for a button that advances a step tells
        the operator an application went out that did not.
        """
        bot = LinkedInApplyBot.__new__(LinkedInApplyBot)
        bot.linkedin_cfg = {"auto_submit": True}
        bot._wait_for_apply_root = lambda timeout=0: object()
        bot._scroll_apply_surface_to_bottom = lambda root: None
        bot._uncheck_follow_company = lambda root: None
        bot._save_debug = lambda job_id, reason: f"{tmp_path}/{reason}.json"
        bot.page = type("P", (), {"wait_for_timeout": staticmethod(lambda ms: None)})()
        clicked = []
        bot._click = lambda button, name: clicked.append(name)
        bot._find_action_button = lambda root, action: FakeButton(**{attribute: ""})

        with pytest.raises(ManualIntervention) as caught:
            bot._submit(object(), "4457115017")

        assert "gönderilmedi" in str(caught.value)
        assert clicked == [], "a button that does not send must never be pressed"
