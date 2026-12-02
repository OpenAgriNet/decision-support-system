"""Contract tests for the `/support` call: the envelope a form's attributes
ride in, the reply they come back in, and how a failed filing is reported."""

from __future__ import annotations

import json
from collections.abc import Callable

import httpx
import pytest

from dss.adapters.invocation.client import (
    HttpCapabilityInvocation,
    build_support_request,
)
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

ATTRIBUTES = {
    "@type": "openagrinet:Grievance",
    "provider": {"id": "pmfby", "descriptor": {"name": "PMFBY Grievance Portal"}},
    "scheme": {"code": "PMFBY"},
    "applicantMobile": "9876543210",
}


def test_the_attributes_ride_as_the_first_support_channel() -> None:
    """On `support` there is no contract to hang the payload from; the pack
    names `channels` as its container."""

    request = build_support_request(
        PROVIDER,
        ATTRIBUTES,
        sender_id=SENDER_ID,
        message_id="7d41b9e0-52a6-4c18-8b73-1e9f0a4c6d22",
        transaction_id="9f2c1a8e-4b70-4d31-9c55-6f2e0b1d7a44",
        timestamp="2026-10-29T06:12:01.330Z",
    )

    assert request["context"]["action"] == "support"
    assert request["context"]["senderId"] == SENDER_ID
    assert request["context"]["transactionId"] == "9f2c1a8e-4b70-4d31-9c55-6f2e0b1d7a44"
    assert request["message"] == {"support": {"channels": [ATTRIBUTES]}}


