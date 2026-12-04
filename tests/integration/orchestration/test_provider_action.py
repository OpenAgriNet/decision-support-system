from __future__ import annotations

from dss.core.forms.models import (
    ActionField,
    ActionSchema,
    FieldSource,
    FormContext,
)
from dss.core.planner.models import Failure
from dss.core.redaction.visibility import NOTHING_HELD
from dss.core.shared.models import ProviderAction, ProviderFailureKind
from dss.orchestration.provider_action import ProviderAnswer, call_provider_action
from dss.ports.invocation import ProviderCallFailedError
from tests.support.fakes import RecordingActionInvocation
from tests.support.providers import grievance_provider

PROVIDER = grievance_provider("pmfby-provider", "PMFBY")

PHONE = "9876543210"
VALUES = {"applicantMobile": PHONE, "grievance.description": "No payment yet."}


def _action(action: str) -> ActionSchema:
    return ActionSchema(
        context=FormContext(scheme="PMFBY", category="Grievance", action=action),
        must_send=(
            ActionField(
                path="scheme.code", source=FieldSource.FIXED, allowed_values=("PMFBY",)
            ),
            ActionField(path="provider.id", source=FieldSource.PROVIDER),
            ActionField(
                path="applicantMobile", source=FieldSource.FARMER, pii_class="contact"
            ),
            ActionField(
                path="grievance.description",
                source=FieldSource.FARMER,
                pii_class="freetext",
            ),
        ),
        jsonld={"@type": "openagrinet:Grievance"},
    )


SUPPORT = _action("support")
STATUS = _action("status")

FILED = {
    "applicantMobile": PHONE,
    "grievance": {"description": "No payment yet."},
    "case": {"ticketNo": "100626000099001"},
}


async def _call(action: ActionSchema, invocation: RecordingActionInvocation):
    return await call_provider_action(
        PROVIDER,
        action,
        VALUES,
        invocation=invocation,
        transaction_id="t1",
        visibility=NOTHING_HELD,
    )


async def test_the_body_holds_the_forms_values_and_the_provider() -> None:
    invocation = RecordingActionInvocation(FILED)

    await _call(SUPPORT, invocation)

    (call,) = invocation.calls
    assert call.action is ProviderAction.SUPPORT
    assert call.attributes == {
        "@type": "openagrinet:Grievance",
        "scheme": {"code": "PMFBY"},
        "provider": {"id": "pmfby-provider"},
        "applicantMobile": PHONE,
        "grievance": {"description": "No payment yet."},
    }


async def test_a_status_form_is_sent_with_status() -> None:
    invocation = RecordingActionInvocation(FILED)

    await _call(STATUS, invocation)

    (call,) = invocation.calls
    assert call.action is ProviderAction.STATUS


async def test_an_init_form_is_sent_with_init() -> None:
    invocation = RecordingActionInvocation(FILED)

    await _call(_action("init"), invocation)

    (call,) = invocation.calls
    assert call.action is ProviderAction.INIT


async def test_the_init_values_fill_what_waits_for_init() -> None:
    gated = SUPPORT.model_copy(
        update={
            "must_send": (
                *SUPPORT.must_send,
                ActionField(
                    path="challenge.response.value",
                    source=FieldSource.INIT,
                    pii_class="credential",
                ),
            )
        }
    )
    invocation = RecordingActionInvocation(FILED)

    await call_provider_action(
        PROVIDER,
        gated,
        VALUES,
        invocation=invocation,
        transaction_id="t1",
        visibility=NOTHING_HELD,
        init_values={"challenge.response.value": "1234"},
    )

    (call,) = invocation.calls
    assert call.attributes["challenge"] == {"response": {"value": "1234"}}


async def test_the_reply_loses_the_farmers_values() -> None:
    response = await _call(SUPPORT, RecordingActionInvocation(FILED))

    assert isinstance(response, ProviderAnswer)
    assert response.answer.provider_id == "pmfby-provider"
    assert response.answer.attributes == {"case": {"ticketNo": "100626000099001"}}


async def test_the_reply_s_marked_fields_reach_the_answer_as_tags_it_can_reveal() -> (
    None
):
    status = STATUS.model_copy(update={"marked_reply_paths": ("case.reply",)})
    replied = {"case": {"ticketNo": "T-1", "reply": "Paid on 2 Nov."}}

    response = await _call(status, RecordingActionInvocation(replied))

    assert isinstance(response, ProviderAnswer)
    tagged = response.answer.attributes
    assert tagged == {
        "case": {"ticketNo": "T-1", "reply": "«reply_status_case_reply_1»"}
    }
    assert response.visibility.reveal(tagged) == replied


async def test_a_failed_call_becomes_a_failure_with_its_kind_and_reason() -> None:
    refused = ProviderCallFailedError(
        "support",
        "openagrinet:Grievance",
        ProviderFailureKind.REFUSED,
        reason="No PMFBY application was found.",
        retry_after_seconds=120,
    )

    response = await _call(SUPPORT, RecordingActionInvocation(failure=refused))

    assert response == Failure(
        ask_id=0,
        capability="openagrinet:Grievance",
        kind=ProviderFailureKind.REFUSED,
        reason="No PMFBY application was found.",
        retry_after_seconds=120,
    )
