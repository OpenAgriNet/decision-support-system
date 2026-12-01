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
- **An ask keeps one id for the whole session.** A new ask gets the next id
  no stored ask has.
- **Intent reads each open form journey, and its values.** It is told the
  session's open asks by id: category, scheme, action, and each field's
  name, label and choices, and whether it is given or asked last. Never a
  value the farmer gave. For each it returns `{ask_id, status, values}`:
  whether the message `continues` it ('PMK1234', 'my kisan complaint'),
  leaves it to `wait` ('full form of PMFBY', 'will it rain?') or `drops` it
  ('forget the complaint'), and, for one that continues, the value the
  message gives for each field ('paisa nahi aaya' maps to the payment
  choice). One call does both, beside moderation; the planner needs no
  `settle` tool to read replies.
- **Code decides what is kept.** Intent reads the redacted message, so a
  value may be a tag (`«pm_kisan_id_1»`): it is swapped back for the real
  value; one that cannot be (a destroyed Aadhaar) is left out. Each value is
  checked against its field's rules, the form path's own check; one that
  breaks them is asked again. A journey that continues joins the turn with
  its values. One that waits stays in the session, untouched: asking for its
  fields beside every other question would nag. One that is dropped is
  closed as `dropped`. Code backs intent up: a new ask with the same
  category, interaction, scheme and action is that journey, so a repeat
  never starts a second one; and with nothing said of it, a message with no
  ask of its own (a bare reply) continues the journey. Other asks (weather,
  prices) are read again from the history, as before.
- **A session lives one hour**, was 180 seconds. One key, forms included.

## 5. Consequences

- A farmer's form values stay in Redis for up to an hour, not three minutes:
  enrolment ID, phone, description. Redis already has a password and TLS and
  never saves to disk. Encrypting values at rest is left for later.
- The OTP is still never stored.
- A form journey survives a turn about something else without nagging, and a
  repeated request does not start a second journey.
- Values given in the first message, before the form is known, are not
  read: the farmer is asked for them. A value that breaks a rule is asked
  again without saying why yet: the reason would show the value to the
  composer. No client sends `acceptsForms: false` yet.
- Closed asks are kept for the session too. An answer is `fulfilled`,
  `unfulfilled`, `errored` or `dropped`; marking the first three comes later
  (#263).
- Intent's prompt grows by one short section when a journey is open.