def test_receiver_is_the_catalogs_bpp() -> None:
    """A filing goes to the participant that published the catalog, which
    may front several providers."""

    request = build_support_request(
        PROVIDER,
        ATTRIBUTES,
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


_FILED = {
    "message": {
        "support": {
            "channels": [
                {
                    "@type": "openagrinet:Grievance",
                    "scheme": {"code": "PMFBY"},
                    "case": {
                        "ticketNo": "100626000099001",
                        "status": {"code": "Registered"},
                        "filedOn": "2026-10-29",
                    },
                }
            ]
        }
    }
}


class _Replies:
    """Answers ``status_code`` with ``headers`` for the first ``fail_times``
    calls, then files the grievance. Counts the calls."""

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
        self.message_ids: list[str] = []
        self.receiver_ids: list[str] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.calls += 1
        context = json.loads(request.content)["context"]
        self.message_ids.append(context["messageId"])
        self.receiver_ids.append(context["receiverId"])
        if self.calls <= self._fail_times:
            return httpx.Response(self._status_code, headers=self._headers, json={})
        return httpx.Response(200, json=_FILED)


def _invocation(
    handler: Callable[[httpx.Request], httpx.Response], **kwargs
) -> HttpCapabilityInvocation:
    return HttpCapabilityInvocation(
        client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
        base_url="https://provider-network-vistaar.da.gov.in/oan",
        sender_id=SENDER_ID,
        network_id="host.oan",
        backoff_seconds=0.0,
        **kwargs,
    )


async def test_a_filed_grievance_comes_back_with_its_ticket() -> None:
    handler = _Replies(200, fail_times=0)

    reply = await _invocation(handler).support(PROVIDER, ATTRIBUTES, "txn-1")

    assert reply.attributes["case"]["ticketNo"] == "100626000099001"
    assert handler.calls == 1


async def test_the_wire_names_the_bpp_as_receiver() -> None:
    handler = _Replies(200, fail_times=0)

    await _invocation(handler).support(PROVIDER, ATTRIBUTES, "txn-1")

    assert handler.receiver_ids == ["provider-network-vistaar.da.gov.in"]


async def test_a_filing_the_provider_did_not_take_in_is_retried() -> None:
    handler = _Replies(429, fail_times=2)

    reply = await _invocation(handler).support(PROVIDER, ATTRIBUTES, "txn-1")

    assert handler.calls == 3
    assert reply.attributes["case"]["ticketNo"] == "100626000099001"


async def test_support_is_not_retried_after_a_5xx() -> None:
    handler = _Replies(503, fail_times=99)

    with pytest.raises(ProviderCallFailedError):
        await _invocation(handler).support(PROVIDER, ATTRIBUTES, "txn-1")

    assert handler.calls == 1


async def test_support_is_not_retried_after_a_read_timeout() -> None:
    calls: list[httpx.Request] = []

    def time_out(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        raise httpx.ReadTimeout("timed out", request=request)

    with pytest.raises(ProviderCallFailedError):
        await _invocation(time_out).support(PROVIDER, ATTRIBUTES, "txn-1")

    assert len(calls) == 1


async def test_a_rejected_filing_is_refused_with_no_retry_hint() -> None:
    handler = _Replies(400, fail_times=99)

    with pytest.raises(ProviderCallFailedError) as failed:
        await _invocation(handler).support(PROVIDER, ATTRIBUTES, "txn-1")

    assert failed.value.endpoint == "support"
    assert handler.calls == 1
    assert failed.value.kind is ProviderFailureKind.REFUSED
    assert failed.value.retry_after_seconds is None


_NOT_FOUND = (
    '{"message":{"status":"NACK","error":{"code":"BIZ_GENERIC_ERROR",'
    '"message":"No PMFBY application was found for this application number."}}}'
)


async def test_a_404_is_refused_with_its_body() -> None:
    def not_found(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404, text=_NOT_FOUND)

    with pytest.raises(ProviderCallFailedError) as failed:
        await _invocation(not_found).support(PROVIDER, ATTRIBUTES, "txn-1")

    assert failed.value.kind is ProviderFailureKind.REFUSED
    assert failed.value.reason == _NOT_FOUND


async def test_a_refused_connection_is_not_sent() -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    with pytest.raises(ProviderCallFailedError) as failed:
        await _invocation(refuse, attempts=1).support(PROVIDER, ATTRIBUTES, "txn-1")

    assert failed.value.kind is ProviderFailureKind.NOT_SENT
    assert failed.value.reason is None


async def test_the_reason_is_masked() -> None:
    def echo_phone(request: httpx.Request) -> httpx.Response:
        return httpx.Response(422, text="No case for applicantMobile 9876543210")

    with pytest.raises(ProviderCallFailedError) as failed:
        await _invocation(echo_phone).support(
            PROVIDER,
            {**ATTRIBUTES, "applicantMobile": "«phone_1»"},
            "txn-1",
            visibility=Visibility(values={"«phone_1»": "9876543210"}),
        )

    assert failed.value.reason == "No case for applicantMobile «phone_1»"


@pytest.mark.parametrize("status_code", [401, 403])
async def test_a_refusal_of_our_credentials_has_no_reason(status_code: int) -> None:
    def refuse_key(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status_code, text="invalid api key k-123")

    with pytest.raises(ProviderCallFailedError) as failed:
        await _invocation(refuse_key).support(PROVIDER, ATTRIBUTES, "txn-1")

    assert failed.value.kind is ProviderFailureKind.UNAUTHORISED
    assert failed.value.reason is None


async def test_a_value_at_the_cut_is_masked_before_it_is_cut() -> None:
    lead = "x" * 294 + " "

    def echo_phone(request: httpx.Request) -> httpx.Response:
        return httpx.Response(422, text=f"{lead}9876543210 and more")

    with pytest.raises(ProviderCallFailedError) as failed:
        await _invocation(echo_phone).support(
            PROVIDER,
            {**ATTRIBUTES, "applicantMobile": "«phone_1»"},
            "txn-1",
            visibility=Visibility(values={"«phone_1»": "9876543210"}),
        )

    assert failed.value.reason == f"{lead}«phon"


async def test_an_unreadable_2xx_is_outcome_unknown() -> None:
    def nack(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"message": {"status": "NACK"}})

    with pytest.raises(ProviderCallFailedError) as failed:
        await _invocation(nack).support(PROVIDER, ATTRIBUTES, "txn-1")

    assert failed.value.kind is ProviderFailureKind.OUTCOME_UNKNOWN
    assert failed.value.reason is None


async def test_a_provider_naming_its_own_time_is_not_retried() -> None:
    """Retrying in half a second is the hammering a `Retry-After` asks to
    stop; the time reaches the farmer's reply instead."""

    handler = _Replies(503, fail_times=99, headers={"Retry-After": "120"})

    with pytest.raises(ProviderCallFailedError) as failed:
        await _invocation(handler).support(PROVIDER, ATTRIBUTES, "txn-1")

    assert failed.value.endpoint == "support"
    assert handler.calls == 1
    assert failed.value.kind is ProviderFailureKind.OUTCOME_UNKNOWN
    assert failed.value.retry_after_seconds == 120


async def test_a_retried_filing_keeps_its_message_id() -> None:
    """The nearest thing to a duplicate key until the pack gives one: a
    provider that filed but answered late sees the same message again."""

    handler = _Replies(429, fail_times=2)

    await _invocation(handler).support(PROVIDER, ATTRIBUTES, "txn-1")

    assert len(handler.message_ids) == 3
    assert len(set(handler.message_ids)) == 1
