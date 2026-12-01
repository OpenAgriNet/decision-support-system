"""Sending a farmer's details to a provider. The form path does it for a form
sent back; a text turn does it once every field was asked for (#263)."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from datetime import UTC, datetime

from dss.adapters.observability.tracing import TurnRecorder
from dss.core.channel.models import ClarificationText
from dss.core.forms.challenge import InitReplyWithoutChallenge
from dss.core.forms.init_flow import (
    InitCall,
    WaitingFlow,
    decide_after_failed_init_response,
    decide_after_sent_init,
    decide_with_no_waiting_flow,
    end_for_failed_init,
    end_for_session_not_kept,
    find_init_call,
    find_waiting_flow,
    with_details_form_done,
)
from dss.core.forms.models import (
    ActionSchema,
    FieldValue,
    FlowEnding,
    FormAwaitingInit,
    FormRecords,
    FormSubmission,
    ValidSubmission,
)
from dss.core.forms.registry import FormLookup
from dss.core.forms.service import (
    as_text_only,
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
from dss.core.settlement.field_slots import (
    init_values_from_slots,
    submission_from_slots,
    text_form_id,
)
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
class InitResponseToSend:
    flow: WaitingFlow
    # The saved details, for the call.
    details: ValidSubmission
    init_response: ValidSubmission
    # As sent, values withheld: a failure's answer names it.
    init_submission: FormSubmission


@dataclass(frozen=True)
class Filed:
    response: DiscoveredAnswer


@dataclass(frozen=True)
class AwaitingInitResponse:
    """The details wait in the session for the farmer's OTP. `ending` is the
    form path's: the OTP form."""

    ending: FlowEnding


@dataclass(frozen=True)
class InitResponseNotUsed:
    """The provider did not use the OTP (refused, or never reached): the
    details wait for another. `ending` says why, with the OTP form back."""

    ending: FlowEnding


@dataclass(frozen=True)
class NotFiled:
    ending: FlowEnding


type FilingOutcome = Filed | AwaitingInitResponse | InitResponseNotUsed | NotFiled


@dataclass(frozen=True)
class DetailsFiler:
    """Saves each form record change to the session as it makes it, so the
    session is right whatever happens next."""

    forms: FormLookup
    invocation_for: Callable[[UserTurn], ProviderActionInvocation]
    clarification_text: ClarificationText

    async def file(
        self,
        form_turn: FormTurn,
        filing: DetailsToFile,
        *,
        session: Session,
        visibility: Visibility,
    ) -> FilingOutcome:
        """A scheme that needs init gets init, and the details wait for its
        response; any other gets the details."""

        # One form waits for init at a time: this form's call replaces any
        # other, even another scheme's, and even when this form needs no init.
        session.update_forms(clear_awaiting_init_record(session.forms))
        if filing.action.needs_init():
            return await self._send_init(
                form_turn, filing, session=session, visibility=visibility
            )
        return await self._send_details(
            form_turn, filing, session=session, visibility=visibility
        )

    async def answer_init(
        self,
        form_turn: FormTurn,
        sending: InitResponseToSend,
        *,
        session: Session,
        visibility: Visibility,
    ) -> FilingOutcome:
        """The details sent with the farmer's OTP. A wrong OTP the provider
        lets them try again waits for another."""

        flow = sending.flow
        # Removed before the call: a crash after it must not leave a response
        # that may have reached the provider open to be used again. A failure
        # the provider never took puts it back (`decide_after_failed_init_response`).
        session.update_forms(clear_awaiting_init_record(session.forms))
        response = await call_provider_action(
            form_turn,
            sending.details.values,
            flow.action,
            provider=flow.entry.provider,
            invocation=self.invocation_for(form_turn.turn),
            visibility=visibility,
            init_values=sending.init_response.values,
        )
        if isinstance(response, Failure):
            warn_if_auth_refused(response, form_turn.ctx)
            decision = decide_after_failed_init_response(
                session.forms,
                flow,
                response,
                init_response=sending.init_submission,
                init_form=sending.init_response.definition,
                text=self.clarification_text,
                now=datetime.now(UTC),
            )
            session.update_forms(decision.forms)
            if _is_awaiting_init(decision.forms):
                return InitResponseNotUsed(ending=decision.ending)
            return NotFiled(ending=decision.ending)
        session.update_forms(with_details_form_done(session.forms, flow))
        return Filed(response=response)

    async def _send_details(
        self,
        form_turn: FormTurn,
        filing: DetailsToFile,
        *,
        session: Session,
        visibility: Visibility,
    ) -> Filed | NotFiled:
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
            return NotFiled(ending=ending)
        session.update_forms(with_form_done(session.forms, filing.submission))
        return Filed(response=response)

    async def _send_init(
        self,
        form_turn: FormTurn,
        filing: DetailsToFile,
        *,
        session: Session,
        visibility: Visibility,
    ) -> AwaitingInitResponse | NotFiled:
        withheld = withhold_values(filing.submission)
        init = find_init_call(filing.details, self.forms)
        if not isinstance(init, InitCall):
            ending = end_for_failed_init(
                init, details=withheld, text=self.clarification_text
            )
            return NotFiled(ending=ending)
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
            return NotFiled(ending=ending)
        # A done form keeps no values; a waiting one keeps them as typed, for
        # the call after the init response.
        sent = decide_after_sent_init(
            session.forms,
            filing.submission,
            provider=filing.provider,
            init=init,
            challenge=init_reply,
            text=self.clarification_text,
            now=datetime.now(UTC),
        )
        session.update_forms(sent.forms)
        return AwaitingInitResponse(ending=sent.ending)


