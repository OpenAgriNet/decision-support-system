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
from dss.core.settlement.models import AskSettlement
from dss.core.shared.models import TextQuery, TurnContext, UserTurn
from dss.orchestration.session import Session
from dss.orchestration.turn import TurnResult


@dataclass(frozen=True)
class TextFiling:
    # The provider's answer to each form filed, for the composer.
    filed: tuple[tuple[Ask, DiscoveredAnswer], ...]
    # The session's form records to save.
    records: FormRecords
    # Asks whose init went out, each now asking the farmer for the OTP.
    awaiting_init: tuple[AskSettlement, ...] = ()
    # Set when a form could not be filed: the turn ends with it.
    ending: FlowEnding | None = None

    @property
    def handled_ask_ids(self) -> frozenset[AskId]:
        """Asks the planner must not see: filing took them."""

        return frozenset(
            (
                *(ask.id for ask, _ in self.filed),
                *(waiting.ask.id for waiting in self.awaiting_init),
            )
        )


class FileTextForms(Protocol):
    async def __call__(  # noqa: PLR0913
        self,
        turn: UserTurn[TextQuery],
        *,
        result: TurnResult,
        ctx: TurnContext,
        recorder: TurnRecorder,
        session: Session,
        visibility: Visibility,
    ) -> TextFiling:
        """Reads the session; saving what it returns is the caller's."""
