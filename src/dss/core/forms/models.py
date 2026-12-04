from __future__ import annotations

import copy
import json
import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from dss.core.channel.models import ClarificationText, ComposedAnswer
from dss.core.forms.paths import set_at, value_at
from dss.core.forms.tags import tag_for
from dss.core.provider_discovery.models import ProviderCapability
from dss.core.redaction.visibility import NOTHING_HELD, TAG, Visibility
from dss.core.shared.models import (
    Cause,
    MessageReference,
    OutputBlock,
    Role,
    TurnInput,
    TurnStatus,
)


class FormContext(BaseModel):
    """The form's type. Sent with the form, copied back with the submission."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    scheme: str
    category: str
    action: str

    # Pydantic adds the same hash to frozen models; declared so a type checker
    # sees a context can be a dict key.
    def __hash__(self) -> int:
        return hash((self.scheme, self.category, self.action))

    def __str__(self) -> str:
        return f"{self.scheme}/{self.category}/{self.action}"


class FieldKind(StrEnum):
    TEXT = "text"
    TEXTAREA = "textarea"
    SELECT = "select"
    SECRET = "secret"  # noqa: S105  # a kind of field, not a password
    DATE = "date"


class Option(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    value: str
    label: str


class FieldRules(BaseModel):
    """What the pack lets a client check before sending, and the DSS after."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    required: bool = False
    pattern: str | None = None
    min_length: int | None = None
    max_length: int | None = None
    options: tuple[Option, ...] = ()


class PiiClass(StrEnum):
    """The classes network-specs marks a field with (`x-oan-pii.class`)."""

    CONTACT = "contact"
    IDENTIFIER = "identifier"
    FREETEXT = "freetext"
    CREDENTIAL = "credential"


class FieldDefinition(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str  # the pack's path, e.g. "grievance.description"
    label: str
    kind: FieldKind
    rules: FieldRules = FieldRules()
    # A plain string, not `PiiClass`: a class this code does not know yet must
    # not make the pack unreadable.
    pii_class: str | None = None


class FormDefinition(BaseModel):
    """One form as the registry holds it, cut from one API schema pack for one
    action. ``fields`` are the farmer's; the catalog supplies the rest."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    context: FormContext
    fields: tuple[FieldDefinition, ...]

    @classmethod
    def from_fields(
        cls, context: FormContext, fields: Iterable[ActionField]
    ) -> FormDefinition:
        return cls(
            context=context, fields=tuple(_to_form_field(field) for field in fields)
        )

    def field(self, name: str) -> FieldDefinition | None:
        return next((field for field in self.fields if field.name == name), None)

    def with_label(self, name: str, label: str) -> FormDefinition:
        fields = tuple(
            field.model_copy(update={"label": label}) if field.name == name else field
            for field in self.fields
        )
        return self.model_copy(update={"fields": fields})


type JsonScalar = str | int | float | bool


class FieldSource(StrEnum):
    """Who supplies a path's value on the call, and when."""

    FIXED = "fixed"
    PROVIDER = "provider"
    FARMER = "farmer"
    # The farmer too, but only once init has run: it answers what init
    # issued, e.g. an OTP.
    INIT = "init"


class ActionField(BaseModel):
    """One mustSend path of a leaf, and what the pack says about its value."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    path: str
    source: FieldSource
    # The pack's `enum`, or its `const` alone, with JSON's own types kept.
    allowed_values: tuple[JsonScalar, ...] = ()
    pattern: str | None = None
    min_length: int | None = None
    max_length: int | None = None
    pii_class: str | None = None
    # Any JSON Schema format; only some become a kind.
    format: str | None = None


class ActionSchema(BaseModel):
    """What one call needs in its attributes, read from one leaf of an API
    pack. ``must_send`` keeps the leaf's order."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    context: FormContext
    must_send: tuple[ActionField, ...]
    # The `comesBack` paths the pack marks personal, hidden from the model.
    marked_reply_paths: tuple[str, ...] = ()
    # The pack's `x-jsonld`: the `@context` and `@type` every call carries.
    jsonld: Mapping[str, str] = {}

    @property
    def reply_marks(self) -> ReplyMarks:
        return ReplyMarks(action=self.context.action, paths=self.marked_reply_paths)

    def needs_init(self) -> bool:
        return bool(self.init_fields())

    def request_fields(self) -> tuple[ActionField, ...]:
        return self._fields_from(FieldSource.FARMER)

    def init_fields(self) -> tuple[ActionField, ...]:
        return self._fields_from(FieldSource.INIT)

    def _fields_from(self, source: FieldSource) -> tuple[ActionField, ...]:
        return tuple(field for field in self.must_send if field.source is source)


# Above this a farmer is writing prose, not filling in a value. Our number: the
# pack gives no layout hints.
_LONGEST_ONE_LINE_ANSWER = 255
# Only formats a client can draw as their own input. A date-time or uri input
# may send a value the pack's pattern refuses, so those stay text.
_KIND_FOR_FORMAT: Mapping[str, FieldKind] = {"date": FieldKind.DATE}
# camelCase, an acronym before a word (`PMKISANId`), letters before digits.
_WORD_BREAK = re.compile(
    r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])|(?<=[A-Za-z])(?=[0-9])"
)


