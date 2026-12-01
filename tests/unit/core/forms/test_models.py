from __future__ import annotations

import pytest

from dss.core.forms.models import (
    ActionField,
    ActionSchema,
    FieldDefinition,
    FieldKind,
    FieldRules,
    FieldSource,
    FormBlock,
    FormContext,
    FormDefinition,
    Option,
)
from dss.core.shared.models import Claim, TurnFinished, TurnOutcome, TurnStatus

_PMFBY_GRIEVANCE = FormContext(scheme="PMFBY", category="Grievance", action="support")
_PHONE = FieldDefinition(
    name="applicantPhone",
    label="Phone used at enrolment",
    kind=FieldKind.TEXT,
    rules=FieldRules(required=True, pattern=r"^[6-9][0-9]{9}$"),
)
_GRIEVANCE_FORM = FormDefinition(context=_PMFBY_GRIEVANCE, fields=(_PHONE,))


def test_form_contexts_with_the_same_type_are_equal() -> None:
    """A registry keys on the context, so two of the same type must collide."""
    other = FormContext(scheme="PMFBY", category="Grievance", action="support")

    assert other == _PMFBY_GRIEVANCE
    assert len({_PMFBY_GRIEVANCE, other}) == 1


def test_form_block_is_a_reply_block() -> None:
    block = FormBlock(form_id="8f3c", form=_GRIEVANCE_FORM)

    claim = Claim(content=block)

    assert claim.content == block


def test_finished_turn_serialises_a_form_block() -> None:
    """Content is typed by the base block, so without SerializeAsAny a form
    would dump as an empty object."""
    block = FormBlock(form_id="8f3c", form=_GRIEVANCE_FORM)
    outcome = TurnOutcome(status=TurnStatus.REQUIRES_INPUT, confidence=80)

    dumped = TurnFinished(outcome=outcome, content=(block,)).model_dump()

    assert dumped["content"][0]["form"]["fields"][0]["name"] == "applicantPhone"


def test_select_field_carries_its_options() -> None:
    seasons = (
        Option(value="Kharif", label="Kharif"),
        Option(value="Rabi", label="Rabi"),
    )

    season = FieldDefinition(
        name="season",
        label="Season",
        kind=FieldKind.SELECT,
        rules=FieldRules(required=True, options=seasons),
    )

    assert season.rules.options == seasons


def test_form_definition_finds_a_field_by_name() -> None:
    assert _GRIEVANCE_FORM.field("applicantPhone") == _PHONE
    assert _GRIEVANCE_FORM.field("cropYear") is None


def _farmer(path: str, **rules: object) -> ActionField:
    return ActionField(path=path, source=FieldSource.FARMER, **rules)


def _schema(*fields: ActionField) -> ActionSchema:
    return ActionSchema(context=_PMFBY_GRIEVANCE, must_send=fields)


def _form_of(*fields: ActionField) -> FormDefinition:
    return FormDefinition.from_fields(_PMFBY_GRIEVANCE, fields)


def test_the_request_fields_are_the_farmer_fields_in_order() -> None:
    schema = _schema(
        ActionField(
            path="informationMode",
            source=FieldSource.FIXED,
            allowed_values=("OnDemand",),
        ),
        ActionField(path="provider.id", source=FieldSource.PROVIDER),
        _farmer("enrolmentId"),
        _farmer("cropYear"),
    )

    assert [field.path for field in schema.request_fields()] == [
        "enrolmentId",
        "cropYear",
    ]


def test_a_form_is_built_from_the_fields_it_is_given() -> None:
    form = FormDefinition.from_fields(
        _PMFBY_GRIEVANCE, (_farmer("enrolmentId"), _farmer("cropYear"))
    )

    assert form.context == _PMFBY_GRIEVANCE
    assert [field.name for field in form.fields] == ["enrolmentId", "cropYear"]


def test_form_field_carries_the_pack_rules_and_is_required() -> None:
    form = _form_of(
        _farmer("enrolmentId", pattern="^[A-Z0-9]+$", min_length=10, max_length=30)
    )

    assert form.fields[0].rules == FieldRules(
        required=True, pattern="^[A-Z0-9]+$", min_length=10, max_length=30
    )


