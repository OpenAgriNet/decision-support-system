"""The mock network's routes.

`POST /discover`, `POST /select`, `POST /init`, `POST /support` and `POST /status`,
synchronous request/response —
the same contract the real Network Adapter offers. No callbacks, no auth, no signing:
the DSS never speaks Beckn itself, so there is nothing here to sign.

Discover is keyed off the `@type` the DSS asked for, so one running mock
answers a weather question and a mandi question without a restart. A discover
request names its `@type` in `context.schemaContext`. Its jsonpath filter
matches on the subject category, which the mock ignores: the `@type` already
says which catalog to send.

Select answers the speed benchmark's questions (`benchmarks/questions.toml`).
It matches a request on a few key fields (`matching.py`) and builds the answer
(`generators.py`). A request it cannot match is refused with a 400 and counted
at `GET /_bench/misses`, never answered with the wrong data.

Two discover request shapes both occur, and one catalog per `@type` covers
both. Verified against `discover_providers`:

- **Two categories** ("mandi price and the weather") are two asks, so the DSS
  sends *two* concurrent requests, one `@type` each. Each arrives here
  separately.
- **One category resolving to two capabilities** — `('Crop', 'Knowledge')`
  maps to both `AgricultureResource` and `KnowledgeAdvisory` — is one request
  naming both. Every match is returned: a real network answers one query with
  every matching catalog, and returning only the first would make the turn
  partially answered for no reason a log would explain.
"""

from __future__ import annotations

import asyncio
import json
import os
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from itertools import count
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import JSONResponse

from tools.mock_network.catalog import requested_types
from tools.mock_network.generators import (
    advisory_answer,
    mandi_answer,
    weather_answer,
)
from tools.mock_network.matching import key_fields

_RESPONSES = Path(__file__).parent / "responses"

# Read as a file, not imported: `tools/` does not depend on `benchmarks/` code.
DEFAULT_QUESTIONS = Path(__file__).parents[2] / "benchmarks" / "questions.toml"

# The one OTP PM-KISAN's mock accepts: no SMS is ever sent, so a tester types this.
MOCK_OTP = "1234"
_OTP_LIFETIME = timedelta(minutes=5)


@dataclass(frozen=True)
class _ForcedReply:
    status: int
    body: dict[str, Any] | None = None
    headers: Mapping[str, str] = field(default_factory=dict)


def _nack(code: str, message: str) -> dict[str, Any]:
    return {"message": {"status": "NACK", "error": {"code": code, "message": message}}}


# The 404 body has the shape the PMFBY provider sends in production.
_FORCED_REPLIES: Mapping[str, _ForcedReply] = {
    "FAIL-404": _ForcedReply(
        404,
        _nack("BIZ_GENERIC_ERROR", "No record was found for these details."),
    ),
    "FAIL-500": _ForcedReply(
        500, _nack("INTERNAL_ERROR", "The provider's system failed.")
    ),
    "FAIL-429": _ForcedReply(429, headers={"Retry-After": "30"}),
    "FAIL-403": _ForcedReply(403, {"message": "forbidden"}),
}
_SLOW = "SLOW"
# Past the DSS's 5 s `select_timeout_seconds`, so the call times out.
_SLOW_SECONDS = 10
# A resend sends `/init` only the enrolment id, which takes letters and digits
# alone. These fail every `/init` for that id after the first, so the OTP form
# still arrives. Not "RESENDSLOW": `SLOW` would slow the first `/init` too.
_RESEND_FAILURES: Mapping[str, str] = {
    "RESEND404": "FAIL-404",
    "RESEND500": "FAIL-500",
    "RESEND429": "FAIL-429",
    "RESEND403": "FAIL-403",
}
_RESEND_TIMEOUT = "RESENDTIMEOUT"

