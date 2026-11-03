"""AnswerLearning responsibilities of RecoveryCoordinator."""
from __future__ import annotations

import json
from dataclasses import field
from typing import Any
from .... import obs


class AnswerLearningMixin:
    @staticmethod
    def _bounded_ctx(raw: dict[str, Any] | None) -> dict[str, Any]:
        import json

        if not isinstance(raw, dict):
            return {}
        try:
            encoded = json.dumps(raw, ensure_ascii=False, default=str)
            if len(encoded) > 18_000:
                compact: dict[str, Any] = {}
                for key in ("personal", "preferences", "skills_years",
                            "work_experience", "education", "career_knowledge"):
                    value = raw.get(key)
                    if value not in (None, "", [], {}):
                        compact[key] = value
                return compact
            return json.loads(encoded)
        except Exception:
            return {}

    @staticmethod
    def _intent_bucket(
        field: Any, question: str = "", *, host: str = "", ats: str = ""
    ) -> str:
        """Negatif kanıt için kaba ama kararlı bir kova anahtarı."""
        from ..utils import canonical_key

        label = str(question or getattr(field, "label", "") or "")
        return "|".join((str(host or "").casefold(), str(ats or "").casefold(), canonical_key(label)[:80]))

    def record_rejected_answer(
        self,
        field: Any,
        answer: str,
        error: str,
        *,
        question: str = "",
        job_id: str = "",
        host: str = "",
        ats: str = "",
    ) -> None:
        """Formun reddettiği bir cevabı hatırla.

        Bugüne kadar reddedilen cevap hiçbir yere yazılmıyordu; aynı yanlış
        cevap bir sonraki sitede yeniden üretiliyordu. Bu, hata oranını düşüren
        en ucuz mekanizma.
        """
        answer = str(answer or "").strip()
        if not answer:
            return
        bucket = self._intent_bucket(field, question, host=host, ats=ats)
        entries = self._rejected_answers.setdefault(bucket, [])
        if any(e["answer"].casefold() == answer.casefold() for e in entries):
            return
        entries.append({"answer": answer[:200], "error": str(error or "")[:200]})
        del entries[:-5]  # son 5 yeter; prompt şişmesin
        # A structured plan cached before validation is now stale by definition.
        # Clear the tiny plan cache so the next repair sees the negative evidence
        # instead of replaying the same browser action.
        self._form_agent_plan_cache.clear()
        if self.memory is not None:
            try:
                from ..utils import options_signature

                options = list(getattr(field, "options", []) or [])
                reusable = bool(options) and str(getattr(field, "kind", "") or "").casefold() not in {
                    "password", "file", "textarea"
                }
                self.memory.record_field_feedback(
                    job_id=job_id,
                    host=host,
                    ats=ats,
                    canonical_question_key=self._intent_bucket(field, question).split("|")[-1],
                    label=str(question or getattr(field, "label", "") or ""),
                    field_kind=str(getattr(field, "kind", "") or ""),
                    options_signature=options_signature(options),
                    source="FORM_VALIDATION",
                    answer=answer,
                    status="REJECTED",
                    error=error,
                    reusable=reusable,
                )
            except Exception as exc:  # noqa: BLE001
                self.log(f"[AI-LEARN] rejected feedback write skipped: {type(exc).__name__}")
        self.log(f"[AI-LEARN] negatif kanıt: {answer[:60]} <- {str(error)[:80]}")

    def rejected_for(
        self, field: Any, question: str = "", *, host: str = "", ats: str = ""
    ) -> list[dict[str, str]]:
        bucket = self._intent_bucket(field, question, host=host, ats=ats)
        result = list(self._rejected_answers.get(bucket, []))
        if self.memory is not None:
            try:
                canonical = self._intent_bucket(field, question).split("|")[-1]
                for row in self.memory.rejected_field_answers(
                    canonical_question_key=canonical, host=host, ats=ats, limit=5
                ):
                    value = str(row["answer"] or "").strip()
                    if value and not any(
                        item["answer"].casefold() == value.casefold() for item in result
                    ):
                        result.append({
                            "answer": value,
                            "error": str(row["error"] or "")[:200],
                        })
            except Exception as _obs_exc:
                obs.swallowed(_obs_exc, "rejected_for")
        return result[-5:]

    def reusable_accepted_answer(self, field: Any, question: str = "") -> str | None:
        """THE ANSWER BANK: a choice already sent in a submitted application.

        field_feedback held 909 submission-proven, reusable answers and nothing
        read them -- only REJECTED rows were consulted. When the models are out
        of quota (most of the night of 2026-10-16) the same question went
        unanswered again. The most frequent proven answer for the same
        question and the same option set is used, unless it was ever rejected.
        """
        if self.memory is None:
            return None
        options = list(getattr(field, "options", []) or [])
        kind = str(getattr(field, "kind", "") or "").casefold()
        if not options or kind in {"password", "file", "textarea", "text", "email", "tel", "url", "number", "date"}:
            return None
        try:
            from collections import Counter
            from ..utils import options_signature

            label = str(question or getattr(field, "label", "") or "")
            # A STATUS IS READ, NEVER REMEMBERED. "Are you based in ?" was stored
            # with Yes after the page dropped the country from the label; reused
            # on another country's question it would be a false claim. Location,
            # legal standing and eligibility go through legal_claim, and a label
            # with a hole in it is not a question to copy an answer into.
            import re as _re
            if _re.search(r"\s[?:]\s*$|\(\s*\)|\[\s*\]", label) or _re.search(
                r"based in|located in|live in|living in|reside|relocat|commut|authori[sz]|eligib|permit|visa|"
                r"sponsor|citizen|nationalit|right to work|legally|work in (?:the )?(?:country|eu|uk|us)|"
                r"wohn|aufenthalt|arbeitserlaubnis|staatsangeh|residen|cittadinanz|permesso|nacionalidad",
                label, _re.I,
            ):
                return None
            try:
                from .legal_claim import read_legal_claim
                if read_legal_claim(label) is not None:
                    return None
            except Exception:  # noqa: BLE001
                pass
            # A RECORD IS READ, NEVER REMEMBERED EITHER. Marsh got "Yes" for
            # "employed by a government agency ... within the last 12 months?"
            # and for its procurement follow-up from an earlier wrong send
            # (2026-10-29). Employment ties, government, relatives, records
            # and "if so" follow-ups are not copied between employers.
            if _re.search(
                r"employ|worked|work for|government|state.owned|public official|relative|family|first in your|parent|sibling|spouse|"
                r"criminal|convict|clearance|licen[cs]e|degree|certif|conflict of interest|^\s*if (?:so|yes)\b",
                label, _re.I,
            ):
                return None
            canonical = self._intent_bucket(field, label).split("|")[-1]
            rows = self.memory.accepted_field_answers(
                canonical_question_key=canonical, options_signature=options_signature(options)
            )
            if not rows:
                return None
            rejected = {
                str(r["answer"] or "").strip().casefold()
                for r in self.memory.rejected_field_answers(canonical_question_key=canonical, limit=20)
            }
            votes = Counter(
                str(r["answer"] or "").strip() for r in rows
                if str(r["answer"] or "").strip() and str(r["answer"] or "").strip().casefold() not in rejected
            )
            if not votes:
                return None
            answer, count = votes.most_common(1)[0]
            # The answer must still be one of this control's options.
            from ..utils import find_option
            if find_option(answer, options) is None:
                return None
            return answer
        except Exception as exc:  # noqa: BLE001
            self.log(f"[AI-LEARN] answer bank lookup skipped: {type(exc).__name__}")
            return None

    def record_accepted_answer(
        self,
        field: Any,
        answer: str,
        meta: dict[str, Any] | None = None,
        *,
        job_id: str = "",
        host: str = "",
        ats: str = "",
    ) -> None:
        """Persist positive evidence and learn a narrow phrase->intent rule.

        A plan becomes reusable only after submission proof or an exact manual
        correction snapshot confirms it.
        Job-specific prose and profile/credential fields keep only a hashed
        audit event; their raw values are never learned as answers.
        """
        if self.memory is None:
            return
        meta = dict(meta or {})
        label = str(getattr(field, "label", "") or "")
        kind = str(getattr(field, "kind", "") or "").casefold()
        options = list(getattr(field, "options", []) or [])
        intent = str(meta.get("intent") or "").strip().upper()
        source = str(meta.get("source") or "FORM_ACCEPTED").strip().upper()
        evidence_level = str(meta.get("evidence_level") or "UNVERIFIED").strip().upper()
        if evidence_level not in {"SUBMISSION", "MANUAL_CONFIRMED"}:
            return
        reusable = bool(options) and kind not in {"password", "file", "textarea"}
        if intent.startswith("PROFILE_") or intent in {
            "CURRENT_COMPANY", "CURRENT_JOB_TITLE", "SALARY_EXPECTATION",
            "FREE_TEXT_MOTIVATION", "SENSITIVE_MANUAL",
            "VOLUNTARY_DEMOGRAPHICS", "UNKNOWN",
        }:
            reusable = False
        try:
            from ..utils import options_signature

            canonical = self._intent_bucket(field, label).split("|")[-1]
            self.memory.record_field_feedback(
                job_id=job_id,
                host=host,
                ats=ats,
                canonical_question_key=canonical,
                canonical_intent=intent,
                label=label,
                field_kind=kind,
                options_signature=options_signature(options),
                source=source,
                answer=str(answer or ""),
                status="ACCEPTED",
                confidence=float(meta.get("confidence") or 1.0),
                reusable=reusable,
                evidence_level=evidence_level,
            )
        except Exception as exc:  # noqa: BLE001
            self.log(f"[AI-LEARN] accepted feedback write skipped: {type(exc).__name__}")
            return

        # The accepted answer proves the semantic plan worked.  Learn only the
        # phrase meaning; future values still come from the applicant profile.
        # Measured on the live ai_repair.db: of 57 recorded feedback rows, 16
        # carried SUBMISSION/MANUAL_CONFIRMED evidence and then ZERO survived
        # this gate, so knowledge_rules stayed empty from the first day. Two
        # separate reasons, both wrong for what is being learned here:
        #
        #  * `reusable` requires the field to have options. But the rule stored
        #    is RULE_QUESTION_INTENT - a phrase-to-meaning mapping. Whether the
        #    ANSWER can be reused is a different question from whether the
        #    PHRASE's meaning can be learned; "What is your notice period?"
        #    teaches NOTICE_PERIOD whether or not "30 days" is reusable.
        #  * `source.startswith("AI")` never matched: the recorded sources are
        #    FORM_VALIDATION, MANUAL_CORRECTION, PROFILE and
        #    LOCAL_MEMORY_OR_PROFILE. A MANUAL_CORRECTION is in fact the
        #    strongest evidence there is - a human said what the phrase means.
        #
        # PROFILE_* stays excluded: identity fields are already answered
        # deterministically, so a rule for them adds noise and no capability.
        if (
            self.knowledge is not None
            and intent
            and intent not in {"UNKNOWN", "FREE_TEXT_MOTIVATION"}
            and not intent.startswith("PROFILE_")
            and (source.startswith("AI") or source == "MANUAL_CORRECTION")
        ):
            try:
                rule_id = self.knowledge.propose_intent_rule(
                    label=label,
                    canonical_intent=intent,
                    host_scope=host,
                    ats_scope=ats,
                    confidence=float(meta.get("confidence") or 0.9),
                )
                if rule_id:
                    self.knowledge.verify(rule_id)
                    self.log(f"[AI-LEARN] verified intent rule: {intent} scope={host}")
            except Exception as exc:  # noqa: BLE001
                self.log(f"[AI-LEARN] intent rule skipped: {type(exc).__name__}")
