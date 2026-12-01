"""Sending a farmer's details to a provider. The form path does it for a form
sent back; a text turn does it once every field was asked for (#263)."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime

from dss.core.channel.models import ClarificationText
from dss.core.forms.challenge import InitReplyWithoutChallenge
from dss.core.forms.init_flow import (
    FlowDecision,
    InitCall,
    decide_after_sent_init,
    end_for_failed_init,
    find_init_call,
)
from dss.core.forms.models import (
    ActionSchema,
    FormRecords,
    FormSubmission,
    ValidSubmission,
)
from dss.core.forms.registry import FormLookup
from dss.core.forms.service import (
    clear_awaiting_init_record,
    end_for_failed_call,
    with_form_done,
    withhold_values,
)
from dss.core.planner.models import Failure
from dss.core.provider_discovery.models import DiscoveredAnswer, ProviderCapability
from dss.core.redaction.visibility import Visibility
from dss.core.shared.models import UserTurn
from dss.orchestration.form_turn import (
    FormTurn,
    call_provider_action,
    send_init,
    warn_if_auth_refused,
)
from dss.ports.invocation import ProviderActionInvocation


@dataclass(frozen=True)
class DetailsToFile:
    # As the farmer gave them: saved while init waits, since tags last a turn.
    submission: FormSubmission
    # PII fields masked, for the call.
    details: ValidSubmission
    action: ActionSchema
    provider: ProviderCapability


@dataclass(frozen=True)
class Filed:
    response: DiscoveredAnswer
    forms: FormRecords


@dataclass(frozen=True)
class DetailsFiler:
    forms: FormLookup
    invocation_for: Callable[[UserTurn], ProviderActionInvocation]
    clarification_text: ClarificationText

    async def file(
        self,
        form_turn: FormTurn,
        filing: DetailsToFile,
        *,
        records: FormRecords,
        visibility: Visibility,
    ) -> Filed | FlowDecision:
        """A scheme that needs init gets init, and the details wait for its
        response; any other gets the details. `Filed.forms` and
        `FlowDecision.forms` are the session's form records to save."""

        # One form waits for init at a time: this form's call replaces any
        # other, even another scheme's, and even when this form needs no init.
        records = clear_awaiting_init_record(records)
        if filing.action.needs_init():
            return await self._send_init(
                form_turn, filing, records=records, visibility=visibility
            )
        return await self._send_details(
            form_turn, filing, records=records, visibility=visibility
        )

    async def _send_details(
        self,
        form_turn: FormTurn,
        filing: DetailsToFile,
        *,
        records: FormRecords,
        visibility: Visibility,
    ) -> Filed | FlowDecision:
        response = await call_provider_action(
            form_turn,
            filing.details.values,
            filing.action,
            provider=filing.provider,
            invocation=self.invocation_for(form_turn.turn),
            visibility=visibility,
        )
        if isinstance(response, Failure):
            warn_if_auth_refused(response, form_turn.ctx)
            ending = end_for_failed_call(
                withhold_values(filing.submission),
                response,
                self.clarification_text,
                action=filing.action,
            )
            return FlowDecision(forms=records, ending=ending)
        return Filed(
            response=response, forms=with_form_done(records, filing.submission)
        )

    async def _send_init(
        self,
        form_turn: FormTurn,
        filing: DetailsToFile,
        *,
        records: FormRecords,
        visibility: Visibility,
    ) -> FlowDecision:
        withheld = withhold_values(filing.submission)
        init = find_init_call(filing.details, self.forms)
        if not isinstance(init, InitCall):
            ending = end_for_failed_init(
                init, details=withheld, text=self.clarification_text
            )
            return FlowDecision(forms=records, ending=ending)
        init_reply = await send_init(
            form_turn,
            filing.details.values,
            init,
            provider=filing.provider,
            invocation=self.invocation_for(form_turn.turn),
            visibility=visibility,
        )
        if isinstance(init_reply, Failure | InitReplyWithoutChallenge):
            ending = end_for_failed_init(
                init_reply, details=withheld, text=self.clarification_text
            )
            return FlowDecision(forms=records, ending=ending)
        # A done form keeps no values; a waiting one keeps them as typed, for
        # the call after the init response.
        return decide_after_sent_init(
            records,
            filing.submission,
            provider=filing.provider,
            init=init,
            challenge=init_reply,
            text=self.clarification_text,
            now=datetime.now(UTC),
        )
