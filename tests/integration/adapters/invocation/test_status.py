"""Contract tests for the `/status` call: the envelope a case's attributes ride
in, the reply they come back in, and how a failed read is reported."""

from __future__ import annotations

import json
import logging
from collections.abc import Callable

import httpx
import pytest

from dss.adapters.invocation.client import (
    HttpCapabilityInvocation,
    build_status_request,
)
from dss.core.forms.masking import ReplyMarks
from dss.core.redaction.visibility import Visibility
from dss.core.shared.models import ProviderFailureKind
from dss.ports.invocation import ProviderCallFailedError
from tests.support.providers import build_capability

SENDER_ID = "seeker-network-vistaar.da.gov.in"

PROVIDER = build_capability(
    provider_id="pmfby",
    provider_name="PMFBY Grievance Portal",
    capability="openagrinet:Grievance",
    resource_id="res:pmfby:grievance",
    bpp_id="provider-network-vistaar.da.gov.in",
    bpp_uri="https://provider-network-vistaar.da.gov.in/oan",
    observed_categories=("Grievance",),
)

# The pack's read-case example, `pmfby-on-demand-read-case.json`.
ATTRIBUTES = {
    "@type": "openagrinet:Grievance",
    "informationMode": "OnDemand",
    "scheme": {"code": "PMFBY", "name": "Pradhan Mantri Fasal Bima Yojana"},
    "applicantMobile": "9876543210",
    "case": {"ticketNo": "100626000099001"},
}


def test_the_attributes_ride_on_the_first_commitment() -> None:
    """On `status` the pack names `commitmentAttributes` as the container,
    beside the desk's one thin resource."""

    request = build_status_request(
        PROVIDER,
        ATTRIBUTES,
        resource_id="res:pmfby:grievance",
        contract_id="c0ffee00-0000-4000-8000-000000000001",
        sender_id=SENDER_ID,
        message_id="7d41b9e0-52a6-4c18-8b73-1e9f0a4c6d22",
        transaction_id="9f2c1a8e-4b70-4d31-9c55-6f2e0b1d7a44",
        timestamp="2026-10-29T06:12:01.330Z",
    )

    assert request["context"]["action"] == "status"
    assert request["context"]["senderId"] == SENDER_ID
    assert request["context"]["transactionId"] == "9f2c1a8e-4b70-4d31-9c55-6f2e0b1d7a44"
    assert request["message"] == {
        "contract": {
            "id": "c0ffee00-0000-4000-8000-000000000001",
            "commitments": [
                {
                    "status": {"descriptor": {"code": "DRAFT", "name": "Draft"}},
                    "resources": [
                        {"id": "res:pmfby:grievance", "quantity": {"count": 1}}
                    ],
                    "commitmentAttributes": ATTRIBUTES,
                    "offer": {
                        "id": "offer:open-data",
                        "resourceIds": ["res:pmfby:grievance"],
                        "provider": {
                            "id": "pmfby",
                            "descriptor": {"name": "PMFBY Grievance Portal"},
                        },
                    },
                }
            ],
        }
    }


def test_receiver_is_the_catalogs_bpp() -> None:
    request = build_status_request(
        PROVIDER,
        ATTRIBUTES,
        resource_id="res:pmfby:grievance",
        contract_id="c",
        sender_id=SENDER_ID,
        message_id="m",
        transaction_id="t",
        timestamp="2026-10-29T06:12:01.330Z",
    )

    assert request["context"]["receiverId"] == "provider-network-vistaar.da.gov.in"
    assert (
        request["context"]["bppUri"] == "https://provider-network-vistaar.da.gov.in/oan"
    )
    assert "networkId" not in request["context"]


_CASE = {
    "@type": "openagrinet:Grievance",
    "scheme": {"code": "PMFBY"},
    "case": {
        "ticketNo": "100626000099001",
        "status": {"code": "UnderReview"},
        "filedOn": "2026-09-28",
        "cropName": "Paddy",
    },
    "grievance": {"description": "Cannot see my Kharif 2026 enrolment."},
}

_READ = {
    "message": {
        "contract": {
            "commitments": [
                {
                    "resources": [
                        {"id": "res:pmfby:grievance", "quantity": {"count": 1}}
                    ],
                    "commitmentAttributes": _CASE,
                }
            ]
        }
    }
}


class _Replies:
    """Answers ``status_code`` with ``headers`` for the first ``fail_times``
    calls, then returns the case. Counts the calls."""

    def __init__(
        self,
        status_code: int,
        *,
        fail_times: int,
        headers: dict[str, str] | None = None,
    ) -> None:
        self._status_code = status_code
        self._fail_times = fail_times
        self._headers = headers or {}
        self.calls = 0
        self.paths: list[str] = []
        self.message_ids: list[str] = []
        self.contract_ids: list[str] = []
        self.receiver_ids: list[str] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.calls += 1
        body = json.loads(request.content)
        self.paths.append(request.url.path)
        self.message_ids.append(body["context"]["messageId"])
        self.receiver_ids.append(body["context"]["receiverId"])
        self.contract_ids.append(body["message"]["contract"]["id"])
        if self.calls <= self._fail_times:
            return httpx.Response(self._status_code, headers=self._headers, json={})
        return httpx.Response(200, json=_READ)


def _invocation(
    handler: Callable[[httpx.Request], httpx.Response],
) -> HttpCapabilityInvocation:
    return HttpCapabilityInvocation(
        client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
        base_url="https://provider-network-vistaar.da.gov.in/oan",
        sender_id=SENDER_ID,
        network_id="host.oan",
        backoff_seconds=0.0,
    )


