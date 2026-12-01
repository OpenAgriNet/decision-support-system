# Asking for form fields on any channel

Brainstorm, not a decision. Example flow: a PM-KISAN grievance, which needs an
OTP. PM-KISAN filing (`PMKISANSupport`) needs these farmer fields:
`enrolmentId`, `grievance.category.code` (pick list), `grievance.description`
(long text), then the OTP (`challenge.response.value`, secret) after `init`.

## Decision 0: the composer does not write the schema

The `form` block is already the "needs input". `FormDefinition` holds the
fields, their kind, their rules and their PII class, all from the schema pack.
An LLM writing the schema could invent or drop fields. So:

- **Code** (settlement, form step) says what is missing.
- **The channel rule** says how much to ask this turn.
- **The composer** only words the question.

## Decision 1: where the channel handler lives

Three jobs, all run by the orchestrator. The Experience API only delivers.

```mermaid
flowchart LR
  subgraph DSS [DSS - orchestrator runs all]
    I[Intent ∥ Moderation] --> S[Settlement + form step<br/>code: what's missing]
    S --> P[Channel policy<br/>core/channel, code:<br/>which fields this turn]
    P --> C[Composer<br/>LLM: words the question<br/>in target_lang]
    C --> F[Channel shaper<br/>code: SSML, strip markdown,<br/>citations, URLs, attach form block]
  end
  F --> X[Experience API / channel<br/>delivers only]
```

| Place | Pros | Cons |
|---|---|---|
| Channel rule before composer, shaper after (recommended) | One LLM call. Field order is code, tested at tier 1. Has the session store. | New stage in the orchestrator. |
| After the composer only | Composer untouched. | Must re-read prose, or a second LLM call. Bad for voice latency. |
| Inside the composer | No new stage. | Field order lives in a prompt. Hard to test. Composer streams. |
| In the Experience API | DSS unchanged. | Every channel builds its own dialog manager. |

## Decision 2: how answers are collected

The DSS never pauses mid-run. Each turn ends `requires_input` and saves what it
has. The next turn picks up from it.

### Today on web (baseline)

```mermaid
sequenceDiagram
  actor F as Farmer
  participant X as Exp API (web)
  participant D as DSS
  participant R as Redis
  participant P as PM-KISAN desk
  F->>X: "my kisan money didn't come"
  X->>D: text turn
  D-->>X: question: new complaint or check old? (settlement: action)
  F->>X: "new complaint"
  X->>D: text turn
  D-->>X: form block {enrolmentId, category, description}
  F->>X: fills form
  X->>D: form submission
  D->>P: init(enrolmentId)
  P-->>F: OTP by SMS
  D->>R: save details, awaiting init
  D-->>X: OTP form (secret field)
  F->>X: OTP
  X->>D: form (init context)
  D->>R: load details
  D->>P: support(details + OTP)
  P-->>D: ticketNo
  D-->>X: "Filed. Ticket 1234"
```

### Option A: the channel asks everything, sends the whole form

```mermaid
sequenceDiagram
  actor F as Farmer
  participant V as Voice bot (Exp API)
  participant D as DSS
  participant P as PM-KISAN
  V->>D: "my kisan money didn't come" (+ "new complaint")
  D-->>V: form block (schema)
  loop each field - voice bot's own dialog
    V->>F: "What is your enrolment ID?"
    F->>V: answer → bot parses, checks FieldRules
  end
  V->>D: form submission (all 3)
  D->>P: init
  D-->>V: OTP form
  V->>F: "Tell me the OTP" → F answers
  V->>D: OTP form
  D->>P: support → ticket
```

- **Pros:** no DSS change. Each answer is fast. DSS stays stateless while
  fields are collected.
- **Cons:** every channel rebuilds parsing, checks, retries and corrections in
  every language. Moderation never sees the answers. Behavior differs per
  channel. Provider meaning leaks to the apps, which ADR-0022 rejected.

### Option B: one question per turn, full pipeline each turn

