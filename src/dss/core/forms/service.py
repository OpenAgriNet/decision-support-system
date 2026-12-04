from __future__ import annotations

import copy
import re
from collections import Counter
from collections.abc import Callable, Container, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from uuid import uuid4

import yaml

from dss.core.channel.models import ClarificationText, ComposedAnswer
from dss.core.channel.service import answer_for_unserved_asks
from dss.core.forms.models import (
    ActionField,
    ActionSchema,
    ChallengeMethod,
    FailureExit,
    FieldDefinition,
    FieldError,
    FieldErrorCode,
    FieldErrorEntry,
    FieldKind,
    FieldRules,
    FieldSource,
    FieldValue,
    FlowEnding,
    FormActionOffer,
    FormAwaitingInit,
    FormBlock,
    FormContext,
    FormDefinition,
    FormDone,
    FormErrorBlock,
    FormErrors,
    FormRecords,
    FormSubmission,
    JsonScalar,
    MaskedReply,
    MaskedSubmission,
    PiiClass,
    TextChoice,
    UnknownForm,
    ValidSubmission,
)
from dss.core.forms.registry import FormLookup, FormRegistry
from dss.core.intent.models import Ask
from dss.core.planner.models import Failure
from dss.core.provider_discovery.models import DiscoveryResult, ProviderCapability
from dss.core.redaction.visibility import TAG, Visibility
from dss.core.schema_packs.models import SchemaPackFiles, SchemaPackSkipped
from dss.core.schema_packs.service import PACK_DEFECTS, is_api_pack
from dss.core.shared.models import (
    Cause,
    ProviderAction,
    ProviderFailureKind,
    TextBlock,
    TurnStatus,
)
from dss.core.shared.schema import resolve_schema

_ACTION_MAP = "x-oan-schema-by-action"
# A desk's catalog entry. Discovery reads it; nobody fills it in.
_CATALOG_ACTION = "catalog/publish"
_SCHEME_PATH = "scheme.code"
_PROVIDER_PREFIX = "provider."
_PII_MARK = "x-oan-pii"
_JSONLD = "x-jsonld"
# The pack does not mark which fields answer init yet; v2 packs will. Until
# then: PM-KISAN's init issues a `challenge` (an OTP), so what the farmer fills
# under it waits for init.
_INIT_PREFIX = "challenge."


@dataclass(frozen=True)
class _ParsedPack:
    pack_name: str
    schemas: tuple[ActionSchema, ...]


@dataclass(frozen=True)
class _Registration:
    schemas: tuple[ActionSchema, ...]
    skipped: tuple[SchemaPackSkipped, ...]


def offer_form(
    definition: FormDefinition, *, actions: tuple[FormActionOffer, ...] = ()
) -> FormBlock:
    """A new offer each call: two offers of one form type are two forms to
    fill in, and a submission names the offer it answers."""

    return FormBlock(form_id=uuid4().hex, form=definition, actions=actions)


def build_form_registry(packs: Sequence[SchemaPackFiles]) -> FormRegistry:
    """Never raises. A pack it cannot read is left out and named in
    ``skipped``. A catalog pack is ignored. Of two forms for one context, the
    first pack's wins."""

    pack_outcomes = tuple(_parse_api_pack_or_skip(pack) for pack in packs)
    parsed = tuple(o for o in pack_outcomes if isinstance(o, _ParsedPack))
    unreadable = tuple(o for o in pack_outcomes if isinstance(o, SchemaPackSkipped))
    registration = _register_first_per_context(parsed)
    return FormRegistry(
        registration.schemas, skipped=(*unreadable, *registration.skipped)
    )


def _parse_api_pack_or_skip(
    pack: SchemaPackFiles,
) -> _ParsedPack | SchemaPackSkipped | None:
    """None for a catalog pack: nothing is wrong with it, it holds no form."""

    try:
        if not is_api_pack(pack):
            return None
        return _ParsedPack(pack.pack_name, parse_api_pack(pack))
    except PACK_DEFECTS as exc:
        return SchemaPackSkipped(pack.pack_name, f"{type(exc).__name__}: {exc}")


