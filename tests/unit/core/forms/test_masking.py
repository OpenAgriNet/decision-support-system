from __future__ import annotations

from collections.abc import Mapping

import pytest

from dss.core.forms.masking import ReplyMarks, mask_pii_fields
from dss.core.forms.models import (
    FieldDefinition,
    FieldKind,
    FieldValue,
    FormContext,
    FormDefinition,
    FormSubmission,
    PiiClass,
    ValidSubmission,
)
from dss.core.forms.service import validate_submission
from tests.support.grievance_pack import (
    PMFBY_STATUS,
    PMFBY_SUPPORT,
    PMKISAN_INIT,
    PMKISAN_STATUS,
    PMKISAN_SUPPORT,
    build_grievance_forms,
)

_KISAN_REST = {
    "grievance.category.code": "G001",
    "grievance.description": "My last installment has not come.",
}
_PMFBY_SUPPORT_VALUES = {
    "enrolmentId": "PMFBY-2024-000123",
    "applicantMobile": "9876543210",
    "cropYear": "2024",
    "season": "Kharif",
    "grievance.description": "Claim for the Kharif crop loss has not been paid.",
}


def _valid(context: FormContext, values: Mapping[str, str]) -> ValidSubmission:
    submission = FormSubmission(
        form_id="offer-1",
        context=context,
        submission_id="submission-1",
        values=tuple(
            FieldValue(name=name, value=value) for name, value in values.items()
        ),
    )
    valid = validate_submission(submission, build_grievance_forms())
    assert isinstance(valid, ValidSubmission)
    return valid


def test_every_marked_field_is_masked_whole_and_the_rest_kept() -> None:
    masked = mask_pii_fields(_valid(PMFBY_SUPPORT, _PMFBY_SUPPORT_VALUES))

    assert masked.submission.values == {
        "enrolmentId": "«form_support_enrolment_id_1»",
        "applicantMobile": "«form_support_applicant_mobile_2»",
        "cropYear": "2024",
        "season": "Kharif",
        "grievance.description": "«form_support_grievance_description_5»",
    }


def test_each_tag_holds_the_value_it_replaced() -> None:
    masked = mask_pii_fields(_valid(PMFBY_SUPPORT, _PMFBY_SUPPORT_VALUES))

    assert masked.visibility.values == {
        "«form_support_enrolment_id_1»": "PMFBY-2024-000123",
        "«form_support_applicant_mobile_2»": "9876543210",
        "«form_support_grievance_description_5»": (
            "Claim for the Kharif crop loss has not been paid."
        ),
    }


def test_the_init_response_is_masked() -> None:
    masked = mask_pii_fields(_valid(PMKISAN_INIT, {"challenge.response.value": "1234"}))

    assert masked.submission.values == {
        "challenge.response.value": "«form_init_challenge_response_value_1»"
    }
    assert masked.visibility.reveal(masked.submission.values) == {
        "challenge.response.value": "1234"
    }


def test_the_init_response_is_revealed_and_hidden_only_where_it_stands_alone() -> None:
    masked = mask_pii_fields(_valid(PMKISAN_INIT, {"challenge.response.value": "2026"}))
    tag = masked.submission.values["challenge.response.value"]

    reply = {"case": {"filedOn": "2026-11-02"}, "note": "OTP 2026 is wrong"}

    assert masked.visibility.conceal_body(reply) == {
        "case": {"filedOn": "2026-11-02"},
        "note": f"OTP {tag} is wrong",
    }
    revealed = masked.visibility.reveal(masked.submission.values)
    assert revealed == {"challenge.response.value": "2026"}


def test_two_fields_whose_names_read_alike_get_different_tags() -> None:
    fields = tuple(
        FieldDefinition(
            name=name, label=name, kind=FieldKind.TEXT, pii_class=PiiClass.CONTACT
        )
        for name in ("farmer.mobile", "farmerMobile")
    )
    valid = ValidSubmission(
        definition=FormDefinition(context=PMFBY_SUPPORT, fields=fields),
        submission_id="submission-1",
        values={"farmer.mobile": "9876543210", "farmerMobile": "9123456780"},
    )

    masked = mask_pii_fields(valid)

    tags = masked.submission.values
    assert tags["farmer.mobile"] != tags["farmerMobile"]
    assert masked.visibility.reveal(tags) == valid.values


def test_a_details_form_and_its_init_form_never_share_a_tag() -> None:
    init_field = FieldDefinition(
        name="enrolmentId", label="id", kind=FieldKind.TEXT, pii_class="identifier"
    )
    init = ValidSubmission(
        definition=FormDefinition(context=PMKISAN_INIT, fields=(init_field,)),
        submission_id="submission-2",
        values={"enrolmentId": "PMK1234567"},
    )
    details = _valid(PMKISAN_SUPPORT, {"enrolmentId": "PMK1234567"} | _KISAN_REST)

    init_tags = mask_pii_fields(init).visibility.values.keys()
    details_tags = mask_pii_fields(details).visibility.values.keys()

    assert not init_tags & details_tags


# The fields each form's pack marks with `x-oan-pii`: a mark that stops being
# read would let a farmer's value into the logs.
@pytest.mark.parametrize(
    ("context", "marked"),
    [
        (
            PMFBY_SUPPORT,
            {"enrolmentId", "applicantMobile", "grievance.description"},
        ),
        (PMFBY_STATUS, {"applicantMobile"}),
        (PMKISAN_SUPPORT, {"enrolmentId", "grievance.description"}),
        (PMKISAN_STATUS, {"enrolmentId"}),
        (PMKISAN_INIT, {"challenge.response.value"}),
    ],
    ids=["pmfby-support", "pmfby-status", "pmkisan-support", "pmkisan-status", "init"],
)
def test_the_grievance_pack_marks_these_fields(
    context: FormContext, marked: set[str]
) -> None:
    form = build_grievance_forms().find(context)
    assert form is not None

    assert {
        field.name for field in form.fields if field.pii_class is not None
    } == marked


MARKED_REPLY = ("enrolmentId", "grievance.description", "case.reply")


def test_marked_reply_fields_become_tags_the_answer_can_reveal() -> None:
    reply = {
        "enrolmentId": "MH1234567890",
        "grievance": {"description": "crop lost to rain"},
        "case": {"reply": "claim approved", "ticketNo": "T-9"},
    }

    masked = ReplyMarks(action="status", paths=MARKED_REPLY).mask(reply)

    assert masked.attributes == {
        "enrolmentId": "«reply_status_enrolment_id_1»",
        "grievance": {"description": "«reply_status_grievance_description_2»"},
        "case": {"reply": "«reply_status_case_reply_3»", "ticketNo": "T-9"},
    }
    assert masked.visibility.reveal(masked.attributes) == reply


def test_a_reply_value_already_a_tag_keeps_its_tag() -> None:
    reply = {"enrolmentId": "«form_support_enrolment_id_2»", "case": {}}

    masked = ReplyMarks(action="status", paths=MARKED_REPLY).mask(reply)

    assert masked.attributes == reply
    assert masked.visibility.values == {}


def test_two_actions_never_share_a_reply_tag() -> None:
    reply = {"enrolmentId": "MH1234567890"}

    init = ReplyMarks(action="init", paths=MARKED_REPLY).mask(reply)
    status = ReplyMarks(action="status", paths=MARKED_REPLY).mask(reply)

    assert init.attributes != status.attributes