```mermaid
sequenceDiagram
  actor F as Farmer
  participant V as Voice
  participant D as DSS (intent→mod→settle→discovery→composer)
  participant R as Redis
  V->>D: "new complaint"
  D->>R: frame {enrolmentId?, category?, description?}
  D-->>V: "What is your enrolment ID?"
  V->>D: "PB 1234 5678"
  Note over D: full pipeline: intent may read this as a new ask ❌
  D->>R: fill enrolmentId
  D-->>V: "What went wrong: payment, Aadhaar, or other?"
  Note over V,D: repeat per field, then init/OTP as today
```

- **Pros:** one brain for every channel. Moderation on every answer.
  Digressions work.
- **Cons:** 2–3 LLM calls per answer, seconds of silence per question. Intent
  misreads bare values. Discovery runs again for nothing. Highest cost.

### Option C (recommended): one question per turn, form-filling shortcut

```mermaid
flowchart TD
  T[Voice turn] --> L{Session has open frame?}
  L -->|no| FULL[Full pipeline as today]
  FULL -->|form ask| NEW[Create frame from FormDefinition → Redis]
  L -->|yes| FILL["Moderation ∥ slot extractor<br/>(small LLM call: fill ANY fields this answer has)"]
  FILL -->|not an answer: cancel / new question| FULL
  FILL --> V[Check against FieldRules, code]
  V -->|bad value| ASK
  V --> M{Missing fields?}
  NEW --> M
  M -->|yes| ASK[Channel policy picks next field → composer words it → requires_input]
  M -->|no| CONF["Read back + confirm<br/>(voice: 'File complaint for ID PB…? yes/no')"]
  CONF -->|yes| SUB[Build FormSubmission internally → existing form_path]
  SUB --> INIT[init → OTP sent → ask OTP, keypad hint]
  INIT --> OTP[OTP turn → support → ticket]
```

One PM-KISAN voice call under option C:

```mermaid
sequenceDiagram
  actor F as Farmer
  participant V as Voice
  participant D as DSS
  participant R as Redis
  participant P as PM-KISAN
  F->>V: "kisan money stopped, want to complain"
  V->>D: turn (channel=voice)
  D->>R: frame {enrolmentId, category, description}
  D-->>V: "Tell me your PM-Kisan registration number" (requires_input)
  F->>V: "PB12345678, payment stopped since March"
  V->>D: turn
  Note over D: fast path fills enrolmentId + category + description
  D-->>V: "Filing complaint for PB1234 5678: payment stopped. Shall I go ahead?"
  F->>V: "yes"
  V->>D: turn
  D->>P: init(enrolmentId)
  P-->>F: SMS OTP
  D-->>V: "I sent a code to your phone. Type it on the keypad." (hint: dtmf, secret)
  F->>V: keypad 482913
  V->>D: form turn (init context)
  D->>P: support
  D-->>V: "Done. Your ticket number is 7 7 1 2."
```

- **Pros:** one flow for every channel (web is the same frame, "ask all", form
  block). The shortcut skips intent, discovery and the planner. One answer can
  fill several fields. After collecting, the existing submit → `init` → OTP path
  runs unchanged. Checks stay in one place (FieldRules). Matches #243's slot
  model.
- **Cons:** new code (extractor, frame in Redis, way back to the full pipeline).
  One small LLM call plus moderation per answer. The extractor must tell an
  answer from a new question. More PII in Redis across more turns.

## Order of questions

- One field per turn on voice, all on web. Two short fields may go together.
  Long text goes last, alone.
- Order: action, then scheme (as #243) → identifiers (enrolment ID, so a bad ID
  fails early) → pick lists → free text → confirm → only then `init`, because
  the OTP clock starts at `init`.

## Problems to settle

1. **Redis keeps entries 180 s** (ADR-0022). Four questions, a confirm and an
   OTP will run past that. Refresh the time limit each turn, with an upper limit
   for the whole flow.