def _register_first_per_context(parsed: Sequence[_ParsedPack]) -> _Registration:
    served: dict[FormContext, ActionSchema] = {}
    skipped: list[SchemaPackSkipped] = []
    for pack in parsed:
        for schema in pack.schemas:
            if schema.context in served:
                reason = f"{schema.context}: a form for this context exists"
                skipped.append(SchemaPackSkipped(pack.pack_name, reason))
            else:
                served[schema.context] = schema
    return _Registration(tuple(served.values()), tuple(skipped))


def parse_api_pack(pack: SchemaPackFiles) -> tuple[ActionSchema, ...]:
    """One ActionSchema per leaf, for every action but ``catalog/publish``.

    Raises ``ValueError``, ``KeyError``, ``TypeError`` or ``yaml.YAMLError``
    on a pack it cannot read — the same defects ``PACK_DEFECTS`` names.
    """

    try:
        return _read_pack(yaml.safe_load(pack.attributes_yaml))
    except (AttributeError, RecursionError) as exc:
        # A list where a mapping belongs fails on `.get`; a `$ref` cycle never
        # ends. Callers skip a bad pack on PACK_DEFECTS, which names neither.
        raise TypeError(f"malformed API pack {pack.pack_name}: {exc!r}") from exc


def _read_pack(document: dict) -> tuple[ActionSchema, ...]:
    schemas = document["components"]["schemas"]
    category = _find_category_name(schemas)
    root = schemas[category]
    served = _served_actions(root)
    jsonld = root.get(_JSONLD)
    if not isinstance(jsonld, dict) or "@type" not in jsonld:
        raise ValueError(
            f"{category}: {_JSONLD} must name the @type every call carries"
        )
    return tuple(
        schema
        for action, per_call_name in served.items()
        for schema in _read_action(
            schemas[per_call_name],
            action=action,
            category=category,
            jsonld=jsonld,
            document=document,
        )
    )


def _find_category_name(schemas: Mapping[str, dict]) -> str:
    roots = [name for name, schema in schemas.items() if _ACTION_MAP in schema]
    if len(roots) != 1:
        raise ValueError(f"expected one schema with {_ACTION_MAP}, found {len(roots)}")
    return roots[0]


def _served_actions(root: dict) -> dict[str, str]:
    return {
        action: per_call_name
        for action, per_call_name in root[_ACTION_MAP].items()
        if action != _CATALOG_ACTION
    }


def _read_action(
    per_call: dict, *, action: str, category: str, jsonld: dict, document: dict
) -> tuple[ActionSchema, ...]:
    return tuple(
        _read_leaf(
            leaf_ref, action=action, category=category, jsonld=jsonld, document=document
        )
        for leaf_ref in per_call["oneOf"]
    )


def _read_leaf(
    leaf_ref: dict, *, action: str, category: str, jsonld: dict, document: dict
) -> ActionSchema:
    leaf = _resolve(leaf_ref, document)
    must_send = tuple(
        _read_field(path, definition)
        for path in _must_send_paths(leaf)
        if (definition := _definition_at(leaf, path, document)) is not None
    )
    context = FormContext(
        scheme=_scheme_of(leaf, document), category=category, action=action
    )
    return ActionSchema(
        context=context,
        must_send=must_send,
        marked_reply_paths=_marked_reply_paths(leaf, document),
        jsonld=jsonld,
    )


def _must_send_paths(leaf: dict) -> list[str]:
    return _field_list(leaf["x-oan-fields"]["mustSend"], "mustSend")


def _marked_reply_paths(leaf: dict, document: dict) -> tuple[str, ...]:
    comes_back = _field_list(leaf["x-oan-fields"].get("comesBack", []), "comesBack")
    return tuple(
        path
        for path in comes_back
        if _PII_MARK in (_definition_at(leaf, path, document) or {})
    )


def _field_list(paths: object, key: str) -> list[str]:
    if not isinstance(paths, list):
        raise TypeError(f"{key} must be a list, got {type(paths).__name__}")
    return paths


def _definition_at(schema: dict, path: str, document: dict) -> dict | None:
    """The resolved schema at a dotted path, or ``None`` if the leaf does not
    declare it — a mustSend path only counts where properties declare it."""

    node = schema
    for segment in path.split("."):
        child = node.get("properties", {}).get(segment)
        if not isinstance(child, dict):
            return None
        node = _resolve(child, document)
    return node