def _to_form_field(field: ActionField) -> FieldDefinition:
    kind = _kind_for(field)
    return FieldDefinition(
        name=field.path,
        label=_label_for(field.path),
        kind=kind,
        rules=FieldRules(
            required=True,
            pattern=field.pattern,
            min_length=field.min_length,
            max_length=field.max_length,
            options=tuple(_option_for(value) for value in field.allowed_values),
        ),
        pii_class=field.pii_class,
    )


def _kind_for(field: ActionField) -> FieldKind:
    if field.pii_class == PiiClass.CREDENTIAL:
        return FieldKind.SECRET
    if field.allowed_values:
        return FieldKind.SELECT
    if field.format and (kind := _KIND_FOR_FORMAT.get(field.format)):
        return kind
    if field.max_length is not None and field.max_length > _LONGEST_ONE_LINE_ANSWER:
        return FieldKind.TEXTAREA
    return FieldKind.TEXT


def _option_for(value: JsonScalar) -> Option:
    # Written as JSON writes it, so `true` stays `true`, not Python's `True`.
    text = value if isinstance(value, str) else json.dumps(value)
    return Option(value=text, label=text)


def _label_for(path: str) -> str:
    """``"grievance.description"`` → "Grievance description". The pack has no
    titles yet."""

    words = " ".join(
        word if word.isupper() else word.lower()
        for segment in path.split(".")
        for word in _WORD_BREAK.split(segment)
    )
    return words[:1].upper() + words[1:]


class FormActionName(StrEnum):
    RESEND_INIT = "resend_init"