2. **History masks values**, so partial answers can't be rebuilt from history.
   The frame must live in Redis. That reverses "text turns write nothing" and
   amends ADR-0022.
3. **A spoken OTP lands in the speech-to-text transcript and vendor logs.**
   Secret and credential fields get a keypad hint. Voice never reads them back.
4. **Feature phones often can't read an SMS during a call.** May need "call back
   when you have the code", with a longer time limit. Product question.
5. **Spoken digits need cleaning** ("nine eight double seven" → "9877") before
   the pattern check. In the extractor or in code?
6. **Read-back before filing is required on voice.** Speech errors plus an
   irreversible filing.
7. **Cancel or new topic mid-flow.** Drop the frame or keep it? One rule.
8. **Moderation per answer.** Cheap in parallel, but does a bare ID need it?

---

# Part 2: open asks across turns

Decided so far: keep each ask's state in Redis, as unfulfilled until the flow
is done. Each turn reads the unfulfilled asks and passes them to intent and
settlement. Settlement asks for what is missing. Once everything is in place,
the planner runs.

## How settlement works today

Files: `core/settlement/service.py`, `ask_slots.py`, `requirements.py`; wiring
in `orchestration/settlement.py`.

```mermaid
flowchart TD
  I[Intent → Ask: category, action, scheme, place] --> R[build_ask_requirements<br/>packs: needs place?<br/>form registry: schemes + actions with a form]
  R --> F[frame_for → Frame of slots in order:<br/>action → scheme → place]
  F --> S{settle}
  S -->|a slot ends the ask<br/>e.g. scheme has no form| CS[CannotServe]
  S -->|open slots: Missing / Ambiguous / Unresolved| NC[NeedsClarification → composer asks the FIRST open slot]
  S -->|all Resolved| ST[Settled → discovery → form offer or planner]
```

- A pure function. It reads no store and remembers nothing.
- It knows three slots per ask: action, scheme, place. Form fields (enrolment
  ID, phone, crop year) are not its job. Today they go out as one `FormBlock`
  after discovery.
- A form submission never goes through settlement. It goes to `FormPath`
  (chosen by input type), which checks values against `FieldRules`, then runs
  init → OTP → support.
- The next turn rebuilds the frame from the history the caller sends
  (`UserTurn.history`, ADR-0017). Intent reads the farmer's reply again.
- Redis today (`SessionState.forms`) holds only details forms waiting for an
  OTP (`FormAwaitingInit`) or done (`FormDone`), for 180 s.

The gap: settlement knows an ask's slots, not the form's fields. The plan needs
form fields to become slots too.

## Q1: what to store in Redis

**Ask state, not chat history.** The Experience API already sends history with
each turn. A second copy in Redis will drift (edits, another device, trimming).
Words stay in the caller's history. Redis holds facts history can't give back:
masked values, provider details, init state, the pending question.

**Only asks that stay open.** A weather ask answered in one turn never touches
Redis.

**How it is found.** The whole `SessionState` is saved under one Redis key,
`sender_id:session_id` (`session_key_for`, ADR-0022). Every turn carries both
ids (`context.session_id`, `context.sender_id`), so the turn builds the key and
reads the state. The open asks live inside that state, so they need no
session id of their own. The sender id is in the key so two calling apps that
reuse a session id stay apart.

Proposed `OpenAsk`, a new `asks` section of `SessionState`:

| Field | Why |
|---|---|
| `ask_id`, the `Ask` (category, scheme, action, resolved place) | Stable id. Intent and settlement start from it, not from zero. |
| `status`: `collecting` → `ready` → `in_flight` → `awaiting_init` → `done` / `failed` / `abandoned` | "Unfulfilled / fulfilled", split so a failed call isn't marked fulfilled. |
| `form_context` (scheme/category/action), the provider from discovery | No new discovery on every field turn. |
| `values`: field → raw value, and where it came from (typed, form, extracted) | The farmer's answers. Raw, because history holds masked tags only. |
| `pending`: the field(s) asked last turn | So "9876543210" is read as that field. Biggest accuracy win. |
| `attempts` per field | Stop after N bad answers. |
| `created_at`, `updated_at` | Time limit refreshed each turn, and a hard cap on the whole flow. |