def _scheme_of(leaf: dict, document: dict) -> str:
    definition = _definition_at(leaf, _SCHEME_PATH, document) or {}
    allowed = _allowed_values(definition)
    if len(allowed) != 1 or not isinstance(allowed[0], str):
        raise ValueError(f"leaf pins no single {_SCHEME_PATH}: {allowed}")
    return allowed[0]


def _read_field(path: str, definition: dict) -> ActionField:
    allowed = _allowed_values(definition)
    source = _source_of(path, allowed)
    if source is FieldSource.PROVIDER and path not in _PROVIDER_VALUES:
        # A pack defect, caught here so it stops the boot, not a filing.
        raise ValueError(f"{path}: no provider value to fill it from")
    return ActionField(
        path=path,
        source=source,
        allowed_values=allowed,
        pattern=_python_pattern(path, definition.get("pattern")),
        min_length=definition.get("minLength"),
        max_length=definition.get("maxLength"),
        pii_class=definition.get(_PII_MARK, {}).get("class"),
        format=definition.get("format"),
    )


def _python_pattern(path: str, pattern: str | None) -> str | None:
    """A pack writes ECMA 262; the DSS checks with Python's ``re``. A pattern
    the one cannot read fails the pack here, never a farmer's submission."""

    if pattern is None:
        return None
    try:
        re.compile(pattern)
    except re.error as exc:
        raise ValueError(
            f"{path}: pattern {pattern!r} is not Python syntax: {exc}"
        ) from exc
    return pattern


def _allowed_values(definition: dict) -> tuple[JsonScalar, ...]:
    if "enum" in definition:
        return tuple(definition["enum"])
    if "const" in definition:
        return (definition["const"],)
    return ()


def _source_of(path: str, allowed_values: tuple[JsonScalar, ...]) -> FieldSource:
    if len(allowed_values) == 1:
        return FieldSource.FIXED
    if path.startswith(_PROVIDER_PREFIX):
        return FieldSource.PROVIDER
    if path.startswith(_INIT_PREFIX):
        return FieldSource.INIT
    return FieldSource.FARMER


def _resolve(node: dict, document: dict) -> dict:
    # An API pack never points into another file, so there is no shared one.
    return resolve_schema(node, home=document, shared=None)


def validate_submission(
    submission: FormSubmission, forms: FormLookup
) -> ValidSubmission | FormErrors | UnknownForm:
    definition = forms.find(submission.context)
    if definition is None:
        return UnknownForm(context=submission.context)
    sent_twice = _names_sent_twice(submission.values)
    values = {value.name: value.value for value in submission.values}
    field_errors = (
        *_broken_rules(definition, values, skipping=sent_twice),
        *_errors_of(FieldErrorCode.DUPLICATE, sent_twice),
        *_errors_of(
            FieldErrorCode.UNKNOWN_FIELD,
            _names_not_on_the_form(definition, values, skipping=sent_twice),
        ),
    )
    if field_errors:
        return FormErrors(
            form_id=submission.form_id,
            context=submission.context,
            submission_id=submission.submission_id,
            definition=definition,
            field_errors=field_errors,
        )
    return ValidSubmission(
        definition=definition, submission_id=submission.submission_id, values=values
    )


def _errors_of(code: FieldErrorCode, names: Sequence[str]) -> tuple[FieldError, ...]:
    return tuple(FieldError(name=name, code=code) for name in names)


def _names_not_on_the_form(
    definition: FormDefinition, values: Mapping[str, str], *, skipping: Container[str]
) -> tuple[str, ...]:
    return tuple(
        name
        for name in values
        if name not in skipping and definition.field(name) is None
    )


def _names_sent_twice(values: Sequence[FieldValue]) -> tuple[str, ...]:
    sightings = Counter(value.name for value in values)
    return tuple(name for name, count in sightings.items() if count > 1)


def _broken_rules(
    definition: FormDefinition, values: Mapping[str, str], *, skipping: Container[str]
) -> tuple[FieldError, ...]:
    checked = (
        _first_broken_rule(field, values.get(field.name))
        for field in definition.fields
        if field.name not in skipping
    )
    return tuple(error for error in checked if error is not None)