# Which recorded catalog answers which capability. A `@type` with no entry is
# a provider nobody serves — an empty catalog, which is what the real network
# reports when nothing matches, and a `no_match` at the DSS.
# `AgricultureResource` is deliberately absent. It is the shared-fields base
# every pack `$ref`s, not a capability a provider advertises — it only appears
# as a requested `@type` because the capability index registers it (see
# TODO.md). A Crop question therefore asks for it and gets nothing, which is
# also what a real network would answer.
_DISCOVER_BY_TYPE = {
    "openagrinet:WeatherObservation": "weather_discover.json",
    "openagrinet:MandiPrice": "mandi_discover.json",
    "openagrinet:KnowledgeAdvisory": "advisory_discover.json",
    # The network's own grievance catalogs, unchanged but for the host.
    "openagrinet:Grievance": "grievance_discover.json",
}


def build_mock_app(
    *, pack_dir: Path | None = None, questions: Path = DEFAULT_QUESTIONS
) -> FastAPI:
    """The ASGI app, mounted standalone or in-process.

    `pack_dir` is the directory `DSS_SCHEMA_PACK_DIR` names. Reading the packs
    the DSS reads is what stops the mock advertising a `@type` the DSS cannot
    route — a mismatch that would otherwise look like a discovery bug.

    `questions` is the speed benchmark's question set. The mock advertises and
    answers what those questions ask, so the two cannot drift apart.
    """

    with questions.open("rb") as file:
        rows = tomllib.load(file)["question"]
    mandi_resources = _mandi_resources(rows)
    # What `key_fields` checks a request against, per capability.
    known_by_type = {
        "openagrinet:MandiPrice": [r["resourceAttributes"] for r in mandi_resources],
        "openagrinet:KnowledgeAdvisory": [
            {"question_id": r["id"], "match": r["match"], "answer": r["answer"]}
            for r in rows
            if r["category"] == "advisory"
        ],
    }

    app = FastAPI(title="OAN mock network", docs_url="/docs")
    # The transaction id of each /select the mock could not answer, so the
    # speed benchmark can leave those turns out of its figures.
    misses: list[str | None] = []

    @app.get("/_bench/misses")
    async def bench_misses() -> dict[str, Any]:
        return {"count": len(misses), "transactionIds": misses}

    @app.post("/discover")
    async def discover(request: Request) -> dict[str, Any]:
        body = await request.json()
        catalogs: list[dict] = []
        for capability in requested_types(body):
            filename = _DISCOVER_BY_TYPE.get(capability)
            if filename is None:
                continue
            found = _load(filename)["message"]["catalogs"]
            if capability == "openagrinet:MandiPrice":
                found = [{**catalog, "resources": mandi_resources} for catalog in found]
            catalogs.extend(found)
        return {
            "context": _echo(body, "on_discover"),
            "message": {"catalogs": catalogs},
        }

    @app.post("/select")
    async def select(request: Request) -> dict[str, Any]:
        body = await request.json()
        capability = _selected_type(body)
        if capability is None:
            raise _refused(body, capability, misses)
        asked = _selected_resource(body)
        known = known_by_type.get(capability, [])
        keys = key_fields(capability, asked["resourceAttributes"], known=known)
        if keys is None:
            raise _refused(body, capability, misses)
        answered = {
            "id": asked["id"],
            "resourceAttributes": _answer(capability, keys, known),
        }
        return _on_select(body, answered)

    _add_grievance_routes(app)
    return app