async def test_a_read_case_comes_back_from_status() -> None:
    handler = _Replies(200, fail_times=0)

    reply = await _invocation(handler).status(PROVIDER, ATTRIBUTES, "txn-1")

    assert reply.attributes["case"]["status"] == {"code": "UnderReview"}
    assert handler.paths == ["/oan/status"]


async def test_the_wire_names_the_bpp_as_receiver() -> None:
    handler = _Replies(200, fail_times=0)

    await _invocation(handler).status(PROVIDER, ATTRIBUTES, "txn-1")

    assert handler.receiver_ids == ["provider-network-vistaar.da.gov.in"]


async def test_a_transient_failure_is_retried_as_a_select_is() -> None:
    handler = _Replies(503, fail_times=2)

    reply = await _invocation(handler).status(PROVIDER, ATTRIBUTES, "txn-1")

    assert handler.calls == 3
    assert reply.attributes["case"]["cropName"] == "Paddy"


async def test_a_rejected_read_is_refused_and_not_retried() -> None:
    """How a desk says it has no such case: the form path tells the farmer
    no complaint was found for that ticket and phone."""

    handler = _Replies(400, fail_times=99)

    with pytest.raises(ProviderCallFailedError) as failed:
        await _invocation(handler).status(PROVIDER, ATTRIBUTES, "txn-1")

    assert failed.value.endpoint == "status"
    assert handler.calls == 1
    assert failed.value.kind is ProviderFailureKind.REFUSED
    assert failed.value.retry_after_seconds is None


async def test_an_unreadable_reply_is_outcome_unknown_and_not_retried() -> None:
    handler = _Replies(200, fail_times=99)

    with pytest.raises(ProviderCallFailedError) as failed:
        await _invocation(handler).status(PROVIDER, ATTRIBUTES, "txn-1")

    assert failed.value.endpoint == "status"
    assert handler.calls == 1
    assert failed.value.kind is ProviderFailureKind.OUTCOME_UNKNOWN


async def test_a_provider_naming_its_own_time_is_not_retried() -> None:
    handler = _Replies(503, fail_times=99, headers={"Retry-After": "120"})

    with pytest.raises(ProviderCallFailedError) as failed:
        await _invocation(handler).status(PROVIDER, ATTRIBUTES, "txn-1")

    assert failed.value.endpoint == "status"
    assert handler.calls == 1
    assert failed.value.kind is ProviderFailureKind.OUTCOME_UNKNOWN
    assert failed.value.retry_after_seconds == 120


async def test_a_retried_read_keeps_its_message_and_contract() -> None:
    handler = _Replies(503, fail_times=2)

    await _invocation(handler).status(PROVIDER, ATTRIBUTES, "txn-1")

    assert len(set(handler.message_ids)) == 1
    assert len(set(handler.contract_ids)) == 1


async def test_each_read_is_a_new_contract() -> None:
    """The DSS keeps nothing between checks: a second read is a new session."""

    handler = _Replies(200, fail_times=0)
    invocation = _invocation(handler)

    await invocation.status(PROVIDER, ATTRIBUTES, "txn-1")
    await invocation.status(PROVIDER, ATTRIBUTES, "txn-2")

    assert len(set(handler.contract_ids)) == 2


_DESCRIPTION = _CASE["grievance"]["description"]
_OTP = "4821"
_HOLDS_OTP = Visibility(values={"«otp_1»": _OTP}, credentials=frozenset({"«otp_1»"}))


def _debug_lines(caplog: pytest.LogCaptureFixture) -> str:
    return " ".join(str(vars(record)) for record in caplog.records)


async def test_marked_reply_fields_and_an_echoed_otp_come_back_as_tags(
    caplog: pytest.LogCaptureFixture,
) -> None:
    case = {**_CASE, "case": {**_CASE["case"], "note": f"OTP {_OTP} used"}}
    read = {"message": {"contract": {"commitments": [{"commitmentAttributes": case}]}}}

    with caplog.at_level(logging.DEBUG, logger="dss.trace"):
        reply = await _invocation(lambda _: httpx.Response(200, json=read)).status(
            PROVIDER,
            ATTRIBUTES,
            "txn-1",
            visibility=_HOLDS_OTP,
            reply_marks=ReplyMarks(action="status", paths=("grievance.description",)),
        )

    tag = "«reply_status_grievance_description_1»"
    assert reply.attributes["grievance"]["description"] == tag
    assert reply.attributes["case"]["note"] == "OTP «otp_1» used"
    assert reply.visibility.reveal(tag) == _DESCRIPTION
    assert tag in _debug_lines(caplog)
    assert _DESCRIPTION not in _debug_lines(caplog)
    assert _OTP not in _debug_lines(caplog)


async def test_a_refusal_echoing_the_otp_holds_its_tag(
    caplog: pytest.LogCaptureFixture,
) -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        return httpx.Response(422, text=f"OTP {_OTP} has expired")

    with (
        caplog.at_level(logging.DEBUG, logger="dss.trace"),
        pytest.raises(ProviderCallFailedError) as failed,
    ):
        await _invocation(refuse).status(
            PROVIDER, ATTRIBUTES, "txn-1", visibility=_HOLDS_OTP
        )

    assert failed.value.reason == "OTP «otp_1» has expired"
    assert _OTP not in _debug_lines(caplog)


async def test_a_transport_error_echoing_the_otp_holds_its_tag(
    caplog: pytest.LogCaptureFixture,
) -> None:
    def drop(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(f"refused while sending OTP {_OTP}")

    with (
        caplog.at_level(logging.DEBUG, logger="dss.trace"),
        pytest.raises(ProviderCallFailedError),
    ):
        await _invocation(drop).status(
            PROVIDER, ATTRIBUTES, "txn-1", visibility=_HOLDS_OTP
        )

    assert "«otp_1»" in _debug_lines(caplog)
    assert _OTP not in _debug_lines(caplog)