def _is_off_pattern(rules: FieldRules, value: str) -> bool:
    # `search`, not `fullmatch`: JSON Schema patterns anchor themselves.
    return rules.pattern is not None and re.search(rules.pattern, value) is None


def _is_too_short(rules: FieldRules, value: str) -> bool:
    return rules.min_length is not None and len(value) < rules.min_length


def _is_too_long(rules: FieldRules, value: str) -> bool:
    return rules.max_length is not None and len(value) > rules.max_length


def _is_not_an_option(rules: FieldRules, value: str) -> bool:
    return bool(rules.options) and all(
        option.value != value for option in rules.options
    )


# Spec order for a value that is there: the first rule it breaks is reported.
_RULES: tuple[tuple[FieldErrorCode, Callable[[FieldRules, str], bool]], ...] = (
    (FieldErrorCode.PATTERN, _is_off_pattern),
    (FieldErrorCode.MIN_LENGTH, _is_too_short),
    (FieldErrorCode.MAX_LENGTH, _is_too_long),
    (FieldErrorCode.NOT_AN_OPTION, _is_not_an_option),
)


def _first_broken_rule(field: FieldDefinition, value: str | None) -> FieldError | None:
    if value is None or not value.strip():
        if field.rules.required:
            return FieldError(name=field.name, code=FieldErrorCode.REQUIRED)
        return None
    return next(
        (
            FieldError(name=field.name, code=code)
            for code, is_broken in _RULES
            if is_broken(field.rules, value)
        ),
        None,
    )


# Select values are the pack's own options, and a date is digits and dashes:
# nothing in either to moderate.
_TYPED_KINDS = frozenset({FieldKind.TEXT, FieldKind.TEXTAREA})


def free_text_of(valid: ValidSubmission) -> tuple[str, ...]:
    return tuple(
        valid.values[field.name]
        for field in valid.definition.fields
        if field.pii_class is None
        and field.kind in _TYPED_KINDS
        and field.name in valid.values
    )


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


def mask_reply_pii(
    attributes: Mapping[str, object], *, marked_paths: tuple[str, ...], action: str
) -> MaskedReply:
    """``attributes`` with each marked value swapped for a tag. Run after
    concealing: a value the farmer typed comes back already a tag, and keeps it."""

    values = {
        path: value
        for path in marked_paths
        if _is_maskable(value := _value_at(attributes, path))
    }
    tags = {
        path: _tag_for("reply", action, path, position)
        for position, path in enumerate(marked_paths, start=1)
        if path in values
    }
    masked = copy.deepcopy(dict(attributes))
    for path, tag in tags.items():
        _set_at(masked, path, tag)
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


_CAMEL_BREAK = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")
_NOT_TAG_CHARACTER = re.compile(r"[^a-z0-9]+")


def _pii_tag_for(context: FormContext, field_name: str, position: int) -> str:
    return _tag_for("form", context.action, field_name, position)


def _tag_for(source: str, action: str, field_name: str, position: int) -> str:
    # Named after the action and the field, so a log shows which field a tag
    # hides, and two forms or a form and a reply never share one.
    # Numbered by the field's place, so two names that read alike still differ.
    words = _CAMEL_BREAK.sub("_", field_name).lower()
    name = _NOT_TAG_CHARACTER.sub("_", words).strip("_")
    return f"«{source}_{action}_{name}_{position}»"


# What the audit record and the trace hold in place of a farmer's value.
WITHHELD = "[withheld]"


def withhold_values(submission: FormSubmission) -> FormSubmission:
    return submission.model_copy(
        update={
            "values": tuple(
                FieldValue(name=value.name, value=WITHHELD)
                for value in submission.values
            )
        }
    )


def answer_for_form_errors(
    errors: FormErrors, text: ClarificationText
) -> ComposedAnswer:
    return ComposedAnswer(
        content=(
            TextBlock(text=text.form_has_errors),
            form_error_block(errors, text),
        )
    )


def exit_with_form_back(cause: Cause, text: TextChoice) -> FailureExit:
    return FailureExit(TurnStatus.UNAVAILABLE, cause, text, hands_form_back=True)


def exit_with_text_only(cause: Cause, text: TextChoice) -> FailureExit:
    return FailureExit(TurnStatus.UNAVAILABLE, cause, text, hands_form_back=False)


