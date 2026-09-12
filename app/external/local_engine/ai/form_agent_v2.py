"""Compatibility facade for External Form Agent v2.

Implementations are split by responsibility: intent_*, option_matching,
semantic_*, and policy_*. Engine callers keep their existing import paths.
"""
from __future__ import annotations

from .intent_classification import (
    classify_intent,
    dependency_hint,
)
from .intent_history import (
    EMPLOYMENT_SECTION_HEADINGS,
    _COMPANY_SUFFIXES,
    _EDUCATION_ROW_KINDS,
    _EMPLOYER_RX,
    _EMPLOYMENT_ROW_KINDS,
    _FORMER_EMPLOYEE_MARKERS,
    _PRIOR_EMPLOYMENT_MARKERS,
    _PRIOR_EMPLOYMENT_QUESTION_MARKERS,
    _ROW_DATE_NOISE,
    _SCHOOL_RX,
    _company_tokens,
    _education_card_shape,
    _education_history_intent,
    _is_row_end_date,
    _is_row_start_date,
    _row_date_role,
    _work_history_intent,
    _worked_for_company,
    employment_card_context,
    refers_to_prior_employment,
)
from .intent_legal import (
    _FREE_MOVEMENT_CLAIMS,
    _PERMIT_NEED_VERBS,
    _PERMIT_NOUNS,
    _asks_whether_a_permit_is_needed,
    _claims_free_movement,
    _own_high_confidence_intent,
    answer_claims_unheld_citizenship,
    asks_citizenship_requirement,
    citizenship_meets_requirement,
    is_affirmative_answer,
    required_citizenship_tokens,
)
from .intent_profile import (
    _own_profile_intent,
)
from .option_matching import (
    DEMOGRAPHIC_SYNONYMS,
    MIN_REPORTED_EXPERIENCE_YEARS,
    _DEGREE_LEVEL_WORDS,
    _DEGREE_TOKEN_LEVELS,
    _FLUENT_RUNGS,
    _IMMEDIATE_WORDS,
    _LANGUAGE_LEVEL_ALIASES,
    _LANGUAGE_LEVEL_RUNGS,
    _NEGATION_RX,
    _NOTICE_UNIT_DAYS,
    _REQUIRED_DECORATION,
    _SENSITIVE_FACT_TOPICS,
    _availability_date,
    _country_aliases,
    _country_text_value,
    _degree_tokens,
    _explicit_sensitive_answer,
    _fact,
    _held_degree_level,
    _is_job_location_preference,
    _is_negative_phrase,
    _job_is_turkiye,
    _leading_boolean_option,
    _looks_like_salutation_options,
    _match_any,
    _notice_option_days,
    _option_degree_level,
    _options_are_boolean,
    _rank_sponsorship_option,
    _role_country_hint,
    _role_scope_covers_turkiye,
    _salary_period_amount,
    _salary_range_option,
    _shortest_notice_option,
    _stated_spellings,
    _strip_required_decoration,
    degree_option,
    ethnic_origin_option,
    language_level_option,
    level_is_fluent,
    looks_like_degree_options,
    looks_like_salutation_options,
    neutral_demographic_option,
    no_option,
    not_applicable_option,
    other_option,
    yes_option,
)
from .policy_rules import (
    policy_action,
)
from .semantic_base import (
    STRUCTURED_KINDS,
    _BOOL_INTENTS,
    _COUNTRY_INTENTS,
    _PROFILE_INTENTS,
    _contains_any,
    _norm_kind,
    _text,
    action_compatible,
    find_option,
    normalize_text,
)
from .semantic_guard import (
    is_boolean_intent,
    plan_from_profile_object,
    semantic_compatible,
)

from app.country_pay import COUNTRY_ALIASES as _EUROPE_COUNTRY_ALIASES
from app.country_pay import COUNTRY_ANNUAL_SALARY as _LOW_SALARY_ANNUAL
from app.country_pay import convert as _convert_currency
from app.country_pay import currency_in_question as _currency_in_question
from app.country_pay import hourly_from_annual as _hourly_from_annual
from app.country_pay import monthly_from_annual as _monthly_from_annual
