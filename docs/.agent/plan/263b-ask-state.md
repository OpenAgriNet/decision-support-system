# #263 B: ask state kept in Redis

Part of #263. Stacks on A (#193). Index: `263-text-journey.md`.

## Problem

Settlement keeps no state: each turn rebuilds the asks from the history. A
journey across turns needs the session's asks, their slots and values, and
which slots were asked, kept for the session.

## What exists already (ADR-0022)

- `SessionStore` over the `KeyValueStore` port, Redis behind it, one key per
  session (`sender_id:session_id`).
- A lock per session: one turn at a time.
- `SessionState`, today holding only `forms`. Each feature writes its own
  section.
- No Redis set, or Redis down: the session lasts the turn. Never fails the
  turn.

So B adds a section, not a store.

## Decisions

- **The whole session lives 1 hour** (was 180 seconds). One key, one time
  limit, forms included. ADR-0022 amended.
- **Asks are found by session, not by id.** Every turn loads every ask the
  session holds. Ids only need to be unique within a turn (the planner's
  evidence is keyed by them), so stored asks get turn-local ids when they
  join a turn.
- **A new ask that matches an unfulfilled ask in the session is that ask.**
  Same category, scheme and action. It goes on with the stored slots; it is
  not added twice.
- **Open asks stay** until they are fulfilled or the session's hour runs out.
  Several can be open at once.
- **Answered asks are saved too**, with their `status`.
- **Every value is saved as soon as we have it**: from intent, the schema,
  discovery, and (from C) the farmer. Except the OTP: its value is never
  stored; the slot is saved as asked or done.
- **A refused turn saves nothing.** Saved only after moderation lets it
  through.
- **PII:** values (enrolment ID, phone, description) kept raw for up to an
  hour. Redis has a password and TLS and saves nothing to disk. Encryption at
  rest left for later, written in the ADR.

## The section

```
SessionState.asks: [StoredAsk]

StoredAsk
  ask            # the Ask
  slots: [Slot]  # name, state (with its value), field, user_input_state
  status: open | settled | fulfilled | unfulfilled | errored | dropped

user_input_state: asked | pending | NA
  asked   = the question went out; we wait for it
  pending = needed, not asked yet
  NA      = not needed from the farmer
```

## Steps

Each step: test first, then code, full suite green, review, one commit.

1. **The models** (tier 1). `StoredAsk`, `user_input_state`, `status`;
   `SessionState.asks`. A JSON round trip keeps every slot state and value,
   and never the OTP's value.
2. **Save and load on a text turn** (tier 3, real Redis via
   `testcontainers`). A turn that ends with asks saves them; the next turn
   loads them. A refused turn saves nothing.
3. **One hour** (tier 3). The session's time limit is 1 hour.
4. **Stored asks join the turn.** Unfulfilled stored asks are settled again
   with their stored slots; a new ask that matches one is that ask. The
   slots asked this turn are marked `asked`. Answers unchanged for a forms
   client.
5. **Docs.** ADR-0022 amended (1 hour, PII); `DSS_ARCHITECTURE.md`;
   tech-stack line.

## Not in B

Reading the farmer's reply into a slot (C). Marking fulfilled, unfulfilled or errored (E).