INTERNAL_ERROR_EXIT = exit_with_text_only(Cause.INTERNAL, lambda text: text.went_wrong)

_FIRST_CALL_EXITS: Mapping[
    ProviderAction, Mapping[ProviderFailureKind, FailureExit]
] = {
    ProviderAction.SUPPORT: {
        ProviderFailureKind.NOT_SENT: exit_with_form_back(
            Cause.PROVIDER_UNAVAILABLE, lambda text: text.not_filed
        ),
        ProviderFailureKind.REFUSED: exit_with_form_back(
            Cause.PROVIDER_REJECTED, lambda text: text.not_filed_rejected
        ),
        ProviderFailureKind.OUTCOME_UNKNOWN: exit_with_text_only(
            Cause.PROVIDER_OUTCOME_UNKNOWN, lambda text: text.outcome_unknown
        ),
        ProviderFailureKind.UNAUTHORISED: INTERNAL_ERROR_EXIT,
    },
    ProviderAction.STATUS: {
        ProviderFailureKind.NOT_SENT: exit_with_form_back(
            Cause.PROVIDER_UNAVAILABLE, lambda text: text.status_not_checked
        ),
        ProviderFailureKind.REFUSED: exit_with_form_back(
            Cause.PROVIDER_REJECTED, lambda text: text.status_not_found
        ),
        ProviderFailureKind.OUTCOME_UNKNOWN: exit_with_form_back(
            Cause.PROVIDER_UNAVAILABLE, lambda text: text.status_not_checked
        ),
        ProviderFailureKind.UNAUTHORISED: INTERNAL_ERROR_EXIT,
    },
    ProviderAction.INIT: {
        ProviderFailureKind.NOT_SENT: exit_with_form_back(
            Cause.PROVIDER_UNAVAILABLE, lambda text: text.init_not_sent
        ),
        ProviderFailureKind.REFUSED: exit_with_form_back(
            Cause.PROVIDER_REJECTED, lambda text: text.init_rejected
        ),
        ProviderFailureKind.OUTCOME_UNKNOWN: exit_with_form_back(
            Cause.PROVIDER_UNAVAILABLE, lambda text: text.init_not_sent
        ),
        ProviderFailureKind.UNAUTHORISED: INTERNAL_ERROR_EXIT,
    },
}


def end_for_failed_call(
    submission: FormSubmission,
    failure: Failure,
    text: ClarificationText,
    *,
    action: ProviderAction,
) -> FlowEnding:
    return _end_from_exit(
        submission,
        _FIRST_CALL_EXITS[action][failure.kind],
        text,
        retry_after_seconds=failure.retry_after_seconds,
    )


def end_for_init_without_challenge(
    submission: FormSubmission, text: ClarificationText
) -> FlowEnding:
    return _end_from_exit(
        submission,
        _FIRST_CALL_EXITS[ProviderAction.INIT][ProviderFailureKind.REFUSED],
        text,
        retry_after_seconds=None,
    )


def cause_for_failed_init(kind: ProviderFailureKind) -> Cause:
    return _FIRST_CALL_EXITS[ProviderAction.INIT][kind].cause


def _end_from_exit(
    submission: FormSubmission,
    failure_exit: FailureExit,
    text: ClarificationText,
    *,
    retry_after_seconds: int | None,
) -> FlowEnding:
    message = answer_with_text(failure_exit.text(text))
    if not failure_exit.hands_form_back:
        return FlowEnding(
            status=failure_exit.status, cause=failure_exit.cause, answer=message
        )
    return FlowEnding(
        status=failure_exit.status,
        cause=failure_exit.cause,
        answer=ComposedAnswer(
            content=(
                *message.content,
                FormErrorBlock(
                    form_id=submission.form_id,
                    context=submission.context,
                    submission_id=submission.submission_id,
                ),
            )
        ),
        retry_after_seconds=retry_after_seconds,
    )


def answer_with_form(offer: FormBlock, text: str) -> ComposedAnswer:
    return ComposedAnswer(content=(TextBlock(text=text), offer))