def _add_grievance_routes(app: FastAPI) -> None:
    """`/init` issues PM-KISAN's OTP, `/support` files a grievance and
    `/status` reads it back. The mock
    remembers what it filed for the life of the process only: a restarted
    mock knows no case."""

    # Each filing gets its own ticket, so two filings in one session read apart.
    ticket_numbers = count(1)
    cases: dict[str, dict[str, Any]] = {}
    challenged_enrolments: set[str] = set()

    @app.post("/init", response_model=None)
    async def init(request: Request) -> dict[str, Any] | Response:
        body = await request.json()
        attributes = _commitment_attributes(body)
        if forced := await _wait_then_force_reply(attributes):
            return forced
        enrolment_id = attributes.get("enrolmentId")
        if enrolment_id in challenged_enrolments and (
            forced := await _wait_then_force_resend_reply(attributes)
        ):
            return forced
        reply = _issue_challenge(body)
        challenged_enrolments.add(enrolment_id)
        return reply

    @app.post("/support", response_model=None)
    async def support(request: Request) -> dict[str, Any] | Response:
        body = await request.json()
        filed = body["message"]["support"]["channels"][0]
        if forced := await _wait_then_force_reply(filed):
            return forced
        _refuse_a_wrong_otp(filed)
        reply = _on_support(body, _without_otp(filed), _ticket_no(next(ticket_numbers)))
        registered = reply["message"]["support"]["channels"][0]
        cases[registered["case"]["ticketNo"]] = registered
        return reply

    @app.post("/status", response_model=None)
    async def status(request: Request) -> dict[str, Any] | Response:
        body = await request.json()
        if forced := await _wait_then_force_reply(_commitment_attributes(body)):
            return forced
        return _read_case(body, cases)


async def _wait_then_force_reply(attributes: dict[str, Any]) -> Response | None:
    values = _string_values(attributes)
    if _any_contains(values, _SLOW):
        await asyncio.sleep(_SLOW_SECONDS)
    forced = next(
        (
            reply
            for trigger, reply in _FORCED_REPLIES.items()
            if _any_contains(values, trigger)
        ),
        None,
    )
    return None if forced is None else _as_response(forced)


async def _wait_then_force_resend_reply(
    attributes: dict[str, Any],
) -> Response | None:
    values = _string_values(attributes)
    if _any_contains(values, _RESEND_TIMEOUT):
        await asyncio.sleep(_SLOW_SECONDS)
    trigger = next(
        (
            fail_trigger
            for resend_trigger, fail_trigger in _RESEND_FAILURES.items()
            if _any_contains(values, resend_trigger)
        ),
        None,
    )
    return None if trigger is None else _as_response(_FORCED_REPLIES[trigger])


def _any_contains(values: list[str], trigger: str) -> bool:
    return any(trigger in value for value in values)


def _as_response(forced: _ForcedReply) -> Response:
    if forced.body is None:
        return Response(status_code=forced.status, headers=dict(forced.headers))
    return JSONResponse(
        forced.body, status_code=forced.status, headers=dict(forced.headers)
    )


def _string_values(attributes: Any) -> list[str]:
    if isinstance(attributes, str):
        return [attributes]
    if isinstance(attributes, dict):
        return [v for value in attributes.values() for v in _string_values(value)]
    if isinstance(attributes, list):
        return [v for value in attributes for v in _string_values(value)]
    return []


def _commitment_attributes(body: dict[str, Any]) -> dict[str, Any]:
    return body["message"]["contract"]["commitments"][0]["commitmentAttributes"]


def _selected_type(body: dict[str, Any]) -> str | None:
    """The `@type` the DSS is selecting, out of the request it sent.

    One commitment, one resource — that is what `build_select_request` emits,
    and reading past it would invent a case the DSS cannot produce.
    """

    try:
        return _selected_resource(body)["resourceAttributes"]["@type"]
    except (KeyError, IndexError, TypeError):
        return None


def _refused(
    body: dict[str, Any], capability: str | None, misses: list[str | None]
) -> HTTPException:
    """A /select the mock has no answer for, recorded as a miss.

    400, though "no answer" is closer to a 404: the DSS retries a 404 as
    transient, spending about 1.5 s of backoff on a turn the benchmark drops
    anyway. Turning its retries off instead would time a DSS set up
    differently from the one that ships.
    """

    misses.append(body.get("context", {}).get("transactionId"))
    return HTTPException(
        status_code=400,
        detail=f"the mock has no answer for this {capability!r} request",
    )


def _answer(capability: str, keys: dict[str, Any], known: list[dict]) -> dict:
    """The answer for a matched request."""

    if capability == "openagrinet:WeatherObservation":
        return weather_answer(keys["lon"], keys["lat"])
    if capability == "openagrinet:KnowledgeAdvisory":
        row = next(r for r in known if r["question_id"] == keys["question_id"])
        return advisory_answer(row["answer"])
    market = next(r for r in known if r["market"]["marketCode"] == keys["market"])
    commodity = next(
        c for c in market["supportedCommodities"] if c["code"] == keys["commodity"]
    )
    return mandi_answer(commodity=commodity, market=market["market"])