**Never stored:** the OTP (ADR-0022), transcripts, composed answers, redaction
maps.

**When it is fulfilled:** after the provider call returns, not before `select`.
A failed call → `failed` (with a cause) or back to `ready` for a retry, never
`done`. `FormAwaitingInit` and `FormDone` become two of these states: one
model, not two.

## Q2: the farmer says something else mid-flow

Three kinds of interruption. When an ask is open, intent (or a fast-path
extractor) must tell them apart.

| Kind | Examples | Handling |
|---|---|---|
| Flow command on the open ask | resend OTP, cancel, change my phone, repeat, "where do I find my enrolment ID?" | A small closed set of commands, not a new ask. **Resend** runs `init` again from the stored details, with a rate limit and a fresh time limit. **Help** answers, then asks the pending field again. On a form client a resend button sends a structured item, no LLM. |
| An unrelated question | "will it rain tomorrow?" | Answer it, keep the frame, end with the pending question. |
| Another form | "also check my old complaint" | One flow at a time (ADR-0022). Ask "Drop the current complaint?" Today the code replaces it without asking. |

Intent's output then needs `answers: {ask_id, field → value}` and `command`
next to `asks`.

## Q3: a "supports forms" flag on `/v1/turns`

Yes, with two changes:

1. **Declare capabilities, not channels.** For example
   `client.capabilities: {forms: true}`. `channel` is already on the envelope,
   but a channel name does not say what a client can do (WhatsApp may or may
   not support forms). Absent → text, which always works.
2. **Don't split into a form path and a text path.** One engine: open ask →
   slots → all filled → confirm → submit. The flag changes only the output
   (whole form or one question) and the input (form submission or typed
   answers; accept typed answers on form clients too, "my id is PB123"). Two
   paths mean two sets of bugs and two OTP flows.

**Where the flag goes.** In the request, per turn, next to `channel`. The
request already has `message.attributes.response`, which says what the client
can show (`max_characters`). The flag belongs there:

```json
"attributes": {
  "channel": "voice",
  "response": { "max_characters": 300, "accepts": ["text"] }
}
```

- `accepts` lists the content items the client can show: `text`, `form`.
  Later `image`, `audio` fit without a new field.
- Per turn, not per sender: one farmer may use web today and voice tomorrow.
- **Absent means today's behavior (forms)** at first, so the current web
  client does not break. Once every caller sends it, the default flips to
  `text`.
- Needs a contract change (minor version) and a short ADR.

### How to get to one engine

A big change, so in small steps. Each step is its own PR, and form clients
see no change until step 5.

```mermaid
flowchart LR
  subgraph Today
    TP[Text path] --> ST1[settle action/scheme/place] --> FO[offer whole form]
    FP[Form path] --> VAL[check FieldRules] --> SUB1[init → OTP → support]
  end
  subgraph Target
    T2[Text turn] --> ENG
    F2[Form turn] --> ENG
    ENG[Open ask + settlement<br/>ask slots AND field slots] -->|missing| Q[ask: whole form or one question<br/>by accepts]
    ENG -->|all filled| C[confirm] --> SUB2[init → OTP → support]
  end
```

1. **Field slots in core.** Map `FieldRules` checks to slot states, as pure
   functions with tests. Nothing calls them yet.
2. **Form path uses them.** `FormPath` checks a submission with the field
   slots instead of its own check. Same answers as before; existing tests
   prove it.
3. **Take out the submit step.** Move init → OTP → support out of `FormPath`
   into one `submit_filled_ask` step. `FormPath` calls it. No change in
   behavior.
4. **Open asks in Redis + text filling.** When `accepts` has no `form`, a
   settled form ask becomes an `OpenAsk` and the first field is asked. Later
   turns fill fields; when all are filled, confirm, then `submit_filled_ask`.
   Only text clients take this route.