def end_for_form_errors(errors: FormErrors, text: ClarificationText) -> FlowEnding:
    return FlowEnding(
        status=TurnStatus.REQUIRES_INPUT,
        cause=Cause.INVALID_INPUT,
        answer=answer_for_form_errors(errors, text),
    )


def end_for_unknown_form(text: ClarificationText) -> FlowEnding:
    return FlowEnding(
        status=TurnStatus.REQUIRES_INPUT,
        cause=Cause.INVALID_INPUT,
        answer=answer_for_unknown_form(text),
    )


def end_for_invalid_form(
    checked: FormErrors | UnknownForm, text: ClarificationText
) -> FlowEnding:
    if isinstance(checked, FormErrors):
        return end_for_form_errors(checked, text)
    return end_for_unknown_form(text)


def end_for_already_filed(text: ClarificationText) -> FlowEnding:
    return FlowEnding(
        status=TurnStatus.REJECTED,
        cause=Cause.ALREADY_FILED,
        answer=answer_with_text(text.already_filed),
    )


def end_for_no_provider(ask: Ask, text: ClarificationText) -> FlowEnding:
    return FlowEnding(
        status=TurnStatus.NO_MATCH,
        cause=None,
        answer=answer_for_unserved_asks((ask,), text),
    )


def answer_for_unknown_form(text: ClarificationText) -> ComposedAnswer:
    return ComposedAnswer(content=(TextBlock(text=text.unknown_form),))


def answer_with_text(text: str) -> ComposedAnswer:
    return ComposedAnswer(content=(TextBlock(text=text),))


def form_error_block(errors: FormErrors, text: ClarificationText) -> FormErrorBlock:
    return FormErrorBlock(
        form_id=errors.form_id,
        context=errors.context,
        submission_id=errors.submission_id,
        fields=tuple(
            _error_entry(error, errors.definition.field(error.name), text)
            for error in errors.field_errors
        ),
    )


_TEMPLATE_FOR: Mapping[FieldErrorCode, Callable[[ClarificationText], str]] = {
    FieldErrorCode.REQUIRED: lambda text: text.field_required,
    FieldErrorCode.PATTERN: lambda text: text.field_pattern,
    FieldErrorCode.MIN_LENGTH: lambda text: text.field_min_length,
    FieldErrorCode.MAX_LENGTH: lambda text: text.field_max_length,
    FieldErrorCode.NOT_AN_OPTION: lambda text: text.field_not_an_option,
    FieldErrorCode.DUPLICATE: lambda text: text.field_duplicate,
    FieldErrorCode.UNKNOWN_FIELD: lambda text: text.field_unknown,
}


def _error_entry(
    error: FieldError, field: FieldDefinition | None, text: ClarificationText
) -> FieldErrorEntry:
    # A name the form does not have has no label; the farmer sees the name.
    label = field.label if field is not None else ""
    rules = field.rules if field is not None else FieldRules()
    message = _TEMPLATE_FOR[error.code](text).format(
        label=label or error.name, min=rules.min_length, max=rules.max_length
    )
    return FieldErrorEntry(name=error.name, label=label, error=message)


# What a `provider.*` path is filled from: the chosen provider, as discovery
# returned it.
_PROVIDER_VALUES: Mapping[str, Callable[[ProviderCapability], str]] = {
    "provider.id": lambda provider: provider.provider_id,
    "provider.descriptor.name": lambda provider: provider.provider_name,
}


def build_action_attributes(
    schema: ActionSchema,
    provider: ProviderCapability,
    values: Mapping[str, str],
    *,
    init_values: Mapping[str, str] | None = None,
) -> dict:
    """The body of one call, every `mustSend` path filled by its source: the
    pack's fixed values, the chosen provider, the farmer's form, and what the
    farmer typed once init had run."""

    _check_init_values(schema, init_values)
    sources = _Sources(provider, values, init_values or {})
    body: dict = dict(schema.jsonld)
    for field in schema.must_send:
        _set_at(body, field.path, _value_for(field, sources))
    return body


def _check_init_values(
    schema: ActionSchema, init_values: Mapping[str, str] | None
) -> None:
    # A programming error, never a farmer's: the form path picks the call.
    if schema.needs_init() and init_values is None:
        raise ValueError(f"{schema.context} needs the init values")
    if not schema.needs_init() and init_values is not None:
        raise ValueError(f"{schema.context} needs no init values")