class FormActionOffer(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    name: FormActionName
    label: str


class FormBlock(OutputBlock):
    """One offer of a form to one farmer. ``form_id`` names the offer, not the
    form's type; ``form.context`` does that."""

    form_id: str
    form: FormDefinition
    actions: tuple[FormActionOffer, ...] = ()


class FieldValue(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str
    value: str


class FormSubmission(TurnInput):
    form_id: str
    context: FormContext
    submission_id: str
    values: tuple[FieldValue, ...]


class FormAction(TurnInput):
    """A button the farmer pressed on an offered form. Carries no values."""

    form_id: str
    context: FormContext
    name: FormActionName
    action_id: str


class FieldErrorCode(StrEnum):
    REQUIRED = "required"
    PATTERN = "pattern"
    MIN_LENGTH = "min_length"
    MAX_LENGTH = "max_length"
    NOT_AN_OPTION = "not_an_option"
    DUPLICATE = "duplicate"
    UNKNOWN_FIELD = "unknown_field"


class FieldError(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str
    code: FieldErrorCode


class FormErrors(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    form_id: str
    context: FormContext
    submission_id: str
    definition: FormDefinition
    field_errors: tuple[FieldError, ...] = ()


class UnknownForm(BaseModel):
    """A submission for a context nobody serves: there is no form to hand back."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    context: FormContext


class ValidSubmission(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    definition: FormDefinition
    submission_id: str
    values: Mapping[str, str]


class FieldErrorEntry(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str
    label: str
    error: str


class FormErrorBlock(OutputBlock):
    """Tells the UI the form is still the farmer's."""

    form_id: str
    context: FormContext
    submission_id: str
    fields: tuple[FieldErrorEntry, ...] = ()


# How a form flow's turn ends when no answer is composed from evidence.
class FlowEnding(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    status: TurnStatus
    cause: Cause | None
    answer: ComposedAnswer
    retry_after_seconds: int | None = None


type TextChoice = Callable[[ClarificationText], str]


@dataclass(frozen=True)
class FailureExit:
    status: TurnStatus
    cause: Cause
    text: TextChoice
    hands_form_back: bool


@dataclass(frozen=True)
class MaskedSubmission:
    submission: ValidSubmission  # every PII field's value swapped for its tag
    visibility: Visibility  # tag → real value


@dataclass(frozen=True)
class MaskedReply:
    attributes: Mapping[str, object]  # every marked value swapped for its tag
    visibility: Visibility  # tag → real value


@dataclass(frozen=True)
class ReplyMarks:
    """The fields a pack marks personal in one action's reply."""

    action: str
    paths: tuple[str, ...] = ()

    def mask(self, attributes: Mapping[str, object]) -> MaskedReply:
        """``attributes`` with each marked value swapped for a tag. Run after
        concealing: a value the farmer typed comes back already a tag, and
        keeps it."""

        values = {
            path: value
            for path in self.paths
            if _is_maskable(value := value_at(attributes, path))
        }
        tags = {
            path: tag_for("reply", self.action, path, position)
            for position, path in enumerate(self.paths, start=1)
            if path in values
        }
        masked = copy.deepcopy(dict(attributes))
        for path, tag in tags.items():
            set_at(masked, path, tag)
        return MaskedReply(
            attributes=masked,
            visibility=Visibility(
                values={tag: str(values[path]) for path, tag in tags.items()}
            ),
        )


def _is_maskable(value: object) -> bool:
    if isinstance(value, str):
        return bool(value) and TAG.fullmatch(value) is None
    return isinstance(value, int | float) and not isinstance(value, bool)


# A call whose pack marks nothing in its reply: masking leaves it as it came.
NO_REPLY_MARKS = ReplyMarks(action="")


class ActionReply(BaseModel):
    """What the provider sent back for one call: the attributes the pack
    lists under `comesBack`, concealed like any provider text, and the fields
    the pack marks swapped for the tags ``visibility`` holds."""

    model_config = ConfigDict(extra="forbid", frozen=True, arbitrary_types_allowed=True)

    attributes: Mapping[str, object]
    visibility: Visibility = NOTHING_HELD


class FormReference(MessageReference):
    """A form a prior message carried, by its ids only. Whether it was
    offered or submitted is the message's role; the fields and values are
    not kept."""

    form_id: str
    context: FormContext
    submission_id: str | None = None
    # Which wire item carried it: the DSS's own `form_error` reply is not an
    # offer, and must not read as one.
    item: FormItem = "form"

    def prompt_note(self, role: Role) -> str:
        return _FORM_NOTE[(self.item, role)]


type FormItem = Literal["form", "form_error", "form_action"]

# The assistant offers a form or hands one back; the farmer submits one.
_FORM_NOTE: Mapping[tuple[FormItem, Role], str] = {
    ("form", "assistant"): "a form was offered",
    ("form", "user"): "a form was submitted",
    ("form_error", "assistant"): "a form was handed back with errors",
    ("form_error", "user"): "a form was handed back with errors",
    # Only a farmer presses one; an app echoing it under the assistant must
    # not break the turn.
    ("form_action", "assistant"): "a button on a form was pressed",
    ("form_action", "user"): "a button on a form was pressed",
}


class ChallengeMethod(StrEnum):
    OTP = "OTP"


class FormStatus(StrEnum):
    AWAITING_INIT = "awaiting_init"  # init succeeded; the init form is out
    DONE = "done"  # filed or read; nothing more expected


class FormAwaitingInit(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    status: Literal[FormStatus.AWAITING_INIT] = FormStatus.AWAITING_INIT
    submission: FormSubmission  # raw; validated again on read
    provider: ProviderCapability  # where init went
    # Defaulted: an entry saved before this field existed still reads.
    challenge_method: ChallengeMethod | None = None
    # Set each time the entry waits for init again, so the session is saved
    # and its time to live starts over.
    awaited_at: datetime


class FormDone(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    status: Literal[FormStatus.DONE] = FormStatus.DONE
    # Values withheld: a done form is only ever looked up, never sent again.
    submission: FormSubmission


type FormEntry = Annotated[FormAwaitingInit | FormDone, Field(discriminator="status")]


# Details forms by form_id; DONE entries stay until the TTL.
type FormRecords = Mapping[str, FormEntry]
