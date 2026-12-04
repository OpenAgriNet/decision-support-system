# ADR-0028: Conceal Marked Values at Every Sink

- **Status:** ACCEPTED
- **Date:** 2026-12-04
- **Deciders:** DSS implementation

---

## 1. Context and Problem Statement

A pack marks personal fields with `x-oan-pii`: the enrolment number, the
phone, the complaint, the OTP. The DSS swaps a marked value for a tag
before any model call, so prompts and traces see `«form_init_…»`, not
the value (OpenAgriNet/engineering-tracker#210).

Three gaps remained:

- **The OTP came back raw.** A provider that echoed the OTP in a reply or
  an error left it raw. It reached the composer's prompt, the provider
  stage's span, and the debug log. The DSS never looked for it, because a
  4-digit code can match a year or an amount.
- **Reply fields were not tagged.** Marked fields in a provider's
  reply (the desk's reply, the stored complaint) were not tagged.
- **Nothing scrubbed before export.** A crash's message went out over
  OTLP as it was. Nothing in the process stood between a span or a log
  record and its exporter.

## 2. Decision Drivers

1. No marked value reaches a model, a span, a log record or stderr.
   A tag may.
2. The OTP still reaches the one provider that asked for it.
3. The farmer still reads their own values in the answer.
4. A new leak path is caught by default, not by remembering a rule.
5. The pack decides what is personal. The DSS keeps no field list.

## 3. Considered Options

1. **A collector processor.** Pattern rules in the OpenTelemetry
   Collector.
2. **Logfire's scrubbing callback.** Logfire can scrub attributes.
3. **A processor beside logfire's exporter.**
4. **The DSS owns the exporters and wraps them** with a processor that
   conceals the turn's held values.

## 4. Decision Outcome

Chosen option: **4**, with three changes at the source.

- **An echoed OTP is concealed.** A credential is matched only where it
  stands alone, so `2026-12-04`, `Rs 20265` and `ID-2026` are left
  alone. The OTP is put back only in the request to the provider and in
  the farmer's answer.
- **Marked reply fields are tagged.** The pack's `comesBack` paths that
  carry the mark become `«reply_<action>_<field>_<n>»` as the reply is
  read, before the debug line is written. The farmer's answer reveals
  them.
- **Each turn holds its values for telemetry.** Every place that makes a
  tag also records it for the turn. A form's raw values are held, as
  withheld, until masking gives them tags, so a crash in the check
  cannot quote them.
- **Each sink conceals what it exports.** The span exporter, the log
  exporter and the stderr formatter replace any held value with its tag.
  A concealer that fails exports `«withheld»`, never the value.

Option 1 cannot know a turn's values, only patterns. Option 2 matches
attribute names, not values. Option 3 cannot work: every processor gets
the same span, so one beside the exporter cannot change what it sends.

## 5. Consequences

- The DSS builds its OTLP span and log exporters itself. Logfire is
  told to build none, for that one call. A deployer's
  `OTEL_TRACES_EXPORTER=none` is still honoured. A boot test against a
  local OTLP server checks that one concealed copy leaves. A logfire
  upgrade must pass it.
- Langfuse now gets tags, not marked values, even with message content
  on.
- Each exported string is scanned once per held value. A turn holds a
  few.
- Accepted gaps:
  - Metrics are not scanned. Their labels are a fixed set.
  - The SDK cuts long attributes before export, so a value split by
    the cut is not found.
  - `OTP4821` and `otp-4821` are not found. `OTP:4821` is.
  - A 4xx body is concealed only by values already held. Its fields
    are not the reply's, so the pack's marks do not apply.
  - `select` replies have no marked paths; only held values are
    concealed there.
  - A log line written after its request ends finds no turn.
  - A span that never ends keeps its turn's values in memory.
  - Two replies of one action in one turn would share tags. One turn
    calls one provider today.
  - Nothing counts how often a sink, rather than the source, hid a
    value. A count would show a leak upstream.
  - The counters #210 asks for (OTPs sent, OTP calls refused,
    identifiers replaced) are left to a follow-up.
- A form's raw values are held, as withheld, until masking tags them.
  A form with errors is never masked, so they are held for the whole
  turn.
- uvicorn prints a crash's traceback itself; its formatter is wrapped
  too.
- A turn outside a request (a worker, a benchmark) holds its own values,
  and forgets them when it ends.
- The debug line of an `init`, `support` or `status` reply holds the
  reply's attributes, tagged, not the whole body.
- The boot test must stay in the every-commit suite: it is what guards
  the logfire upgrade.