@dataclass(frozen=True)
class _Sources:
    provider: ProviderCapability
    farmer_values: Mapping[str, str]
    init_values: Mapping[str, str]


def _value_for(field: ActionField, sources: _Sources) -> JsonScalar:
    match field.source:
        case FieldSource.FIXED:
            return field.allowed_values[0]
        case FieldSource.PROVIDER:
            return _PROVIDER_VALUES[field.path](sources.provider)
        case FieldSource.FARMER:
            return sources.farmer_values[field.path]
        case FieldSource.INIT:
            return sources.init_values[field.path]


def without_farmer_values(
    attributes: Mapping[str, object], schema: ActionSchema
) -> dict:
    """A provider's reply less the paths the farmer filled in. The pack says
    a provider echoes them back; the ticket and the rest are what the turn keeps,
    so no typed value reaches the composer or a trace."""

    kept = copy.deepcopy(dict(attributes))
    for field in (*schema.request_fields(), *schema.init_fields()):
        _delete_at(kept, field.path)
    return kept


def _delete_at(body: dict, path: str) -> None:
    *parents, leaf = path.split(".")
    nodes = [body]
    for segment in parents:
        child = nodes[-1].get(segment)
        if not isinstance(child, dict):
            return
        nodes.append(child)
    nodes[-1].pop(leaf, None)
    # An emptied parent is dropped too: `grievance: {}` would read as a value.
    for segment, node in zip(reversed(parents), reversed(nodes[:-1]), strict=True):
        if not nodes[nodes.index(node) + 1]:
            node.pop(segment, None)


def _set_at(body: dict, path: str, value: JsonScalar) -> None:
    *parents, leaf = path.split(".")
    node = body
    for segment in parents:
        node = node.setdefault(segment, {})
    node[leaf] = value


def candidates_for_scheme(
    candidates: Sequence[ProviderCapability], scheme_code: str
) -> tuple[ProviderCapability, ...]:
    """The desks that advertise the form's scheme. Discovery indexes every
    grievance desk under one `@type`, so the scheme is told apart here, in
    code, before the model sees any candidate."""

    return tuple(
        candidate
        for candidate in candidates
        if _value_at(candidate.advertised, _SCHEME_PATH) == scheme_code
    )


def discovery_for_scheme(
    discovery: DiscoveryResult, scheme_code: str
) -> DiscoveryResult:
    return discovery.with_each_ask(
        lambda ask: ask.with_capabilities(
            candidates_for_scheme(ask.capabilities, scheme_code)
        )
    )


def _value_at(body: Mapping[str, object], path: str) -> object:
    node: object = body
    for segment in path.split("."):
        if not isinstance(node, Mapping):
            return None
        node = node.get(segment)
    return node


def clear_awaiting_init_record(forms: FormRecords) -> FormRecords:
    return {
        form_id: entry
        for form_id, entry in forms.items()
        if not isinstance(entry, FormAwaitingInit)
    }


def find_awaiting_init(
    forms: FormRecords, init_context: FormContext
) -> FormAwaitingInit | None:
    return next(
        (
            entry
            for entry in forms.values()
            if isinstance(entry, FormAwaitingInit)
            and _is_same_flow(entry, init_context)
        ),
        None,
    )


def _is_same_flow(entry: FormAwaitingInit, init_context: FormContext) -> bool:
    details_context = entry.submission.context
    return (details_context.scheme, details_context.category) == (
        init_context.scheme,
        init_context.category,
    )


def is_done(forms: FormRecords, form_id: str) -> bool:
    return isinstance(forms.get(form_id), FormDone)


def with_form_done(forms: FormRecords, submission: FormSubmission) -> FormRecords:
    done = FormDone(submission=withhold_values(submission))
    return {**forms, submission.form_id: done}


def with_init_awaited(
    forms: FormRecords,
    submission: FormSubmission,
    *,
    provider: ProviderCapability,
    challenge_method: ChallengeMethod | None,
    now: datetime,
) -> FormRecords:
    waiting = FormAwaitingInit(
        submission=submission,
        provider=provider,
        challenge_method=challenge_method,
        awaited_at=now,
    )
    return {**forms, submission.form_id: waiting}
