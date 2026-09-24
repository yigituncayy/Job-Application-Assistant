"""The composed FormEngine.

The class is assembled from one mixin per responsibility.  Nothing here has
behaviour of its own: this file exists so the reader can see, in one screen,
every job the engine does and which file does it.
"""

from __future__ import annotations

from .core import FormEngineCore
from .extraction import FieldExtractionMixin
from .answers import AnswerSelectionMixin
from .agent import FieldAgentMixin
from .writing import FieldWriterMixin
from .field_state import FieldStateMixin
from .write_recovery import WriteRecoveryMixin
from .choice_writing import ChoiceWriterMixin
from .dropdowns import DropdownMixin
from .multi_select import MultiSelectMixin
from .autocomplete import AutocompleteMixin
from .phone import PhoneNumberMixin
from .repeatables import RepeatableSectionMixin
from .repeat_rows import RepeatRowsMixin
from .uploads import FileUploadMixin
from .validation import ValidationMixin
from .consents import ConsentMixin
from .rescue import FieldRescueMixin
from .filler import FormFillMixin


class FormEngine(
    FormEngineCore,
    FieldExtractionMixin,
    AnswerSelectionMixin,
    FieldAgentMixin,
    FieldWriterMixin,
    FieldStateMixin,
    WriteRecoveryMixin,
    ChoiceWriterMixin,
    MultiSelectMixin,
    DropdownMixin,
    AutocompleteMixin,
    PhoneNumberMixin,
    RepeatRowsMixin,
    RepeatableSectionMixin,
    FileUploadMixin,
    ValidationMixin,
    ConsentMixin,
    FieldRescueMixin,
    FormFillMixin,
):
    """DOM-driven form reader/filler shared by all ATS adapters.

    The engine always processes the first unanswered field in DOM order, fills
    it, rescans the page, and verifies the actual state before moving on. This
    prevents the previous failure mode where a radio click was attempted but the
    automation continued as if the answer had been accepted.
    """
