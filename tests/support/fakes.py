"""Test doubles.

Hand-written, not `MagicMock`: a mock answers a method you renamed in the
Protocol, so the test keeps passing after the contract moved. A stub class
fails, which is the point of having a contract at all.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Collection, Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any, Literal

from dss.core.forms.models import ActionReply
from dss.core.forms.service import mask_reply_pii
from dss.core.intent.models import Scheme, SchemeEntry, SubjectCategory
from dss.core.planner.models import Skill
from dss.core.provider_discovery.models import ProviderCapability
from dss.core.provider_preferences.models import PreferenceBook, capability_key
from dss.core.redaction.visibility import NOTHING_HELD, Visibility
from dss.core.shared.errors import ProviderUnavailableError, TranslationError
from dss.core.shared.language import LanguageTag
from dss.core.shared.models import (
    Geometry,
    ProviderAction,
    TurnContext,
    TurnEvent,
    UserTurn,
)
from dss.core.shared.network import NetworkTransactionID
from dss.ports.area_lookup import AreaMatch
from dss.ports.capability_tools import CapabilityTools
from dss.ports.invocation import ProviderCallFailedError
from dss.ports.prompts import PromptIdentifier


class FakeSchemeCatalog:
    """A `SchemeCatalog` over the schemes given, each with no other names.
    Default-empty is the unmounted-catalog case."""

    def __init__(self, *schemes: Scheme) -> None:
        self._schemes = tuple(SchemeEntry(scheme=scheme) for scheme in schemes)

    def schemes(self):
        return self._schemes


class FakeProviderPreferences:
    """A `ProviderPreferences` over rankings written as `{client: {topic: [ids]}}`.

    Default-empty is the unmounted case: no client has a ranking, so every ask
    keeps whatever discovery found. Pass `default=` for the layer an unknown
    client falls back to.
    """

    def __init__(
        self,
        senders: dict[str, dict[str, list[str]]] | None = None,
        *,
        default: dict[str, list[str]] | None = None,
    ) -> None:
        self._book = PreferenceBook(
            default=_ranked(default or {}),
            senders={
                client: _ranked(rankings)
                for client, rankings in (senders or {}).items()
            },
        )
        self.asked: list[str | None] = []

    async def for_sender(self, sender_id: str | None, *, transaction_id: str = "txn"):
        self.asked.append(sender_id)
        return self._book.for_sender(sender_id)


def _ranked(rankings: dict[str, list[str]]) -> dict[str, tuple[str, ...]]:
    """Capability names keyed the way the real loader keys them, so a fake cannot
    answer a lookup the registry adapter could not."""

    return {capability_key(c): tuple(providers) for c, providers in rankings.items()}


NO_PREFERENCES = FakeProviderPreferences()


class FakeRunner:
    """Yields the events it was handed, optionally failing part-way.

    `fail_after=n` raises once `n` events have been yielded, which is how the
    transport's mid-stream failure path is reached without a real dependency.
    """

    def __init__(
        self, events: Sequence[TurnEvent], *, fail_after: int | None = None
    ) -> None:
        self.events = list(events)
        self.fail_after = fail_after
        self.calls: list[tuple[UserTurn, TurnContext]] = []

    async def run(self, turn: UserTurn, ctx: TurnContext) -> AsyncIterator[TurnEvent]:
        self.calls.append((turn, ctx))
        for index, event in enumerate(self.events):
            if index == self.fail_after:
                raise ProviderUnavailableError("fake runner asked to fail")
            yield event


class FakeTelemetrySink:
    """Records stages. `fail=True` makes every write raise, which is how the
    "an optional sink never fails a turn" rule gets exercised."""

    def __init__(self, *, fail: bool = False) -> None:
        self.fail = fail
        self.stages: list[tuple[str, str]] = []

    def stage(self, name: str, ctx: TurnContext, outcome: str) -> None:
        if self.fail:
            raise RuntimeError("telemetry backend unreachable")
        self.stages.append((name, outcome))


class FakeTurnSink:
    """Records the turn. `fail_on` names the call that raises, which is how the
    "the audit trail is required" rule gets exercised."""

    def __init__(self, *, fail_on: str | None = None) -> None:
        self.fail_on = fail_on
        self.opened_with: list[UserTurn] = []
        self.closed_with: list[object] = []

    def opened(self, ctx: TurnContext, turn: UserTurn) -> None:
        if self.fail_on == "opened":
            raise RuntimeError("turn store unreachable")
        self.opened_with.append(turn)

    def closed(self, ctx: TurnContext, finished: object) -> None:
        if self.fail_on == "closed":
            raise RuntimeError("turn store unreachable")
        self.closed_with.append(finished)


class FakePromptProvider:
    """A `PromptProvider` that records what was asked and answers with a
    legible stand-in prompt.

    The returned string carries the identifier, the language, and every
    placeholder's rendered value, so a tier-1 test can assert "the history
    reached the prompt" without reading the real template — the template's own
    text is config, pinned by `tests/unit/config/test_shipped_prompts.py`.
    """

    def __init__(
        self,
        skills: Sequence[Skill] = (),
    ) -> None:
        self._skills = tuple(skills)
        self.calls: list[tuple[PromptIdentifier, LanguageTag, dict[str, Any]]] = []

    def get_prompt(
        self,
        prompt_identifier: PromptIdentifier,
        lang: LanguageTag,
        placeholder_values: Mapping[str, Any] | None = None,
    ) -> str:
        values = dict(placeholder_values or {})
        self.calls.append((prompt_identifier, lang, values))
        lines = [f"[{prompt_identifier.value} prompt, lang={lang}]"]
        for key, value in values.items():
            rendered = (
                "\n".join(f"  {m.prompt_line}" for m in value)
                if key == "history"
                else str(value)
            )
            lines.append(f"{key}: {rendered}")
        return "\n".join(lines)

    def get_skills(
        self, prompt_identifier: PromptIdentifier, lang: LanguageTag
    ) -> tuple[Skill, ...]:
        return self._skills


class FakeCapabilityTools:
    """A `CapabilityToolProvider` double serving one library, named as the
    real service names it: the lowercase intent category."""

    def __init__(self, tools: CapabilityTools) -> None:
        self._tools = tools

    def get_capability_tools(
        self, lang: LanguageTag, categories: Collection[SubjectCategory]
    ) -> CapabilityTools | None:
        asked = {category.value.lower() for category in categories}
        names = tuple(name for name in self._tools.names if name in asked)
        return replace(self._tools, names=names) if names else None


class FakeLocalizer:
    """A `LocalizeText` double. Passthrough by default so existing answer-text
    assertions hold; `mark=True` wraps the text so a test can see localization
    happened and to which language. Records every call either way."""

    def __init__(self, *, mark: bool = False) -> None:
        self.mark = mark
        self.calls: list[tuple[str, LanguageTag]] = []  # (text, target_lang)

    async def __call__(self, text: str, *, turn: UserTurn) -> str:
        self.calls.append((text, turn.target_lang))
        return f"[{turn.target_lang}] {text}" if self.mark else text


class FakeTranslator:
    """A `Translator` that marks each text with the language it was sent to.

    `drop_one=True` returns one text fewer than it was given, so a caller's
    count check can be exercised. `fail_on` names the method that raises
    `TranslationError`; `stream` raises after its first piece. `stream` yields
    the marked text in `pieces` chunks and sets `stream_closed` when the stream
    is closed, early or not.
    """

    def __init__(
        self,
        *,
        fail_on: Literal["translate", "stream"] | None = None,
        pieces: int = 3,
        drop_one: bool = False,
    ) -> None:
        self.fail_on = fail_on
        self.pieces = pieces
        self.drop_one = drop_one
        self.calls: list[tuple[str, tuple[str, ...], LanguageTag, LanguageTag]] = []
        self.stream_closed = False

    async def translate(
        self, texts: Sequence[str], *, from_lang: LanguageTag, to_lang: LanguageTag
    ) -> tuple[str, ...]:
        self.calls.append(("translate", tuple(texts), from_lang, to_lang))
        if self.fail_on == "translate":
            raise TranslationError("translator unreachable")
        translated = tuple(f"[{to_lang}] {text}" for text in texts)
        return translated[:-1] if self.drop_one else translated

    async def stream(
        self, text: str, *, from_lang: LanguageTag, to_lang: LanguageTag
    ) -> AsyncIterator[str]:
        self.calls.append(("stream", (text,), from_lang, to_lang))
        try:
            first, *rest = _split_into_pieces(f"[{to_lang}] {text}", self.pieces)
            yield first
            if self.fail_on == "stream":
                raise TranslationError("translator stream broke")
            for piece in rest:
                yield piece
        finally:
            self.stream_closed = True


def _split_into_pieces(text: str, count: int) -> list[str]:
    """`count` consecutive slices of `text` that join back to it."""

    return [
        text[len(text) * index // count : len(text) * (index + 1) // count]
        for index in range(count)
    ]


class FakeAreaLookup:
    """An `AreaLookup` over a name → matches dict, for tests that need a place
    name to resolve (or deliberately not to).

    Defaults to empty, which is the honest double for the many discovery tests
    that pass an explicit geometry or none at all: they never consult it, and an
    empty index makes an accidental consultation resolve to nothing rather than
    to a coincidentally-correct point.
    """

    def __init__(
        self,
        matches: dict[str, list[AreaMatch]] | None = None,
        *,
        nearest: AreaMatch | None = None,
    ) -> None:
        self._matches = matches or {}
        self._nearest = nearest
        self.calls: list[tuple[str, str | None]] = []
        self.nearest_max_km: list[float] = []

    async def resolve(self, name: str, region: str | None = None) -> list[AreaMatch]:
        self.calls.append((name, region))
        found = self._matches.get(" ".join(name.split()).lower(), [])
        if region is None:
            return list(found)
        return [match for match in found if match.region == region]

    async def nearest(self, point: Geometry, max_km: float) -> AreaMatch | None:
        self.nearest_max_km.append(max_km)
        return self._nearest


@dataclass(frozen=True)
class ActionCall:
    action: ProviderAction
    provider: ProviderCapability
    attributes: dict
    transaction_id: NetworkTransactionID
    visibility: Visibility
    marked_reply_paths: tuple[str, ...] = ()

    def sent(self) -> dict:
        # What the provider receives: the client reveals the tags at the POST.
        return self.visibility.reveal(self.attributes)


class RecordingActionInvocation:
    # `replies` and `failures` by action override `reply` and `failure`, so
    # init can succeed while the call after it fails.
    def __init__(
        self,
        reply: Mapping[str, object] | None = None,
        *,
        failure: Exception | None = None,
        replies: Mapping[ProviderAction, Mapping[str, object]] | None = None,
        failures: Mapping[ProviderAction, Exception] | None = None,
    ) -> None:
        self._reply = reply or {}
        self._failure = failure
        self._replies = replies or {}
        self._failures = failures or {}
        self.calls: list[ActionCall] = []

    async def init(
        self,
        capability: ProviderCapability,
        attributes: dict,
        transaction_id: NetworkTransactionID,
        *,
        visibility: Visibility = NOTHING_HELD,
        marked_reply_paths: tuple[str, ...] = (),
    ) -> ActionReply:
        return self._answer(
            ActionCall(
                ProviderAction.INIT,
                capability,
                attributes,
                transaction_id,
                visibility,
                marked_reply_paths,
            )
        )

    async def support(
        self,
        capability: ProviderCapability,
        attributes: dict,
        transaction_id: NetworkTransactionID,
        *,
        visibility: Visibility = NOTHING_HELD,
        marked_reply_paths: tuple[str, ...] = (),
    ) -> ActionReply:
        return self._answer(
            ActionCall(
                ProviderAction.SUPPORT,
                capability,
                attributes,
                transaction_id,
                visibility,
                marked_reply_paths,
            )
        )

    async def status(
        self,
        capability: ProviderCapability,
        attributes: dict,
        transaction_id: NetworkTransactionID,
        *,
        visibility: Visibility = NOTHING_HELD,
        marked_reply_paths: tuple[str, ...] = (),
    ) -> ActionReply:
        return self._answer(
            ActionCall(
                ProviderAction.STATUS,
                capability,
                attributes,
                transaction_id,
                visibility,
                marked_reply_paths,
            )
        )

    def _answer(self, call: ActionCall) -> ActionReply:
        """Honours the port as the HTTP client does: held values come back
        concealed, and the pack's marked reply fields as tags."""

        self.calls.append(call)
        failure = self._failures.get(call.action, self._failure)
        if isinstance(failure, ProviderCallFailedError) and failure.reason:
            failure.reason = call.visibility.conceal(failure.reason)
        if failure is not None:
            raise failure
        masked = mask_reply_pii(
            call.visibility.conceal_body(self._replies.get(call.action, self._reply)),
            marked_paths=call.marked_reply_paths,
            action=call.action.value,
        )
        return ActionReply(attributes=masked.attributes, visibility=masked.visibility)
