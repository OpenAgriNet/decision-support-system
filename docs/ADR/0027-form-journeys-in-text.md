# ADR-0027: Form Journeys in Text

- **Status:** PROPOSED
- **Date:** 2026-11-30
- **Deciders:** DSS implementation
- **Amends:** ADR-0022 (time limit, what a session holds)

---

## 1. Context and Problem Statement

A farmer files a complaint or checks a status through a form (ADR-0022).
Some clients can only show text: SMS, a text-only chat, later voice. They
can't show a form, so the journey stops (epic #261).

The farmer should give the form's inputs as answers to questions, across
turns, and the DSS should remember them until it can file.

## 2. Decision Drivers

1. One form, two ways to fill it. The text path checks and files exactly as
   the form path does.
2. Clients that show forms see no change.
3. The farmer is asked only for what they must give, in a sensible order.
4. A pack can rename or drop a field without breaking the code.
5. A farmer can leave to find an ID and come back.
6. The OTP is never stored.

## 3. Considered Options

Where the fields come from:

1. **The form registry's `ActionSchema`**, read from the API packs at boot.
2. **The discovery response**, per turn.

How long a session lives:

1. **One time limit for the whole session**, one key.
2. **A longer limit for asks only**, a second key.

## 4. Decision Outcome

Fields: option 1. Time limit: option 1.

- **The client says it can't show forms:** `acceptsForms: false` in
  `message.attributes.response`. Default `true`: the form, as before.
- **A form's fields become slots** once intent names one form and discovery
  found a provider for it. They come from the `ActionSchema`. Discovery says
  who serves the ask, not what a call needs. Each field's source says who
  fills it:
  - fixed: from the schema;
  - provider (`provider.id`, `provider.descriptor.name`): from the
    top-ranked provider discovery found that turn;
  - farmer: asked;
  - init (the OTP): no slot until init has run.
- **Code decides the asking order**, not the planner or the composer:
  action, scheme and place first, one at a time; then the fields init does
  not need; then the ones it needs (read from the scheme's init schema, never
  by name); then the OTP. A scheme with no init asks every field at once.
- **The composer asks for the group** by the fields' labels and choices,
  never their paths. No form block is sent.
- **The session holds the turn's asks.** Each with its form fields' values
  and whether each was asked. Action, scheme and place are read again from
  the stored ask. Saved only on a turn moderation let through.
- **An open form journey goes on** when the message names it again or names
  no ask of its own (a bare reply). A new ask with the same category,
  interaction, scheme and action is that ask: it keeps the new reading and
  goes on with the stored values. When the farmer asks about something else,
  that is answered and the journey waits in the session, untouched: asking
  for its fields beside every other question would nag. Other asks (weather,
  prices) are read again from the history, as before.
- **A session lives one hour**, was 180 seconds. One key, forms included.

## 5. Consequences

- A farmer's form values stay in Redis for up to an hour, not three minutes:
  enrolment ID, phone, description. Redis already has a password and TLS and
  never saves to disk. Encrypting values at rest is left for later.
- The OTP is still never stored.
- A form journey survives a turn about something else without nagging, and a
  repeated request does not start a second journey.
- Until the farmer's reply is read into a slot (#263, the planner's `settle`
  tool), a text-only client is asked the same group each turn. No client sends
  `acceptsForms: false` yet.
- Answered asks are kept too; marking them fulfilled, unfulfilled or errored
  comes later (#263).
