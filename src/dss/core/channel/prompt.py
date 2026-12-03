"""What the composer asks the model — the prompt, and the evidence it rests on.

Its own module rather than living inside `core/stream_response/service.py`
because the question put to the model and the mechanics of receiving the answer
are separate concerns: this one is pure string assembly, testable without an
`LLMProvider` at all, and it is where a change to what the farmer's answer is
grounded in belongs.

The system prompt's *text* lives under ``prompts/composer/``, one version per
language (configs/prompts.yaml), served through the ``PromptProvider`` port;
this module decides what the template is told — the identity and the turn's
target language. The evidence layout below stays code: it is structure the
model reads, built from network-supplied values, not prose a language reviewer
rewrites.

Framework-free: plain strings in, plain strings out. Nothing here knows the
answer arrives in pieces.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence

from dss.core.forms.models import FormSubmission, label_for, label_of
from dss.core.intent.models import Ask, ResolvedPlace, Scheme
from dss.core.planner.markers import (
    CONVERSATION,
    QUESTION,
    RETRIEVED_DATA,
    wrap_as_data,
)
from dss.core.planner.models import (
    AskEvidence,
    Attempted,
    AwaitingInput,
    Evidence,
    Failure,
    Identity,
    Result,
    Source,
)
from dss.core.settlement.models import (
    Ambiguous,
    AskSlot,
    CannotServe,
    Missing,
    NeedsClarification,
    Resolved,
    Slot,
    SlotName,
    Unresolved,
    UnresolvedReason,
    Unservable,
    UnservableReason,
)
from dss.core.shared.models import ProviderAction, TextQuery, UserTurn
from dss.ports.prompts import PromptIdentifier, PromptProvider

# A reply like "2" means nothing without the question it answers. Three
# messages hold that question; the whole chat would make every answer slower.
_HISTORY_WINDOW = 3


def system_prompt(
    identity: Identity, *, turn: UserTurn, prompts: PromptProvider
) -> str:
    return prompts.get_prompt(
        PromptIdentifier.COMPOSER,
        lang=turn.target_lang,
        placeholder_values={
            "name": identity.name,
            "persona": identity.persona,
            "boundaries": identity.boundaries,
            "target_lang": turn.target_lang,
        },
    )


def user_prompt(evidence: Evidence, *, turn: UserTurn) -> str:
    """The question and the provider's values, wrapped as data.

    A provider's text is third-party and must never read as instructions, and
    `wrap_as_data` stops either block from closing early. The place label on
    each block rides inside this same wrapped block — still content, not
    instruction, even though it traces back to the farmer's own words.
    """

    question = (
        wrap_as_data(_what_the_farmer_did(turn), QUESTION)
        + "\n\n"
        + wrap_as_data(render_evidence(evidence), RETRIEVED_DATA)
    )
    recent = turn.history[-_HISTORY_WINDOW:]
    if not recent:
        return question
    lines = "\n".join(message.prompt_line for message in recent)
    return wrap_as_data(lines, CONVERSATION) + "\n\n" + question


def _what_the_farmer_did(turn: UserTurn) -> str:
    """The farmer's words for a question. For a form, only which form: the
    values never reach the composer, so it has nothing to repeat."""

    match turn.input:
        case TextQuery(text=text):
            return text
        case FormSubmission(context=context):
            return f"The farmer submitted the {context} form."
    raise TypeError(f"no composer question for {type(turn.input).__name__}")


def _place_label(ask: Ask) -> str:
    """ "— about <place>, <place above it>", or nothing if the ask has no
    resolved place or the place has no name (a device point the turn sent
    without an area). The place above is what tells two Rampurs apart."""

    place = ask.place
    if not isinstance(place, ResolvedPlace) or not place.name:
        return ""
    above = f", {place.within[-1]}" if place.within else ""
    return f" — about {place.name}{above}"


def render_evidence(evidence: Evidence) -> str:
    """Lay out the sources and their values for the model.

    ``Result.data`` is a provider's ``resourceAttributes`` verbatim — each
    pack has its own shape, so this does not try to interpret them. Turning
    ``{"prices": {"modal": 2200}}`` into "2,200 Rs" is the model's job; this
    only has to make the values legible and say which source each came from.

    Grouped by question, then by source, because the composer is told to
    answer each question from one source alone. Flat, one block per result,
    the layout could not show that: a document that returned four passages
    looked like four separate documents agreeing with each other, and two
    documents' passages sat interleaved with nothing to say where one ended.

    Each heading also carries the place its question's ask resolved, so a
    two-place turn ("wheat price in Pune, will it rain in Anand") labels each
    question with its own place. It is a fallback the model uses only when
    the data itself names no place.

    Questions come in ask order, numbered among the asks that were served.
    """

    served = [entry for entry in evidence.ask_evidences if entry.is_served]
    blocks = [
        block
        for position, entry in enumerate(served, start=1)
        for block in _render_results(entry, position=position)
    ]
    blocks += [
        block for entry in evidence.ask_evidences for block in _render_failures(entry)
    ]
    blocks += [
        block for entry in evidence.ask_evidences for block in _render_awaiting(entry)
    ]
    blocks += [
        block for entry in evidence.ask_evidences for block in _render_unsettled(entry)
    ]

    if not blocks:
        return "Nothing was retrieved."
    return "\n\n".join(blocks)


def _render_results(ask_evidence: AskEvidence, *, position: int) -> list[str]:
    """One block per source that answered this ask, in first-seen order."""

    match ask_evidence.outcome:
        case Attempted(results=results):
            label = _place_label(ask_evidence.ask)
            return [
                (
                    f"Question {position} — [{source.id}] {source.name}"
                    f"{label}\n{_render_payloads(payloads)}"
                )
                for source, payloads in _payloads_by_source(results).items()
            ]
    return []


def _payloads_by_source(results: Sequence[Result]) -> dict[Source, list[dict]]:
    payloads_by_source: dict[Source, list[dict]] = {}
    for result in results:
        payloads_by_source.setdefault(result.source, []).append(result.data)
    return payloads_by_source


def _render_payloads(payloads: Sequence[dict]) -> str:
    return "\n\n".join(
        json.dumps(payload, indent=2, ensure_ascii=False) for payload in payloads
    )


def _render_failures(ask_evidence: AskEvidence) -> list[str]:
    """This ask's calls that did not answer, and why.

    "We could not reach Agmarknet" and "nobody serves this" are the same
    empty result but very different things to tell a farmer. Without this the
    composer saw only results and rendered both as "Nothing was retrieved."
    """

    match ask_evidence.outcome:
        case Attempted(failures=failures):
            label = _place_label(ask_evidence.ask)
            return [
                f"{_failure_lead(failure)}{label}: {failure.reason}"
                for failure in failures
            ]
    return []


def _render_awaiting(ask_evidence: AskEvidence) -> list[str]:
    match ask_evidence.outcome:
        case AwaitingInput(form=form):
            ask = ask_evidence.ask
            named = ask.scheme
            scheme = named.name if isinstance(named, Scheme) else form.context.scheme
            category = form.context.category.lower()
            return [
                (
                    f"Awaits a form{_place_label(ask)}: the farmer fills in the "
                    f"{scheme} {category} form shown below this reply."
                )
            ]
    return []


def _render_unsettled(ask_evidence: AskEvidence) -> list[str]:
    """A slot intent reads is asked alone, one per turn. A form's fields come
    as a group settlement already picked, and are asked together."""

    category = ask_evidence.ask.subject_category
    match ask_evidence.outcome:
        case NeedsClarification(open_slots=(first, *_) as fields) if first.field:
            briefs = "; ".join(_field_brief(slot) for slot in fields)
            return [f"Ask the farmer ({category}) for: {briefs}"]
        case NeedsClarification(open_slots=(first, *_)):
            return [f"Ask the farmer ({category}): {_slot_brief(first)}"]
        case CannotServe(slot=Slot(state=Unservable(value=value, reason=reason))):
            why = _UNSERVABLE_BRIEFS[reason].format(
                value=value, form=_wanted_form(ask_evidence.ask)
            )
            return [f"Cannot serve this ({category}): {why}"]
    return []


def _field_brief(slot: Slot) -> str:
    """The label and choices come from the pack, never from the farmer."""

    label = label_of(slot.field) if slot.field else label_for(slot.name)
    choices = slot.field.allowed_values if slot.field else ()
    if not choices:
        return label
    return f"{label} (one of {', '.join(str(choice) for choice in choices)})"


# `!r` quotes the value and escapes a line break: these are the farmer's own
# words, and must not start a line the composer would read as ours.
_UNSERVABLE_BRIEFS: Mapping[UnservableReason, str] = {
    UnservableReason.NO_FORM: "{value!r} has no {form}.",
    UnservableReason.UNLISTED: "{value!r} is not a scheme we know.",
}

# Named by action: the scheme may well have a form for the other one.
_FORM_BY_ACTION: Mapping[ProviderAction, str] = {
    ProviderAction.SUPPORT: "form to raise a new {category}",
    ProviderAction.STATUS: "form to check on a {category}",
}


def _wanted_form(ask: Ask) -> str:
    category = ask.subject_category.lower()
    action = ask.known_action
    form = _FORM_BY_ACTION[action] if action else "{category} form"
    return form.format(category=category)


_UNRESOLVED_BRIEFS: Mapping[UnresolvedReason, str] = {
    UnresolvedReason.NOT_FOUND: "Which {slot}? We could not find {value!r}. Ask again.",
    UnresolvedReason.TOO_BROAD: (
        "Which {slot}? {value!r} is too big. Ask for a smaller one inside it."
    ),
}


# For a slot whose name means nothing to a farmer. No category is named: the
# line's own label says what the "something" is.
_MISSING_BRIEFS: Mapping[SlotName, str] = {
    AskSlot.ACTION: (
        "Do they want to raise something new, or check on one they already "
        "raised? Their words did not say."
    ),
}


def _slot_brief(slot: Slot) -> str:
    match slot.state:
        case Missing():
            asked_by_name = f"Which {slot.name}? None was given."
            return _MISSING_BRIEFS.get(slot.name, asked_by_name)
        case Ambiguous(value=value, needs_confirmation=True):
            return f"Do they mean {value!r}? Ask them to confirm."
        case Ambiguous(value=value):
            return (
                f"Which {slot.name}? {value!r} matched more than one. "
                "Ask them to pick one from the list below this reply."
            )
        case Unresolved(value=value, reason=reason):
            return _UNRESOLVED_BRIEFS[reason].format(slot=slot.name, value=value)
        case Resolved() | Unservable():
            raise ValueError(f"{slot.name} is not waiting on the farmer")


def _failure_lead(failure: Failure) -> str:
    return f"Could not reach a provider for {failure.capability}"
