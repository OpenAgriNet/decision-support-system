"""Sending a farmer's details to a provider. The form path does it for a form
sent back; a text turn does it once every field was asked for (#263)."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime

from dss.adapters.observability.tracing import TurnRecorder
from dss.core.channel.models import ClarificationText
from dss.core.forms.challenge import InitReplyWithoutChallenge
from dss.core.forms.init_flow import (
    FlowDecision,
    InitCall,
    decide_after_sent_init,
    end_for_failed_init,
    end_for_session_not_kept,
    find_init_call,
)
from dss.core.forms.models import (
    ActionSchema,
    FlowEnding,
    FormRecords,
    FormSubmission,
    ValidSubmission,
)
from dss.core.forms.registry import FormLookup
from dss.core.forms.service import (
    clear_awaiting_init_record,
    end_for_failed_call,
    end_for_unknown_form,
    validate_submission,
    with_form_done,
    withhold_values,
)
from dss.core.intent.models import Ask
from dss.core.planner.models import Failure
from dss.core.provider_discovery.models import DiscoveredAnswer, ProviderCapability
from dss.core.redaction.visibility import Visibility
from dss.core.settlement.field_slots import submission_from_slots, text_form_id
from dss.core.settlement.models import (
    AskSettlement,
    Frame,
    Missing,
    NeedsClarification,
    Slot,
)
from dss.core.shared.models import TextQuery, TurnContext, UserTurn
from dss.orchestration.form_offer import find_forms, form_context_for
from dss.orchestration.form_turn import (
    FormTurn,
    call_provider_action,
    send_init,
    warn_if_auth_refused,
)
from dss.orchestration.session import Session
from dss.orchestration.text_filing import TextFiling
from dss.orchestration.turn import TurnResult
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
class AwaitingInitResponse:
    """Init went out; the details wait in `forms` for the farmer's OTP.
    `ending` is the form path's: the OTP form."""

    forms: FormRecords
    ending: FlowEnding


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
    ) -> Filed | AwaitingInitResponse | FlowDecision:
        """A scheme that needs init gets init, and the details wait for its
        response; any other gets the details. A `FlowDecision` is a call that
        failed. Each result's `forms` are the session's form records to
        save."""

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
    ) -> AwaitingInitResponse | FlowDecision:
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
        sent = decide_after_sent_init(
            records,
            filing.submission,
            provider=filing.provider,
            init=init,
            challenge=init_reply,
            text=self.clarification_text,
            now=datetime.now(UTC),
        )
        return AwaitingInitResponse(forms=sent.forms, ending=sent.ending)


@dataclass(frozen=True)
class _TextForm:
    ask: Ask
    frame: Frame
    filing: DetailsToFile


@dataclass(frozen=True)
class TextFormFiler:
    """Files each settled ask of a text-only turn that has a form: every field
    it needs was asked for in text."""

    filer: DetailsFiler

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
        form_turn = FormTurn(turn=turn, ctx=ctx, recorder=recorder)
        filing = TextFiling(filed=(), records=session.forms)
        # One at a time: each call's records are the next one's.
        for text_form in self._find_text_forms(turn, result):
            filing = await self._file_one(
                form_turn,
                text_form,
                filing=filing,
                is_session_kept=session.is_kept,
                visibility=visibility,
            )
            if filing.ending is not None:
                break
        return filing

    async def _file_one(
        self,
        form_turn: FormTurn,
        text_form: _TextForm | None,
        *,
        filing: TextFiling,
        is_session_kept: bool,
        visibility: Visibility,
    ) -> TextFiling:
        text = self.filer.clarification_text
        if text_form is None:
            return replace(filing, ending=end_for_unknown_form(text))
        # Before init: the OTP's reply could never find the details again.
        if text_form.filing.action.needs_init() and not is_session_kept:
            return replace(filing, ending=end_for_session_not_kept(text))
        outcome = await self.filer.file(
            form_turn,
            text_form.filing,
            records=filing.records,
            visibility=visibility,
        )
        match outcome:
            case Filed():
                return replace(
                    filing,
                    records=outcome.forms,
                    filed=(*filing.filed, (text_form.ask, outcome.response)),
                )
            case AwaitingInitResponse():
                return replace(
                    filing,
                    records=outcome.forms,
                    awaiting_init=(*filing.awaiting_init, _asking_for_init(text_form)),
                )
            case FlowDecision():
                return replace(filing, records=outcome.forms, ending=outcome.ending)

    def _find_text_forms(
        self, turn: UserTurn[TextQuery], result: TurnResult
    ) -> tuple[_TextForm | None, ...]:
        """None for one whose details no longer pass the form's checks: the
        pack changed since its fields were asked."""

        frames = {settled.ask.id: settled.frame for settled in result.settlements}
        with_forms = find_forms(result.discovery, self.filer.forms)
        return tuple(
            self._text_form(
                discovered.ask,
                frames[discovered.ask.id],
                provider=discovered.capabilities[0],
                submission_id=turn.transaction_id,
            )
            for discovered in result.discovery.asks
            if discovered.ask.id in with_forms
        )

    def _text_form(
        self,
        ask: Ask,
        frame: Frame,
        *,
        provider: ProviderCapability,
        submission_id: str,
    ) -> _TextForm | None:
        context = form_context_for(ask)
        action = self.filer.forms.action_schema(context) if context else None
        if context is None or action is None:
            return None
        submission = submission_from_slots(
            context,
            frame.slots,
            form_id=text_form_id(ask.id),
            submission_id=submission_id,
        )
        details = validate_submission(submission, self.filer.forms)
        if not isinstance(details, ValidSubmission):
            return None
        return _TextForm(
            ask=ask,
            frame=frame,
            filing=DetailsToFile(
                submission=submission,
                details=details,
                action=action,
                provider=provider,
            ),
        )


def _asking_for_init(text_form: _TextForm) -> AskSettlement:
    """The ask waits on what init sent (the OTP), asked like any field."""

    init_slots = tuple(
        Slot(field.path, Missing(), field=field)
        for field in text_form.filing.action.init_fields()
    )
    return AskSettlement(
        text_form.ask,
        NeedsClarification(init_slots),
        Frame((*text_form.frame.slots, *init_slots)),
    )
