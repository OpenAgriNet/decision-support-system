# #263 B: ask state kept in Redis

Part of #263. Stacks on A. Index: `263-text-journey.md`.

## Problem

Settlement keeps no state: each turn rebuilds the asks from the history. A
journey across turns needs the open asks, their slots, and which slot was
asked last, kept for the session.

## What exists already (ADR-0022)

- `SessionStore` over the `KeyValueStore` port, Redis behind it.
- A lock per session: one turn at a time.
- `SessionState`, today holding only `forms`. Each feature writes its own
  section.
- No Redis set, or Redis down: the session lasts the turn. Never fails the
  turn.

So B adds a section, not a store.

## Design

The `AskState` from the plan, as an `asks` section of `SessionState`:

```
asks: [OpenAsk]

OpenAsk
  ask            # the Ask, with its id
  slots: [Slot]  # name, state, user_input_state
  answered: fulfilled | unfulfilled | errored | None

user_input_state: asked | pending | NA
  asked   = the question went out; we wait for it
  pending = needed, not asked yet
  NA      = not needed from the farmer
```

- **What was asked is stored.** The slots asked this turn are saved as
  `asked` (A's asking order picks them). The next turn reads the reply
  against them.
- **The OTP is never stored.** INIT slot values live in memory for the turn
  only; the slot is saved as asked or done, without its value.
- **Load** at the start of the turn, with the session lock (as forms do).
- **Save** once, at the end of a turn moderation let through. A refused turn
  saves nothing.
- **Time limit:** 1 hour (decision 2 in the index).
- **One open journey per session** (decision 3).
- **PII:** slot values (enrolment ID, phone) are kept raw for up to an hour.
  Redis already has a password, TLS and no saving to disk. Encryption at rest
  is left for later and written in the ADR.

## Steps

Each step: test first, then code, full suite green, review, one commit.

1. **The models** (tier 1). `OpenAsk`, `user_input_state`, `answered`;
   `SessionState.asks`. A round-trip through JSON keeps every slot state.
2. **Save and load** (tier 3, real Redis via `testcontainers`). A turn that
   ends with an unsettled ask saves it; the next turn loads it. A refused
   turn saves nothing.
3. **The time limit** (tier 3). Past 1 hour the asks are gone.
4. **Settlement reads the stored ask.** An open ask from the session is
   settled from its stored slots, not rebuilt. The slot asked last is marked
   `asked`; the next missing one is asked. Answers still unchanged for a
   forms client.
5. **Docs.** ADR-0022 amended (1 hour, PII); `DSS_ARCHITECTURE.md`;
   tech-stack line.

## Not in B

Reading the farmer's reply into a slot (C). Marking `answered` (E).