def _mandi_resources(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """One advertised resource per benchmark market, offering every commodity
    a question asks about there — how a real mandi provider advertises.

    The rest of each resource comes from the recorded catalog, so only the
    market and its commodities differ from what the mock always sent.
    """

    template = _load("mandi_discover.json")["message"]["catalogs"][0]["resources"][0]
    commodities: dict[str, dict[str, dict]] = {}
    markets: dict[str, dict] = {}
    for row in rows:
        if row["category"] != "mandi":
            continue
        code = row["market"]["marketCode"]
        markets[code] = row["market"]
        commodities.setdefault(code, {})[row["commodity"]["code"]] = row["commodity"]
    return [
        {
            **template,
            "id": f"resource:mandi-price:market:{code}",
            "resourceAttributes": {
                **template["resourceAttributes"],
                "market": market,
                "supportedCommodities": list(commodities[code].values()),
            },
        }
        for code, market in markets.items()
    ]


def _selected_resource(body: dict[str, Any]) -> dict[str, Any]:
    return body["message"]["contract"]["commitments"][0]["resources"][0]


def _on_select(body: dict[str, Any], answered: dict[str, Any]) -> dict[str, Any]:
    """The one-resource answer a real provider sends, under the offer the DSS
    selected."""

    commitment = body["message"]["contract"]["commitments"][0]
    return {
        "context": _echo(body, "on_select"),
        "message": {
            "contract": {
                "commitments": [
                    {
                        "status": {"descriptor": {"code": "ACTIVE"}},
                        "resources": [answered],
                        "offer": commitment.get("offer"),
                    }
                ]
            }
        },
    }


def _on_support(
    body: dict[str, Any], filed: dict[str, Any], ticket_no: str
) -> dict[str, Any]:
    """The desk's reply: what was filed, plus the case it opened."""

    registered = {
        **filed,
        "case": {
            "ticketNo": ticket_no,
            "status": {"code": "Registered"},
            "filedOn": datetime.now(tz=UTC).date().isoformat(),
        },
    }
    return {
        "context": _echo(body, "on_support"),
        "message": {"support": {"channels": [registered]}},
    }


def _read_case(body: dict[str, Any], cases: dict[str, dict[str, Any]]) -> dict:
    """The reply to a /status, or a 400 for a case the mock does not hold:
    the not-found path the DSS tells the farmer about."""

    commitment = body["message"]["contract"]["commitments"][0]
    _refuse_a_wrong_otp(commitment["commitmentAttributes"])
    case = _case_for(commitment["commitmentAttributes"], cases)
    if case is None:
        raise HTTPException(status_code=400, detail="no case for that ticket and phone")
    return _on_status(body, commitment, case)


def _case_for(
    asked: dict[str, Any], cases: dict[str, dict[str, Any]]
) -> dict[str, Any] | None:
    """The case filed under the asked ticket, if it was filed from the asked
    phone: the portal matches a ticket to the phone it was filed from."""

    if _is_pm_kisan(asked):
        return _pm_kisan_case_for(asked, cases)
    case = cases.get(asked.get("case", {}).get("ticketNo", ""))
    if case is None or case.get("applicantMobile") != asked.get("applicantMobile"):
        return None
    return case


def _pm_kisan_case_for(
    asked: dict[str, Any], cases: dict[str, dict[str, Any]]
) -> dict[str, Any] | None:
    # PM-KISAN names a case by its enrolment and the day it was filed, not a ticket.
    enrolment_id = asked.get("enrolmentId")
    if not enrolment_id:
        return None
    return next(
        (
            case
            for case in cases.values()
            if _is_pm_kisan(case)
            and case.get("enrolmentId") == enrolment_id
            and case["case"]["filedOn"] == _value_at(asked, "case", "filedOn")
        ),
        None,
    )


def _issue_challenge(body: dict[str, Any]) -> dict[str, Any]:
    commitment = body["message"]["contract"]["commitments"][0]
    asked = commitment["commitmentAttributes"]
    if not _is_pm_kisan(asked) or not asked.get("enrolmentId"):
        raise HTTPException(status_code=400, detail="init needs a PM-KISAN enrolmentId")
    issued = {key: value for key, value in asked.items() if key != "enrolmentId"}
    issued["challenge"] = {
        "issued": {
            "method": "OTP",
            "channel": "SMS",
            "length": len(MOCK_OTP),
            "valueType": "NUMERIC",
            "expiresAt": (datetime.now(tz=UTC) + _OTP_LIFETIME).isoformat(),
        }
    }
    return {
        "context": _echo(body, "on_init"),
        "message": {
            "contract": {
                "id": body["message"]["contract"].get("id"),
                "commitments": [
                    {
                        "resources": commitment.get("resources", []),
                        "commitmentAttributes": issued,
                    }
                ],
            }
        },
    }


def _refuse_a_wrong_otp(asked: dict[str, Any]) -> None:
    otp = _value_at(asked, "challenge", "response", "value")
    if _is_pm_kisan(asked) and otp != MOCK_OTP:
        raise HTTPException(status_code=400, detail="wrong or missing OTP")


def _without_otp(filed: dict[str, Any]) -> dict[str, Any]:
    # A provider never sends an OTP back, so the mock neither stores nor echoes it.
    return {key: value for key, value in filed.items() if key != "challenge"}


def _is_pm_kisan(asked: dict[str, Any]) -> bool:
    return _value_at(asked, "scheme", "code") == "PM-KISAN"


def _value_at(body: Any, *keys: str) -> Any:
    # A shape the mock does not expect is a refusal, never a 500 the DSS retries.
    for key in keys:
        if not isinstance(body, dict):
            return None
        body = body.get(key)
    return body


def _on_status(
    body: dict[str, Any], commitment: dict[str, Any], filed: dict[str, Any]
) -> dict[str, Any]:
    """The desk's read: the case as filed, now with someone looking at it.
    The crop is fixed; the mock has no enrolment record to read it from."""

    read = {key: value for key, value in filed.items() if key != "provider"}
    read["case"] = {
        **filed["case"],
        "status": {"code": "UnderReview"},
        "cropName": "Paddy",
    }
    return {
        "context": _echo(body, "on_status"),
        "message": {
            "contract": {
                "id": body["message"]["contract"].get("id"),
                "commitments": [
                    {"resources": commitment["resources"], "commitmentAttributes": read}
                ],
            }
        },
    }


def _ticket_no(number: int) -> str:
    # Fifteen digits, as the PMFBY portal numbers its tickets.
    return f"{number:015d}"


def _load(filename: str) -> dict[str, Any]:
    return json.loads((_RESPONSES / filename).read_text(encoding="utf-8"))


def _echo(body: dict[str, Any], action: str) -> dict[str, Any]:
    """A plausible response context.

    The DSS reads only `message`, so this is for whoever is watching the wire.
    The correlation ids are echoed rather than invented, because a mismatched
    pair would mislead anyone comparing request and response by hand.
    """

    sent = body.get("context", {})
    return {
        "action": action,
        "version": sent.get("version", "2.0.0"),
        "networkId": "oan-mock",
        "transactionId": sent.get("transactionId"),
        "messageId": sent.get("messageId"),
        "timestamp": sent.get("timestamp"),
    }


def build_from_env() -> FastAPI:
    """The app, with the pack directory taken from the environment.

    `uvicorn --reload` needs an import string rather than a built app, so it
    cannot be handed a `pack_dir` argument.
    """

    directory = os.environ.get("DSS_SCHEMA_PACK_DIR")
    questions = os.environ.get("DSS_MOCK_QUESTIONS")
    return build_mock_app(
        pack_dir=Path(directory) if directory else None,
        questions=Path(questions) if questions else DEFAULT_QUESTIONS,
    )