def test_a_field_with_allowed_values_is_a_select_of_them() -> None:
    form = _form_of(_farmer("season", allowed_values=("Kharif", "Rabi")))

    season = form.fields[0]

    assert season.kind is FieldKind.SELECT
    assert season.rules.options == (
        Option(value="Kharif", label="Kharif"),
        Option(value="Rabi", label="Rabi"),
    )


def test_an_option_that_is_not_text_is_written_as_json() -> None:
    form = _form_of(_farmer("isUrgent", allowed_values=(True, False)))

    assert [option.value for option in form.fields[0].rules.options] == [
        "true",
        "false",
    ]


@pytest.mark.parametrize(
    ("max_length", "kind"),
    [
        (2000, FieldKind.TEXTAREA),
        (256, FieldKind.TEXTAREA),
        (255, FieldKind.TEXT),
        (30, FieldKind.TEXT),
        (None, FieldKind.TEXT),
    ],
)
def test_a_long_answer_is_a_textarea(max_length: int | None, kind: FieldKind) -> None:
    form = _form_of(_farmer("value", max_length=max_length))

    assert form.fields[0].kind is kind


def test_options_make_a_select_however_long_the_answer() -> None:
    form = _form_of(_farmer("value", allowed_values=("a",), max_length=2000))

    assert form.fields[0].kind is FieldKind.SELECT


def test_a_date_with_no_pattern_is_checked_as_iso() -> None:
    """A client that draws no date input falls back on the pattern alone."""
    form = _form_of(_farmer("filedOn", format="date"))

    assert form.fields[0].rules.pattern == "^[0-9]{4}-[0-9]{2}-[0-9]{2}$"


def test_a_pack_pattern_wins_over_the_date_default() -> None:
    form = _form_of(_farmer("filedOn", format="date", pattern="^2024-[0-9]{2}$"))

    assert form.fields[0].rules.pattern == "^2024-[0-9]{2}$"


@pytest.mark.parametrize(
    ("rules", "kind"),
    [
        ({"format": "date"}, FieldKind.DATE),
        ({"format": "date", "max_length": 2000}, FieldKind.DATE),
        ({"format": "date", "allowed_values": ("2024-01-01",)}, FieldKind.SELECT),
        ({"format": "date", "pii_class": "credential"}, FieldKind.SECRET),
        ({"format": "date-time"}, FieldKind.TEXT),
        ({"format": "uri"}, FieldKind.TEXT),
    ],
)
def test_only_a_date_format_draws_its_own_input(
    rules: dict[str, object], kind: FieldKind
) -> None:
    form = _form_of(_farmer("value", **rules))

    assert form.fields[0].kind is kind


@pytest.mark.parametrize(
    ("path", "label"),
    [
        ("cropYear", "Crop year"),
        ("applicantMobile", "Applicant mobile"),
        ("grievance.description", "Grievance description"),
        ("case.ticketNo", "Case ticket no"),
        ("aadhaarOTP", "Aadhaar OTP"),
        ("PMKISANId", "PMKISAN id"),
        ("use2FA", "Use 2 FA"),
    ],
)
def test_the_label_is_the_path_in_words(path: str, label: str) -> None:
    assert _form_of(_farmer(path)).fields[0].label == label


def test_init_fields_are_kept_apart_from_the_request_fields() -> None:
    otp = ActionField(path="challenge.response.value", source=FieldSource.INIT)
    schema = _schema(_farmer("enrolmentId"), otp)

    assert [field.path for field in schema.request_fields()] == ["enrolmentId"]
    assert schema.init_fields() == (otp,)
    assert schema.needs_init()


def test_a_schema_with_no_init_fields_needs_no_init() -> None:
    assert not _schema(_farmer("enrolmentId")).needs_init()


def test_a_credential_is_a_secret_field() -> None:
    form = _form_of(_farmer("challenge.response.value", pii_class="credential"))

    assert form.fields[0].kind is FieldKind.SECRET
