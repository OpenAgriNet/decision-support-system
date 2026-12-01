"""What filing a text journey's forms leaves for the rest of the turn (#263).
Apart from the filer, which needs the form path's steps: those import the
orchestrator, and the orchestrator needs this."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from dss.adapters.observability.tracing import TurnRecorder
from dss.core.forms.models import FlowEnding, FormRecords
from dss.core.intent.models import Ask, AskId
from dss.core.provider_discovery.models import DiscoveredAnswer
from dss.core.redaction.visibility import Visibility
from dss.core.shared.models import TextQuery, TurnContext, UserTurn
from dss.orchestration.turn import TurnResult


@dataclass(frozen=True)
class TextFiling:
    # The provider's answer to each form filed, for the composer.
    filed: tuple[tuple[Ask, DiscoveredAnswer], ...]
    # The session's form records to save.
    records: FormRecords
    # Set when a form could not be filed: the turn ends with it.
    ending: FlowEnding | None = None

    @property
    def filed_ask_ids(self) -> frozenset[AskId]:
        return frozenset(ask.id for ask, _ in self.filed)


class FileTextForms(Protocol):
    async def __call__(  # noqa: PLR0913
        self,
        turn: UserTurn[TextQuery],
        *,
        result: TurnResult,
        ctx: TurnContext,
        recorder: TurnRecorder,
        records: FormRecords,
        visibility: Visibility,
    ) -> TextFiling: ...