def _is_awaiting_init(forms: FormRecords) -> bool:
    return any(isinstance(entry, FormAwaitingInit) for entry in forms.values())


@dataclass(frozen=True)
class _TextForm:
    ask: Ask
    frame: Frame
    filing: DetailsToFile
    # The OTP, once the farmer gave it.
    init_values: Mapping[str, str]


@dataclass(frozen=True)
class TextFormFiler:
    """Files each settled ask of a text-only turn that has a form: every field
    it needs was asked for in text. One waiting on init gets its OTP sent."""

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
        filing = TextFiling(filed=())
        for text_form in self._find_text_forms(turn, result):
            filing = await self._file_one(
                form_turn,
                text_form,
                filing=filing,
                session=session,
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
        session: Session,
        visibility: Visibility,
    ) -> TextFiling:
        if text_form is None:
            ending = end_for_unknown_form(self.filer.clarification_text)
            return replace(filing, ending=ending)
        if _is_waiting_for_init(session.forms, text_form) and not text_form.init_values:
            return _with_init_asked(filing, text_form)
        outcome = await self._send(
            form_turn, text_form, session=session, visibility=visibility
        )
        match outcome:
            case Filed(response=response):
                return replace(filing, filed=(*filing.filed, (text_form.ask, response)))
            case AwaitingInitResponse():
                return _with_init_asked(filing, text_form)
            case InitResponseNotUsed(ending=ending):
                # The OTP is asked again, and the farmer is told why.
                return replace(
                    _with_init_asked(filing, text_form), ending=as_text_only(ending)
                )
            case NotFiled(ending=ending):
                return replace(filing, ending=ending)

    async def _send(
        self,
        form_turn: FormTurn,
        text_form: _TextForm,
        *,
        session: Session,
        visibility: Visibility,
    ) -> FilingOutcome:
        if _is_waiting_for_init(session.forms, text_form):
            return await self._answer_init(
                form_turn, text_form, session=session, visibility=visibility
            )
        # Before init: the OTP's reply could never find the details again.
        if text_form.filing.action.needs_init() and not session.is_kept:
            return NotFiled(end_for_session_not_kept(self.filer.clarification_text))
        return await self.filer.file(
            form_turn, text_form.filing, session=session, visibility=visibility
        )

    async def _answer_init(
        self,
        form_turn: FormTurn,
        text_form: _TextForm,
        *,
        session: Session,
        visibility: Visibility,
    ) -> FilingOutcome:
        text = self.filer.clarification_text
        details = text_form.filing.details
        init = find_init_call(details, self.filer.forms)
        if not isinstance(init, InitCall):
            withheld = withhold_values(text_form.filing.submission)
            return NotFiled(end_for_failed_init(init, details=withheld, text=text))
        flow = find_waiting_flow(
            session.forms,
            init.init_form.context,
            self.filer.forms,
            ask_for=lambda _: text_form.ask,
        )
        if not isinstance(flow, WaitingFlow):
            decision = decide_with_no_waiting_flow(session.forms, flow, text)
            session.update_forms(decision.forms)
            return NotFiled(decision.ending)
        init_submission = FormSubmission(
            form_id=text_form_id(text_form.ask.id),
            context=init.init_form.context,
            submission_id=text_form.filing.submission.submission_id,
            values=tuple(
                FieldValue(name=name, value=value)
                for name, value in text_form.init_values.items()
            ),
        )
        init_response = validate_submission(init_submission, self.filer.forms)
        if not isinstance(init_response, ValidSubmission):
            return NotFiled(end_for_unknown_form(text))
        return await self.filer.answer_init(
            form_turn,
            InitResponseToSend(
                flow=flow,
                details=flow.details,
                init_response=init_response,
                init_submission=withhold_values(init_submission),
            ),
            session=session,
            visibility=visibility,
        )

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
            init_values=init_values_from_slots(frame.slots),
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
    asked = {slot.name for slot in init_slots}
    return AskSettlement(
        text_form.ask,
        NeedsClarification(init_slots),
        Frame(
            (
                *(slot for slot in text_form.frame.slots if slot.name not in asked),
                *init_slots,
            )
        ),
    )


def _is_waiting_for_init(forms: FormRecords, text_form: _TextForm) -> bool:
    return isinstance(forms.get(text_form_id(text_form.ask.id)), FormAwaitingInit)


def _with_init_asked(filing: TextFiling, text_form: _TextForm) -> TextFiling:
    return replace(
        filing, awaiting_init=(*filing.awaiting_init, _asking_for_init(text_form))
    )
