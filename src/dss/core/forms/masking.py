"""Swaps the values a pack marks personal for tags, in a farmer's form and in a
provider's reply, so no model, span or log line sees them."""

from __future__ import annotations

import copy
import re
from collections.abc import Mapping
from dataclasses import dataclass

from dss.core.forms.models import (
    ActionSchema,
    FormContext,
    PiiClass,
    ValidSubmission,
)
from dss.core.forms.paths import set_at, value_at
from dss.core.redaction.visibility import TAG, Visibility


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
            path: _tag_for("reply", self.action, path, position)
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


def reply_marks_for(action: ActionSchema) -> ReplyMarks:
    return ReplyMarks(action=action.context.action, paths=action.marked_reply_paths)


def mask_pii_fields(valid: ValidSubmission) -> MaskedSubmission:
    pii_fields = {
        position: field
        for position, field in enumerate(valid.definition.fields, start=1)
        if field.pii_class is not None and field.name in valid.values
    }
    tags = {
        field.name: _pii_tag_for(valid.definition.context, field.name, position)
        for position, field in pii_fields.items()
    }
    credentials = frozenset(
        tags[field.name]
        for field in pii_fields.values()
        if field.pii_class == PiiClass.CREDENTIAL
    )
    return MaskedSubmission(
        submission=valid.model_copy(update={"values": {**valid.values, **tags}}),
        visibility=Visibility(
            values={tag: valid.values[name] for name, tag in tags.items()},
            credentials=credentials,
        ),
    )


def _pii_tag_for(context: FormContext, field_name: str, position: int) -> str:
    return _tag_for("form", context.action, field_name, position)


_CAMEL_BREAK = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")
_NOT_TAG_CHARACTER = re.compile(r"[^a-z0-9]+")


def _tag_for(source: str, action: str, field_name: str, position: int) -> str:
    # Named after the action and the field, so a log shows which field a tag
    # hides, and two forms or a form and a reply never share one.
    # Numbered by the field's place, so two names that read alike still differ.
    words = _CAMEL_BREAK.sub("_", field_name).lower()
    name = _NOT_TAG_CHARACTER.sub("_", words).strip("_")
    return f"«{source}_{action}_{name}_{position}»"