5. **Form clients join.** A form submission fills all slots of the open ask
   at once and goes through the same check and step. `FormPath` shrinks to
   "turn a submission into slot values". The two routes are now one.

Risky part: step 5, because it changes the live web flow. Steps 1–3 are
plain refactors and can start now.

## Q4: does settlement run on a submitted form?

Not today, and it should not decide action, scheme and place again. The
submission's `FormContext` carries them, already settled.

The refactor: **form fields become slots in the same `Frame`**, as spec #243
hints ("form fields are named by the pack, filled by the form step later
(voice)"). `FieldRules` checks map onto existing slot states: empty →
`Missing`, pattern failure → `Unresolved`, not an option → `Ambiguous`. Then
text and form run the same check. A submission is "all slots arrive in one
turn", a text answer is "one slot arrives". `FormErrors` and
`NeedsClarification` become one outcome, shown differently per client.

So settlement does run on a submission, but only as the field check that
`FormPath` does today, moved into one place.

## On the loop: full intent and settlement every turn

It works. It is option B from Part 1: 2–3 LLM calls per field. Two cheap
helps: pass `pending` to intent so it reads bare values right, and skip
discovery when the open ask already holds a provider. The shortcut (option C)
can come later without a contract change.

## Refactors

1. **One state model.** `FormAwaitingInit` and `FormDone` become `OpenAsk`
   states. `SessionState.forms` → `asks`.
2. **Form fields as settlement slots.** The `core/forms` checks move into slot
   states.
3. **Take "submit a filled frame" out of `FormPath`**, so an ask filled by text
   builds the `FormSubmission` itself and reuses init → OTP → support.
4. **Open asks into intent**, with ask ids that stay the same across turns
   (`Ask.id` already promises this).
5. **One way to remember a question.** ADR-0017 (place question through history)
   and Redis now overlap. Move the place question to Redis, or write down why
   both stay.

## Epic title

**Guided forms on every channel**
(alternative: "Finish an ask across turns, on any channel")

## Cards

| # | Card | Scope |
|---|---|---|
| 1 | ADR: open asks in session state | Amends ADR-0022: what is stored, the states, refreshed time limit and hard cap, PII (raw values, nothing on disk), Redis down |
| 2 | `OpenAsk` in `SessionState` | Model, states, fold in the form records, read what is stored today |
| 3 | Intent reads open asks | Open asks and `pending` in the prompt; `answers` and `command` in the output; stable ids |
| 4 | Form fields as settlement slots | Rules → slot states; one check for text and submission; `FormErrors` merged |
| 5 | Client capability flag on `/v1/turns` | Contract change and version, default text, ADR |
| 6 | Channel rule: fields per turn | Form → all; text → one (two if both short); field order |
| 7 | Text answers to form fields | Read and clean values (spoken digits, dates), check, ask again with the reason, attempt limit |
| 8 | Read back and confirm before filing | Text clients only; on a form the submit button is the confirm |
| 9 | Flow commands | Resend OTP (init again, rate limit), cancel, change a field, help on a field |
| 10 | Interruptions mid-flow | Answer, keep the frame, ask the pending field again; second form → confirm the switch |
| 11 | Mark asks done or failed after the provider call | State changes, retry rule, no duplicate filing |
| 12 | Secret fields on voice | Keypad hint, never read back, kept out of transcripts |
| 13 | Field labels in packs (later) | Not a blocker: the field name is enough for a farmer ("Enrolment ID"). A `title` from network-specs would read better later |
| 14 | Flow metrics | Turns per flow, where farmers give up (per field), resend rate |

## Risks

- **Two sources of truth.** If anyone later stores chat history in Redis as
  well as receiving it in the envelope, they will disagree. Decide now: the
  Experience API owns history.
- **Stale open asks.** A farmer goes off topic for 5 turns, and the old ask is
  fed to intent every time. An open ask is dropped when any of these is hit:
  - **Turns:** N turns in a row that don't touch it.
  - **Time:** no answer to it within the time limit.
  - **Tokens:** the open asks given to intent stay under a fixed token budget.
    Past it, the oldest ask is dropped first, so intent's prompt never grows
    without bound.
  A dropped ask is `abandoned`; the farmer is told once, then has to start
  again.
- **Redaction and field values.** Storing the values is fine: it is PII we
  may store, and the time limit removes it. The catch is what gets stored.
  Redaction swaps a value for a tag (`<PERSON_1>`) before intent sees it, so
  the code must save the real value behind the tag, not the tag. Otherwise
  the provider call gets the tag.
- **Redis time limit.** Today a session entry lives 180 s after its last save
  (ADR-0022, `_SESSION_TTL_SECONDS`). It was sized for one OTP wait. With
  questions asked one at a time, every gap between two farmer answers must
  fit in it. A farmer who takes more than 3 minutes to find their enrolment
  ID loses all answers so far. Fix: a longer limit, refreshed on each turn,
  plus a hard cap on the whole flow.
- **Duplicate filing.** "Yes" sent twice, or a retry after an unknown outcome.
  Keep the `FormDone` check and `outcome_unknown` in the new model.
- **More than one open ask.** Ask in order, but intent must still match an
  answer to the right ask.

## Open questions

1. "Store session history in Redis": does it replace the history the caller
   sends, or only ask state? Recommended: ask state only.
2. Should the place question (ADR-0017) also move to Redis, or stay
   stateless?

   Today, when a place is unclear ("Rampur", several match), the DSS asks
   "Which Rampur? 1. Rampur, Bareilly 2. Rampur, Shimla" and saves nothing.
   On the next turn the caller sends that question back in the history.
   Intent reads the question and the farmer's "2" together and resolves the
   place. That is ADR-0017.

   With open asks in Redis there would be two ways to remember a question:
   the place question through history, form fields through Redis.

   - **Keep ADR-0017:** works today, stores nothing. But two mechanisms,
     and intent must read a bare "2" from history alone.
   - **Move it to Redis:** one mechanism. The ask is open with
     `pending: place` and the choices saved. The LLM still reads the reply:
     the farmer may say "2", "two", "the second one", "Shimla wala". What
     changes is what the LLM is given: the saved list of choices, not a
     question it must find in the history. It picks one of them, and code
     only checks that the pick is on the list.

   Recommended: move it, after the form work. It is not urgent.
3. Resend OTP: the provider's limit is not known. Until it is, set our own,
   as a setting: at most 3 resends per flow, at least 30 s apart. Past that
   the farmer is told to start again later. Ask the PM-KISAN team for their
   real limits and OTP lifetime.

---

# Part 3: who asks, who reads the answer, who saves it

## Settlement is code

Settlement is plain code: no LLM call (`core/settlement/service.py`). Intent
(LLM) reads the farmer's words into an `Ask`. Settlement checks that ask
against the schema packs and the form registry, and says: settled, ask one
question, or can't serve. That stays.

Settlement must not word questions. Whether a field is filled and valid has
one right answer. In code it is fast, free and tested at tier 1. In an LLM it
is a guess, and that guess decides when we file.

## The turn, once a form ask is settled

```mermaid
sequenceDiagram
  actor F as Farmer
  participant I as Intent (LLM)
  participant S as Settlement (code)
  participant C as Composer (LLM)
  participant AR as Answer reader (LLM, new)
  participant R as Redis (orchestrator writes)
  F->>I: "my kisan money stopped, I want to complain"
  I->>S: Ask {Grievance, PMKISAN, support}
  S->>S: form fields from the pack: enrolmentId, category, description
  S->>R: OpenAsk {values: {}, pending: [enrolmentId]}
  S->>C: next field: enrolmentId (label, kind, rules)
  C-->>F: "What is your enrolment ID?" (in target_lang)
  F->>AR: "PB12345678"
  Note over AR: gets open ask, pending field, all open fields, the message
  AR->>S: {enrolmentId: "PB12345678"} or not-an-answer / command
  S->>S: check against FieldRules, pick next missing field
  S->>R: values.enrolmentId = "PB12345678", pending: [category]
  S->>C: next field: category (options)
  C-->>F: "What went wrong? Payment, Aadhaar, other"
```

## Who does what

| Job | Who | Why |
|---|---|---|
| Which fields are needed | Settlement (code), from the pack | Fixed by the pack. One right answer. |
| Word the question, in the farmer's language | Composer (LLM) | It already words settlement's questions (#243), in `target_lang` (ADR-0018). The field name is enough for a farmer; no extra labels needed. |
| Map the answer to a field | **Answer reader, a new small LLM step** | Free words ("my ID is PB123, money stopped in March") must become `{field: value}`. Intent is built to find asks and categories; loading field reading onto it makes its prompt and output bigger for every turn. |
| Check the value | Settlement (code), `FieldRules` | Pattern, length, options. Deterministic. |
| Save to Redis | Orchestrator (code), through `SessionStore` | **An LLM never writes to storage.** Only values that passed the check are saved. |
| Decide "inputs done" | Settlement (code), each turn | Computed from `values` against the required fields. |

### The answer reader

- Runs instead of intent when the session has an open ask with a pending
  field.
- Gets: the open ask, the pending field(s), every still-open field with its
  kind and options, and the farmer's message.
- Returns one of:
  - `values`: `{field: value}`, any number of fields, so one message can fill
    several
  - `command`: resend OTP, cancel, change a field, help
  - `not_an_answer`: an unrelated question → hand the turn to the full
    pipeline (intent), keep the open ask, ask the pending field again at the
    end
- Moderation runs beside it, as with intent.
- A small, focused prompt. Tested with cassettes (tier 4) and for output
  shape (tier 5).

Per field turn: answer reader + composer, two LLM calls. The full pipeline
would be intent + moderation + discovery + composer.

### Rejected: one LLM that both reads answers and words questions

A single "form agent" could read the answer and write the next question in
one go. Rejected for now:

- The next question depends on the check. If the ID fails the pattern, the
  question is "That ID doesn't look right, it has 11 characters", which the
  LLM can't know before code checks it. So either two calls anyway, or the
  LLM checks values itself, which we don't trust.
- Questions would come in two voices: the composer's for everything else, the
  form agent's for fields. Persona, language and tone would drift.

Worth trying later as a speed-up: a Pydantic AI agent with a `fill(field,
value)` tool that runs the code check and returns the next missing field.

## What Redis holds per open ask

Two statuses and a value map. "Inputs done" is computed, not stored.

```json
{
  "ask_id": "a1",
  "ask": { "category": "Grievance", "scheme": "PMKISAN", "action": "support" },
  "status": "open",
  "inputs": {
    "values":  { "enrolmentId": "PB12345678", "grievance.category.code": "PAYMENT" },
    "pending": ["grievance.description"],
    "attempts": { "enrolmentId": 1 }
  },
  "provider": { "id": "pmkisan-desk" },
  "updated_at": "2026-11-24T10:02:11Z"
}
```

- `status`: the ask, `open` → `awaiting_init` → `done` / `failed` /
  `abandoned`. Fulfilled = `done`.
- `inputs.values`: field → value. Real values, not redaction tags.
- `pending`: the field(s) asked last turn, so "PB12345678" is read as that
  field.
- A stored "inputs done" flag would drift when the pack changes or the farmer
  edits a value. If wanted for debugging, settlement may write it, but no code
  reads it.

## New card

| # | Card | Scope |
|---|---|---|
| 15 | Answer reader | New LLM step: open ask + pending field + message → `values` / `command` / `not_an_answer`. Its own prompt under `prompts/answer_reader/<lang>/`. Runs instead of intent when a field is pending. |
