# #263 C: `settle` as a planner tool

Part of #263. Index: `263-text-journey.md`.

> **Replaced, not built.** B does this job instead: intent, which already
> reads every message, is told the open journeys and returns the values;
> code checks them. No planner tool, no extra model call. Kept as the record
> of the option not taken. See `263b-ask-state.md` and ADR-0028.

## Problem

The farmer's reply has to fill the slot asked last, or several slots at once,
in any words or language. Code can read a bare value. A sentence, a
pick-list answer in the farmer's words, or several answers in one message
need a model.

## Design

```
settlement code reads the reply for the open slots (bare values)
  ├─ every open slot read → no settle tool call
  └─ some not read → planner runs with the open slots
                     planner calls settle(ask_id)
                       code first: clean, check the asked slot's rules
                       code can't read it → LLM settlement reads the values
                       code checks every value the LLM returns
                       updates the slots in the session (memory)
                       returns Settled | NeedsInput(slot, reason)
                     settled   → planner calls select
                     not yet   → evidence "needs input" → composer asks
```

- **First turn: fill as much as possible.** The planner's first `settle`
  call reads every open farmer slot from the first message, so the farmer is
  asked only for what is still missing.
- **Later turns: the reply answers what was asked** (the `asked` slots from
  B), but a value for another open slot is taken too.
- **The asking order is A's rule, in code:** farmer fields init does not
  need, then the ones it does (enrolment ID), then the OTP
  (`challenge.response.value`). `NeedsInput` names the next group by that
  rule; the model does not pick it.
- **Code first, always.** A bare value never costs a model call, and if code
  reads every slot, the planner makes no `settle` call.
- **LLM settlement inside the tool.** One call reads every open slot of the
  ask from the message (name, label, rules or options). Its values go through
  the same code checks. A failed call leaves the slots as they were.
- **`select` refuses an unsettled ask, in code.** And it is not offered for
  one (Pydantic AI tool `prepare`). The model cannot skip `settle`.
- **The tool never writes Redis.** It updates the session in memory; the
  orchestrator saves once at the end of the turn (B).
- **PII:** the planner sees redaction tags. The tool puts the real values
  back before checking and saving.
- **Discovery** keeps results for unsettled asks, so an ask settled in this
  turn can go to `select` in the same run. #192's narrowing becomes "asks the
  planner may serve".
- **Model:** the LLM settlement call uses an existing model binding (intent's
  by default). No new model.

## Steps

Each step: test first, then code, full suite green, review, one commit.

1. **Code reads a bare value** (tier 1). Clean (spaces, dashes, Hindi
   digits), check the field's rules, return `Resolved` or `Unresolved` with
   the reason. Only for the slot asked last.
2. **LLM settlement** (tier 1, port mocked). One call for all open slots;
   values checked by code; a value outside the options dropped; a failed call
   changes nothing.
3. **The `settle` tool** (tier 3, real agent, scripted model). Calls 1 then
   2; updates the session; returns `Settled` or `NeedsInput(slot, reason)`.
4. **`select` gated** (tier 3). Not offered and refused for an unsettled
   ask; offered once `settle` returns `Settled`, in the same run.
5. **Orchestrator** (tier 3). The planner runs when an ask has open slots and
   code could not read the reply. Three values in one reply; a value that
   breaks a rule is asked again with the reason.
6. **Docs.** ADR (settle tool; amends ADR-0027); `DSS_ARCHITECTURE.md`;
   tech-stack line.
7. **Speed check.** Benchmark a reply turn that code reads vs one that needs
   the tool.

## Not in C

Filing and OTP through `select` (D). Try limit, `answered`, stale asks (E).
