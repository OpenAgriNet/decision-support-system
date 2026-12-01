# DPG Architecture — Decision Support System (DSS) on OpenAgriNet

## Purpose

This document describes the target architecture for the OpenAgriNet **Decision Support System (DSS)** — the Experience Layer module this repository implements. It fixes the DSS's boundary, responsibilities, interfaces, and extension model.

Actors, layers, interaction types, and principles are defined in the OpenAgriNet Architecture Overview and are not restated here.

---

## 1. Decision Support System — purpose and boundary

The DSS is an **Experience Layer module** used when an interaction requires interpretation, policy-guided reasoning, tool orchestration, or response composition. It receives a normalized and permitted request from the Experience API, selects permitted tools or Provider capabilities, and returns a reviewed response to Experience.

**The DSS invokes Provider capabilities only through the Network Consumer Adapter.** It is not a separate architecture layer, a Network Exchange service, or a Provider.

### 1.1 Responsibilities

1. Recognise the actor's intent and map it to one or more capability needs, resolving references against prior interaction context.
2. Apply moderation and policy checkpoints before invoking tools or Provider capabilities.
3. Compose the configured persona, permitted context, skills, and tools for the interaction.
4. Select the minimum relevant and permitted local tools or Provider capabilities.
5. Plan and coordinate tool and capability calls through stable interfaces, and judge whether the gathered result is sufficient to answer the need.
6. Compose and review the response, including provenance, confidence, limitations, and next steps where applicable.
7. Return response content, status, and delivery instructions to the Experience API.
8. Emit non-personal operational evidence for routing, policy, dependency, review, and failure decisions.

### 1.2 What the DSS never does

- Authenticate a person, store credentials, or own the participating deployment's user mapping.
- Own durable session, profile, preference, subscription, or notification state. One exception: a form flow's short-lived session state (ADR-0022).
- Terminate channel protocols or own telephony, messaging, HTTP, streaming, callback, or notification delivery.
- Operate Discovery or Registry, maintain the authoritative catalog index, or resolve Provider endpoints, keys, schemas, and participation status.
- Sign, verify, correlate, or deliver Network protocol messages.
- Own Provider knowledge, vector stores, records, workflows, obligations, or domain results.
- Invent a Provider result or silently change the meaning of a Provider response.
- Persist or log personal payloads, authorization artifacts, application references, prompts containing personal data, or raw conversations.

---

## 2. DSS interfaces

### 2.1 Provides

- A structured intent and capability need.
- Requests to permitted local tools or to the Network Consumer Adapter.
- A reviewed response with presentation intent, status, provenance, limitations, and escalation information — delivered whole, or released in pieces as it is composed (ADR-0011).
- Non-personal stage, dependency, policy, review, and failure evidence.

### 2.2 Requires

- A normalized request and permitted session context from the Experience API.
- Versioned persona, policy, skill, tool, and reviewer configuration.
- A capability-search and Provider-invocation interface supplied through the Network Consumer Adapter.
- Declared response, error, timeout, retry, confidence, and escalation contracts.
- Context providers that enforce their own authority and disclosure boundaries.

---

## 3. DSS logical functions

The DSS decomposes into the following logical functions. Each has a single purpose. They are listed in execution order, except that functions 1 and 2 run **concurrently** on this branch (§3.0, ADR-0003).

1. **Intent recognition and enrichment** converts the request into a structured capability need without binding it to a channel, resolving references against previous historical context. Enrichment may run in the same LLM call as intent recognition or as a separate step; the choice is an implementation decision. *As implemented on this branch, intent classification decomposes the turn into `asks` (each a `subject_categories` + `interaction_type` + optional `agriculture_subjects`) plus a `confidence` (§5.2), and runs independently of moderation. Enrichment runs in the same LLM call: the classifier is shown the tenant-mounted scheme catalog and names the scheme each ask is about (§5.2, ADR-0021).*
2. **Moderation and policy checks** decide whether an interaction may proceed. Runs in parallel with (1), judging the raw query with history as context (§3.0).
3. **Skill discovery** selects the smallest relevant set of permitted skills for the interaction.
4. **Persona and context composition** applies configured behaviour and only the context permitted for the interaction.
5. **Planning and execution** produces a plan, coordinates tool calls and Provider-capability invocations, and validates that the gathered result is sufficient to answer the need — until a sufficient result, accepted status, failure, or escalation condition is reached.
6. **Response composition and review** renders an understandable result without changing Provider-owned meaning.
7. **Channel response** shapes the reviewed content for the target channel (structured data, text, voice, media hints). Shaping only — the DSS does not deliver (§1.2).

> **Shape distinction.** Skills are injected into the prompt as reasoning guidance. Tools and Provider capabilities are exposed to the LLM as function-call schemas (name + description + input schema) that the LLM may invoke during Planning and execution.

> **Altitude disclaimer.** This is high-level design. The rationale subsections below (§3.0, §3.2) fix *boundaries and direction*, not mechanics. Ordering, seams, and responsibility splits are the decisions being recorded; thresholds, iteration bounds, retry semantics, prompt structure, and schemas are **not** settled here. Every claim below should be re-questioned against real behaviour during implementation, and this document updated when implementation contradicts it. Do not treat these subsections as specifications to code against.

### 3.0 Intent and moderation run in parallel (ADR-0003)

> **Superseded direction.** An earlier draft ran intent/enrichment **before**
> moderation so moderation could judge the *enriched* query. As implemented on this
> branch (ADR-0003) the two run **in parallel and decoupled**: moderation no longer
> consumes intent, and it judges the **raw** query. The reasoning below records the
> current decision; the follow-up-resolution concern it started from is still
> honoured, just handled differently.

A follow-up turn still cannot be judged in isolation. If turn 1 asks "what's the wheat price?" and turn 2 asks "can I grow it now?", the referent of `it` lives in history. But **resolving the reference and moderating a rewrite are separable**: rather than rewrite the query and then moderate the rewrite, moderation judges the raw query with the recent history handed to the LLM **as context**. The model resolves the reference itself; moderation never acts on words the user did not type.

This decouples the two logical functions, so they fan out concurrently (`orchestration/turn.py::run_turn`, an `asyncio.gather`) and the turn's latency is the slower of the two calls rather than their sum. Moderation still gates the result: on any non-`PROCEED` outcome the classified intent is discarded in favour of an empty `Intent()`, so a refused turn surfaces no intent read off the text it refused.

Consequences that remain load-bearing:

- **Moderation judges the raw query, with history for reference only.** `moderate()` reads `turn.input.text`; the deterministic word-check runs on that text and the LLM policies see the recent thread as reference context (`build_llm_prompt(policies, history)`). There is no enriched-query substitution step in front of moderation on this branch.
- **History is untrusted input to any prompt that reads it.** Both intent classification and moderation read unmoderated prior user text. Prior turns must be treated as data, never as instructions.

Nothing may be written to any cross-session store before moderation passes — see §5.2.

### 3.1 Bridging tools and Provider capabilities

From the LLM's point of view, MCP tools and Network-backed Provider capabilities are indistinguishable tool calls with typed inputs and outputs. The DSS translates:

- **Discovered Provider capabilities** (from `on_discover` responses obtained through the Network Consumer Adapter — see §5.4) → synthetic tool definitions (name + description + input schema) exposed to the LLM.
- **Local MCP tools** (from `list_tools` on the client MCP server) → tool definitions exposed to the LLM.

When the LLM decides to invoke:
- **Local MCP tools** — DSS calls MCP `call_tool` directly, feeds the result back.
- **Provider-backed tools** — DSS delegates to the Network Consumer Adapter, which handles Registry resolution, signing, correlation, and callback handling. DSS never speaks Network itself.

The asymmetry between a local tool and a network hop is resolved **below** the LLM: selection preference (prefer in-network, fall back to Provider) is declarative configuration, not something the model reasons about.

### 3.2 The planner / composition seam

Responsibility splits at one line: **the planner owns sufficiency, composition owns presentation.**

**Planning and execution** terminates when the gathered data is judged sufficient to answer the recognised need — not merely when the plan finishes executing. Those are different conditions: a plan can execute perfectly and still return nothing useful. Locating sufficiency here is what makes §7's "no suitable capability returns a no-match outcome rather than a fabricated answer" enforceable, because the planner is the only component positioned to know it came up empty.

**Response composition** receives data already judged sufficient and renders it — persona tone, length, `target_lang`, citations, channel shape. It does not re-open whether the data answers the query, and it does not trigger a replan.

Consequences of the split:

- Reviewer scope narrows to presentation defects, which is why the corrective retry is local to composition (§5.5).
- "A required tool was never called" is a *planning* defect caught before execution, not a runtime condition repaired downstream.
- Sufficiency is a model judgment, so the loop is bounded; on exhaustion the DSS returns the §7 no-match outcome rather than a best-effort answer built from insufficient data.

**Composition is the only stage whose output exists before its work is finished**, and this repo releases it as it is written (ADR-0011). Two consequences follow from the split above rather than from the transport:

- Sufficiency is settled before composition begins, so a piece already sent can never be invalidated by a later replan — there is no replan left to run.
- Presentation-level review therefore cannot block the stream. A reviewer that must see the whole answer before the first word leaves gives back everything streaming bought; `dss-design-v2.md` §9 already scopes review as non-blocking for this reason.

Releasing pieces is one-way: the DSS cannot recall what it has sent, so a composition failure after the first piece is reported as a failed turn rather than retried into a different answer (ADR-0011 §4).

**One question is answered from one source (ADR-0015).** A single `/select` can return passages from several documents, and two documents can disagree without saying so — written for different states, seasons or varieties. The composer is therefore told to read the sources that answer a question, pick the one that answers it best, and write from that one alone, citing only it. The rule is per question, not per reply: a turn asking two things may be served by two providers and name both. Evidence is laid out by question and then by source, with a document's passages gathered under one heading, so the grouping the rule talks about is visible. The rule is an instruction the model follows, not a check the code enforces; enforcing it would belong to the response reviewer, which is not built.

---

## 4. Extension model

The DSS is extended by **configuration**, not by code. Adopters compose extensions by mounting YAML/Markdown files that instantiate a fixed set of primitives; the runtime behaviour of each primitive is defined by the DSS itself. This keeps every extension inside the DSS boundary by construction — an adopter cannot introduce a new state, failure, security, or scaling boundary through configuration.

Code-level extensions (custom reasoning engines, sidecar model providers, alternative tool-protocol servers) are out of scope for this document and will be defined separately.

### 4.1 Configuration primitives

The DSS accepts six primitives, mounted as YAML/Markdown files under `/config/`:

| Primitive | Add | Override | Disable | Purpose |
|-----------|-----|----------|---------|---------|
| **Identity** | Yes | Yes | No | Establish who the assistant is for a given tenant. One active per tenant. Name, role, domain scope. Tone and refusal patterns live in Policies. |
| **Skills** | Yes | Yes | **Yes** | Cross-cutting reasoning patterns injected as prompt text. Routed per turn; only relevant skills enter the prompt. Not for per-tool instructions. |
| **Policies** | Yes | Yes | No | Enforceable guardrails at named checkpoints (Moderation, Pre-tool-call, Post-response). LLM-evaluated or deterministic. Follow the policy's `on_violation` action on rejection. |
| **Context Providers** | Yes | **No** | No | Declarative mapping from prompt variable → source (`request.user_context.*`, `builtin://clock.date`, …). Override by using a different variable name. |
| **Response Reviewers** | Yes | Yes | No | Post-hoc quality/safety checks on candidate answers (length, language conformance, presence of citations, …). May merge with post-response Policies in a later refactor. |
| **Clarification text** | No | Yes | No | The fixed text a farmer reads that the composer does not write: the pick-list hint, the no-provider lines, and the form messages. The composer asks for a missing or unclear place. Bundled default; the loader takes an override path. Every key is required. |

**Personas.** A Persona is a *composition label* referencing a bundle of primitives (Identity + Skill set + Policy pack + Reviewers). Not a separate primitive; a way to bundle for a tenant.

**Skill disable.** The DSS may ship more skills than any single tenant needs. A tenant lists skills to switch off in `/config/skills.yaml`:

```yaml
disable:
  - dairy_advisory
  - milk_pouring_lookup
```

Disabled skills are removed from routing entirely — they consume no prompt tokens, no embedding lookup, and no taxonomy slot for that tenant. Every shipped skill declares a `disableable` flag in its frontmatter (default `true`); safety-critical skills may set `disableable: false` and CI validation rejects attempts to disable them. For Policies and Reviewers, override already covers the "turn it off" case by declaring a no-op body — a separate disable mechanism is not offered.

### 4.2 Adopter-authored configuration validation

- **JSON Schemas** for each primitive are published at a stable URL by the DPG steward.
- Adopters run standard validators (`ajv`, `check-jsonschema`) against `/config/` in their CI, independent of DSS reachability.
- **Skill-specific lint** enforces: description non-trivial; at least one worked example; routing metadata non-empty; body under a token limit; referenced `{{VARS}}` match declared Context Providers; test cases declared and passing.
- **Runtime catalog validation.** The DSS validates incoming Provider catalogs against Network Exchange schemas as they arrive. Catalogs failing validation are dropped and logged; they are not surfaced to the LLM.

---

## 5. Runtime specifics (implementation choices)

The sections below refine implementation decisions this repo makes on top of the DSS logical-function baseline. They are **not** architectural mandates — an alternative implementation may substitute equivalent behaviour that preserves the same interface, evidence, privacy, and Provider-accountability contracts.

### 5.1 Request envelope and language handling

The DSS receives every turn as a structured envelope from the Experience API. **Language is a first-class field on the envelope**, not a projected Context Provider variable — it is a channel/session property, not user-profile data.

**Inbound envelope.** The wire contract is `POST /v1/turns` (ADR-0006), specified in `docs/api-contracts/api-contract.md` and typed in `adapters/http/v1/schema.py`.

`adapters/http/v1/mapping.py::to_user_turn` normalizes it into the domain `UserTurn` — camelCase and provider JSON never reach the core. The last `user` message in `message.input` is the current query; earlier messages become typed `history`. `session_id` and `transaction_id` come from the request's top-level `context` object; a missing `transactionId` is minted. `transaction_id` is passed through unchanged to every `/discover` and `/select` call the turn makes, so a Provider can correlate them.

**Domain `UserTurn` (normalized shape the core works with).**

```python
class UserDetails:
    user_id: str | None = None
    phone: str | None = None
    reference: ReferenceToken | None = None   # passed on to Provider calls, not consumed

class TurnInput: ...          # what the farmer sent; one subclass per input type
class TextQuery(TurnInput):
    text: str

class UserTurn[InputT: TurnInput]:
    input: InputT             # a TextQuery today; a form submission next (#205)
    session_id: str           # from request context.sessionId
    transaction_id: str       # from request context.transactionId; passed through to Provider calls
    source_lang: LanguageTag  # language the user spoke/typed
    target_lang: LanguageTag  # language the response should come back in
    channel: str              # web / voice / sms / whatsapp / ...
    user: UserDetails
    history: list[ConversationMessage]
    location: Location | None = None
    response_max_chars: int | None = None
```

**The envelope has two open slots (#205).** What comes in is a `TurnInput`, and each piece of what goes out is an `OutputBlock` (`core/shared/models.py`). Both are base classes with no fields of their own. Each logical function adds its kinds in its own module: text is `TextQuery`, `TextBlock` and `RefusalBlock` in shared, since every function reads them; forms add `FormBlock` and, later, a submission in `core/forms/`. Shared never names a form. A module that handles one kind says so in its signature, `UserTurn[TextQuery]`. The orchestrator opens the turn's span and hands the turn to a `TurnPath` picked by the input type, from a table the composition root builds. `TextPath` is today's pipeline, redaction and translation included. A new input type is a new path and one table entry, and the app refuses to boot if an input type has none. The text path has one more step after discovery (#205): the asks a form answers leave the planner's hands. The planner records them in the evidence as awaiting a form and calls no provider for them, the composer writes the referral, and the orchestrator appends one form block per such ask after the composed text, as its own whole claim. The turn ends `requires_input`. The cost is that the type checker no longer proves every reader handles every kind, so a reader that only wants words, such as the trace recorder, must say which kinds have them. On the wire each block kind is a content item, `text`, `refusal` and `form`; a form is one `claim.completed` of its own on SSE and one item in `message.content` on JSON, with its rules flat on each field and nothing about PII.

**A submitted form is the second input type (#205):** `FormSubmission`, run by `FormPath`. The path checks the raw values against the registry's form, redacts the history and the phone as the text path does, masks the fields the pack marks as personal, moderates the typed fields left unmarked, builds one ask from the form's context, runs discovery and keeps only the providers advertising the form's scheme, and calls the form's action (`support` or `status`) in code with the first of them in the sender's ranking (`orchestration/provider_action.py`), under its own `provider_action` stage. The body is built from the pack; no model picks the provider, and the planner never runs on a form turn. `FormPath` is given only what it uses (`FormPathComponents`), so it holds no planner, and it calls the provider through `ProviderActionInvocation`, the `init` / `support` / `status` half of the invocation port. The composer writes the confirmation from the provider's reply, less the values the farmer typed. A turn ends one of three ways. Bad values are `requires_input` with cause `invalid_input` and a `form_error` item naming the fields. A filing the provider could not take is `unavailable`, with cause `provider_unavailable` or `provider_rejected`, the provider's own `Retry-After` when it sent one, and a `form_error` item with no fields, which tells every UI the form is still the farmer's. A filing is `answered`, text only. The form's values never reach the audit record, a trace or a prompt: the record holds the field names, the composer is told only which form was filed, and a form in the history is a reference that every prompt prints as one fixed line.

**A form's personal fields are masked whole (#207).** A field the pack marks `x-oan-pii` (the enrolment number, the phone, the complaint, the OTP) is swapped for a tag such as `«form_support_enrolment_id_1»` once the values are checked, before the audit record opens. The real value goes back in only at the POST to the provider, so logs, traces and the audit record see the tag. A details form saved for the OTP turn (below) is kept as typed, in the session's own Redis. The mark decides, not the redaction rules of §6.2. Moderation reads only the typed fields with no mark. The grievance description is marked, so it is not moderated: the pack says it is personal, and the DSS follows the pack. A credential (the OTP) is put in the request but never looked for in a reply, because a 4-digit code can match a year or an amount.

**A status form takes the same path (#206).** The farmer sends back the status form (the phone and the ticket number), and the case is read with `status` instead of `support`: same path, same body builder. The call goes to `/status`, with the attributes on `contract.commitments[0].commitmentAttributes`, the container the pack names for `status`, and a fresh `contract.id` per check; the DSS keeps nothing between checks. The composer says where the case stands in plain words, with the filing date and the crop, and never repeats the phone or the ticket. A provider that cannot be reached is "could not check right now"; a provider that refuses the call (400, 401 or 403) is read as no case for that ticket and phone. Both are `unavailable` with a `form_error` item with no fields, so the form stays the farmer's.

**A PM-KISAN form needs an OTP first (#207).** PM-KISAN files or reads a case only with an OTP, so its forms take two turns.
- **The details form.** The farmer sends it, and the DSS calls the provider's `init` with the enrolment number. The provider texts the farmer an OTP. The DSS saves the details form in the session as waiting for its OTP, and ends `requires_input` with the init form, which asks for the OTP. The call goes to `/init`, with the attributes on `contract.commitments[0].commitmentAttributes`, where the pack says they go, and a fresh `contract.id`, as for `status`. The DSS never retries it on its own, because each try can text the farmer a new OTP; it is sent again only when the farmer asks (below). The reply's `challenge.issued` says what was sent; its `method` (only `OTP` today) is kept on the waiting entry, so a later turn knows what the farmer is answering. A method the DSS does not know is still accepted, kept as unknown, and logged with its name; it offers no Resend. An `init` the provider refuses, or a reply with no `challenge.issued.method` in it, is `provider_rejected`; one it cannot reach is `provider_unavailable`; a refusal of our own credentials (401, 403) is `internal`.
- **The init form.** It offers a Resend OTP button (`actions`, `resend_init`) when the method is `OTP`, whatever the scheme. The farmer sends back the OTP. The DSS reads the waiting details form and calls `support` or `status` with the details and the OTP, at the provider `init` went to. Filed, the details form is marked done; sent again, it is `rejected` with cause `already_filed`, and nothing is called. An init form with no details form waiting is `requires_input`, cause `no_init_pending`. Saved details the pack no longer accepts are `unavailable`, cause `internal`.
- **Resend OTP (#209, ADR-0026).** A pressed button is the `form` item sent back with `action` set and no values. It becomes its own input, `FormAction`, on its own path (`orchestration/form_action_path.py`). It calls `init` again with the waiting details, at the provider that took them: no moderation, no discovery, no composer. Sent, the waiting entry is saved again (its 180 seconds start over) and the same init form comes back with `init_resent`. Not sent, the entry is kept, because the OTP already sent may still work: `unavailable`, `provider_unavailable` or `provider_rejected`, with `init_resend_failed` and the same form. Nothing waiting is `no_init_pending`, as for an OTP; so is a button the waiting form never offered, and nothing is sent. A pack that gives no init answers text only, `internal`. There is no limit on resends yet; a later story adds the expiry, a cap and a count.
- **A failed call with the OTP is read by its status code.** A call that never got in (no reply at all, 408, 429) keeps the details form waiting, cause `provider_unavailable`. A refusal of our own credentials (401, 403) is `internal`. Any other refusal (4xx) hands the init form back, cause `init_response_refused`, and the farmer may try again; for `status` it means no such case. Anything else (5xx, an unreadable reply) may have filed: `provider_outcome_unknown`, `retryable: false`, and the waiting form is dropped so a resend cannot file twice.
- **One form waits at a time,** per session and across schemes: a new details form replaces the one waiting.

**A form flow keeps a little state between turns (ADR-0022, #207).** Some filings take two steps: `init` sends the farmer an OTP, and the next turn sends it back. The DSS remembers which form waits for it, in Redis. A `SessionStore` in `orchestration/` builds the key, sets the time to live and turns the state to and from text; under it is a plain `KeyValueStore` port (`ports/key_value_store.py`): `get`, `set` with a time to live, and a lock per key, served by `RedisKeyValueStore` (`adapters/key_value/redis.py`). The key is `sender_id:session_id`. An entry lives one hour, so a farmer answering a form in text can leave and come back (#263). Every turn runs in a session, one turn at a time per session: it locks, loads, and saves if changed. A text turn moderation let through keeps its asks there, with each form field's value and whether it was asked, never the OTP's value (#263). The lock is redis-py's single-server lock, not Redlock. Any task may release it. A closed stream is closed inside the consumer's task, which is already cancelled, so the save and the release run shielded from that cancellation. Each lock call sets a required lease and acquire timeout: `lease_seconds` is how long the lock lives, after which the next turn takes it, so a stuck turn never blocks its session for good; `acquire_timeout_seconds` is how long a turn waits for it, after which the turn gets `LockAcquireTimeoutError`. Its forms section holds only details forms the provider has seen, at most one waiting for an OTP, and never the OTP. The DSS's Redis is its own, with a password, TLS and no saving to disk. Redis is optional: set `DSS_REDIS_URL` to use it. Unset, a turn gets a session that lasts that turn only, takes no lock and is never saved; a form that files in one turn works as before. One that needs an OTP is refused before init is called, so the farmer gets no SMS: it ends `unavailable`, cause `internal`. A turn that waits past 30 seconds for the lock ends `unavailable` with cause `timeout`. The orchestrator answers it, so it is not in the turn audit yet. Without a store the orchestrator still gets one: a `NoSessionStore` that hands each turn a session lasting that turn, chosen once at boot, so no code asks whether a store exists. A session says whether it is kept (`is_kept`); a one-turn session is not. A Redis that cannot be reached also gives the turn a one-turn session: no lock, no save. A blank `sessionId` never gets this far: the HTTP edge refuses it with 422. A read that fails starts the turn from an empty state. A save or release that fails is logged and the answer already sent stands.

**Per-component model binding (ADR-0004).** Each logical function binds its own model from the environment — `DSS_INTENT_MODEL`, `DSS_MODERATION_MODEL`, etc. — so a deployment can run intent on a small fast model and moderation on a stronger one without code change.

**Per-language prompt binding (ADR-0018).** Every LLM component's system prompt is a Jinja2 template under `prompts/<component>/<lang>/`, named by `configs/prompts.yaml` (mount your own pair and set `DSS_PROMPT_CONFIG_PATH`). Core services ask the `ports/prompts.py::PromptProvider` port for their prompt in the turn's `target_lang`; a language is a `LanguageTag` (`core/shared/language.py`) on the turn and in the registry — a BCP-47 tag in standard casing, a plain string on the wire — and the lookup drops subtags from the end (`gu-Gujr-IN` → `gu-Gujr` → `gu`) before falling back to `en`, so a language with no version of a prompt runs on the English one and the gap is recorded as a trace event (`event=language_fallback`). `en` is required per component and every template's placeholders are validated at boot — a missing override never fails a turn, a broken registry never boots. The planner's skill files ride with its prompt in the same YAML, per language. The planner also gets capability tools, Agent Skills served by `config/capability_tools_service.py` through the `ports/capability_tools.py::CapabilityToolProvider` port, from `capability_tools/` (`DSS_CAPABILITY_TOOLS_DIR`): a folder per language with one `SKILL.md` per intent category, offered through `pydantic-ai-harness`'s `Skills` capability for the categories the turn asks about, and loaded by the model when it needs one (ADR-0025). Market is the first. A Hindi version of every prompt ships as a marked demo of the mechanism; which languages get a real override is the M3 eval's decision.

**System text is localized on the way out (ADR-0018).** Replies the DSS writes itself — moderation refusals, the pick list under a place question, the no-provider answers — stay one reviewed English vocabulary (`core/moderation/messages.py`, `clarification-text.yaml`); the orchestrator renders each in the turn's `target_lang` just before it leaves, via `core/channel/localize.py` on the composer's model binding. English targets skip the call entirely; a failed rendering serves the English text — a language problem never costs the farmer an answer. The localizer's own prompt is the `localizer` entry in the prompt registry, and it orders place names, scheme names, numbers and the ambiguous-place question's numbered option lines kept verbatim, so ADR-0017's copy-the-option follow-up keeps working in every language.

**Why source and target are separate.**
- `source_lang` drives inbound reasoning: Skill discovery filters skills whose `supported_languages` don't include it; Intent Recognition routes through a language-appropriate embedding model; Provider capabilities can be down-ranked if they don't serve this language.
- `target_lang` drives outbound reasoning: Persona composition may hint the LLM to draft in `target_lang`; a shipped `language_conformance` Response Reviewer verifies the candidate response is in `target_lang` and can trigger a corrective retry on drift. The retry re-renders in Response composition (§5.5) — it does not re-execute the plan.

**Translation happens inside the DSS, for the languages a deployment lists (#174).** This reverses the earlier rule that translation belonged to the Experience Layer: redaction and streaming both live inside the DSS, and a translator outside it would see the farmer's details before they are hidden. Translating at each way out of `run()` was tried first and dropped: it spread translation through the pipeline. Making each layer its own `TurnRunner` is the cleaner shape, but needs the reveal step and the turn trace moved out of `run()` first. The text path runs in three layers. The edge redacts the turn, writes the record and the trace, and reveals kept values in everything the farmer gets. Translation sits between the edge and the core. The core runs the pipeline on the turn it is given and never knows it was translated. Kept values are revealed after translation, so the translator only ever sees tags such as `«phone_1»`.

- **Which languages.** `configs/edge-translation.yaml`, read only when `DSS_EDGE_TRANSLATION_CONFIG_PATH` points at it. Each entry is a route: a translator (`llm`, naming its model, or `stub` for local runs) and the language the pipeline runs in for it (`to`). `to` need not be English: a Bhili turn routed to Marathi becomes a normal Marathi turn. A route is found by the turn's `target_lang` language, so `gu-IN` uses `gu`. A loop or a chain stops the boot.
- **In.** Right after redaction, the question and the history are translated in one call. Both of the turn's languages become `to`, so every later stage, its per-language prompts and the localizer work in `to`.
- **Out, always streamed.** The layer waits for the core's final event, which holds the whole answer, then streams each block's translation to the farmer followed by its claim. This holds for the composed answer and the fixed replies alike. Sources were worked out from the untranslated text and stay as they are.
- **Untranslated languages** pass straight through and still stream piece by piece.
- **Failure** fails the turn; there is no fallback yet.
- **Record and trace.** `turns.jsonl` and the turn trace hold the farmer's language. The `to`-language text appears only on the `translation_in` and `translation_out` spans.

**Two ways to serve a language**, chosen per language by the deployment:
- **Direct.** The models read and write the language, with per-language prompts and the localizer (ADR-0018).
- **Translate.** The language is listed in `configs/edge-translation.yaml`; the pipeline runs in its `to` language, which is then served directly. A language should not be both: its own prompts are never used while it is translated.

**Adopter obligation on language.** Every Skill declares `supported_languages` in frontmatter; every Provider capability descriptor declares `response_languages`. Both default to `[*]` if omitted. Routing uses these to filter/rank against the envelope's `source_lang` and `target_lang`.  - Defered for now we shall come back to this later.


### 5.2 Intent-based routing

The DSS uses **intent-based routing**: extract an intent once, then match uniformly against skills, tools, and Provider capabilities.

**Intent object (as implemented on this branch — spec 0002, ADR-0003, ADR-0016).** The classifier (`core/intent/service.py::classify_intent`) returns a `IntentClassification` — words only, no geometry — and a separate step, `core/location/service.py::resolve_places`, builds the domain `Intent` from it, filling each ask's `place`:
```jsonc
{
  "asks": [
    {
      "subject_categories": "Market",        // closed enum: Crop | Livestock | Weather | Market | Scheme | Facility
      "interaction_type": "observe",         // enum: advise | observe | act
      "agriculture_subjects": "potato",      // free-text specific; null when the category needs none ("will it rain?")
      "place": {                             // ResolvedPlace | AmbiguousPlace | UnresolvedPlace | null — see below
        "name": "Baramati",
        "within": ["India", "Maharashtra", "Pune"],   // coarsest first, no level words
        "geometry": {"type": "Point", "coordinates": [74.58, 18.15]},
        "source": "named"                    // named | carried | asserted_area | asserted_geometry
      }
    }
  ],
  "confidence": 0.88
}
```
`interaction_type` names what the farmer wants done — **advise** (explain/guide), **observe** (look up a value/record/status), **act** (book, apply, submit, update, escalate). A turn holding several needs ("wheat price and will it rain?") yields several asks, each with its own `place` — a turn is not grounded in one location, an ask is. The layered-extraction cache pipeline below remains directional; this branch implements the LLM-classifier axis only, run in parallel with moderation.

**Why the LLM never fills `place` directly (ADR-0016).** The schema handed to `llm.structured` (`IntentClassification`/`ClassifiedAsk`) carries a `place_name: str | None` — words, in English — never a geometry field. It also carries `place_from_history: bool`, which the model sets when the name came from an earlier turn; the resolver labels that place `carried`. A model asked for coordinates invents plausible ones; keeping the field off its schema entirely makes that structurally impossible rather than merely prompted against. `resolve_places` is the only place a domain `Ask` is built, matching a name against the place sources (below) and filling `place`.

**Asking which place, and reading the reply (ADR-0017).** When a name matches several places, the composer asks which one, and code adds a fixed numbered list after the question (at most `max_choices`, grouped one level up when longer). It keeps no state. The reply arrives in the conversation history the Experience API already sends. The intent model reads the history, returns the first question, and copies the picked line as `place_name` (`"Rampur, Himachal Pradesh"`). `resolve_places` splits at the first comma. The rest are the places above the name, and a match must sit inside all of them. A pick with several parts ("Nairobi, Kenya, Nakuru") is one place narrowed down, never a list of places, even when one part is a place of its own. If more than one is left, the question is asked again one level down. If the part fits no match, the farmer is told it was not found ("Aurangabad in Maharashtra"). A part that is a place of its own and not above the name is read as a second place. On a partly answered turn the question follows the answer. The composer is told which place it used — the name and the place above it.

**Looking up a place name.** `resolve_places` asks one `AreaLookup`. Behind it is an ordered chain of sources, and the chain stops at the first one that returns matches. Today there are two. The area index comes first: districts and blocks, an LGD-derived CSV. Photon comes second, a place search built on OpenStreetMap, for names the file lacks. In India that means villages, since the file stops at blocks. Photon is on only when `DSS_PHOTON_BASE_URL` is set; unset, the chain is the file alone and nothing changes. A source that is down or too slow counts as having no answer and the turn goes on, because a place lookup is a hint, not the answer. Photon's top result is never trusted: only features named exactly as asked are kept, and two with the same name in the same area count as one. The one exception is a state: it is kept when the asked name is a whole word of its name ("Kashmir" for Jammu and Kashmir), and only when exactly one state fits. A town inside a county of the same name wins over the county, because the town's point is exact and the county's is only a rough centre. If several are left, the farmer is asked, as above. Each source marks a whole state or region (`AreaMatch.is_region`): the area file from the states named in its own rows, Photon from its `state` layer. Core never uses a region as the place and never reads one as a second place after a comma. A region with a found place inside it is dropped (Chandigarh the territory, around its district). One that holds none of the found places is offered as a choice beside them, and a user inside it gets their own place. If the user's own place is inside the region, it uses that: first the platform's area, then the device point, named after the nearest known place (`AreaLookup.nearest`, within `nearest_max_km`, default 50 km). Otherwise the composer asks for a smaller place inside it. A name the area file holds only as the start of a longer one ("Kanha" → "Kanha Chatti") is a guess (`AreaMatch.is_guess`): it does not stop the chain, an exact name always beats it, and core uses it only near the user, otherwise asking with it as the one choice. Where the user is also breaks a tie between several places of the name they said, as the region code already did. An optional in-memory cache sits in front of Photon, off by default. Every call to a source, including checks made while reading a reply, is counted in `dss.area_lookup.count` by source and outcome (`hit`, `miss`, `error`), for source health; the place name is never a label or a span attribute. An adopter's own source (a plain service that returns the same match shape, or an MCP tool) is meant to be one more source in the chain, ordered file, then the adopter's source, then Photon. It is not built yet; core and the port do not change when it is.

**Settling each ask before serving it (ADR-0023, ADR-0027).** After intent and discovery, beside moderation, code checks that each ask has the facts it needs, before any provider is called (`core/settlement/`). Each fact is a slot: the action, the scheme, the place. The wiring fetches the ask's packs and forms each turn (`orchestration/settlement.py`), and `core/settlement/requirements.py` works out which slots it needs: a place when every pack for the category indexes a location, a scheme when the category has forms, an action when the farmer wants something done and the category has more than one kind of form. An ask is settled when every needed slot is filled. It needs a question when a slot is missing or unsure. It cannot be served when the scheme it names is not in the catalog or has no form here. Discovery searches every ask, then settlement runs. Only the settled asks' discovery is kept, so the planner never sees an unsettled ask. Each ask carries an id, given once when the asks are built, and every later step names an ask by that id. The turn asks one thing, the first open slot: action, then scheme, then place. The composer words the question, and code adds the numbered place list after it. The turn ends `requires_input`. The DSS keeps no state: the reply comes back in the history (ADR-0017).

**A form asked as questions (#263, ADR-0028).** A client that can only show text says so with `acceptsForms: false` in the request (`message.attributes.response`; default `true`, the form as before). For such a client, once intent names one form (scheme and action known) and discovery found a provider for it, the form's fields join the ask's slots (`core/settlement/field_slots.py`). They come from the form's `ActionSchema`, read from the API packs at boot, never from the discovery response. Each field's source says who fills it: a fixed field from the schema, a provider field (`provider.id`, `provider.descriptor.name`) from the top-ranked provider discovery found, a farmer field from the farmer. The OTP has no slot until init has run. The action, scheme and place are asked first, one at a time. Then the farmer fields are asked a group at a time, in an order code decides (`core/settlement/asking_order.py`): the fields init does not need, then the ones it needs (read from the scheme's init schema, never by name), then the OTP. A scheme with no init asks every farmer field at once. The composer asks for the group by the fields' labels and choices, never their paths, and no form block is sent. The session keeps the turn's asks, each with its fields' values and whether each was asked (ADR-0028). An ask keeps one id for the whole session. Intent is told the session's open form journeys by id, with each field's name, label and choices and whether it is given, never a value. For each it returns whether the message continues it ("PMK1234"), leaves it waiting ("full form of PMFBY") or drops it ("forget the complaint"), and the values the message gives for a journey that continues. Code swaps a tagged value back for the real one, leaves out one it cannot, and checks each against its field's rules, as the form path does; a value that breaks them is asked again. A journey that continues joins the turn with its values; one that waits, or that intent says nothing of, stays in the session, untouched, so its questions do not nag; one that is dropped is closed as `dropped`. Code does not second-guess intent: it looks each ask up by id and applies what intent said (`apply_open_ask_updates`). Closed asks stay in the session. Other asks are read again from the history, as before.

**Filing a form asked in text (#263, ADR-0028).** Once every field of a text-only ask is in, settlement says it is settled, and code files it in the same turn, before the planner runs (`orchestration/form_filing.py`, `TextFormFiler`). It reuses the form path's steps (`DetailsFiler`): the same call, the same failure answers, the same "done" record. The planner plans only the turn's other asks, and the provider's answer joins the evidence after the planner's sources, so the composer words both. A scheme that needs init (PM-KISAN) gets init first: the details wait in the session as on the form path, keyed `ask:<id>`, the ask stays open with the OTP field marked asked, and the composer asks for "the one-time password the provider sent". Without a session store init is not sent. On the next turn intent reads the OTP like any field; given, it becomes a slot (`build_field_slots`), and the waiting details go to the provider with it. The OTP is never saved. A reply without it asks again, with no second init. One the provider did not use keeps the details waiting, and the farmer gets the form path's reason as text, without the form. Not yet: resending the OTP in text, a limit on tries, and marking an ask fulfilled, unfulfilled or errored.

**Each step's result carries its ask.** After intent, a step takes asks and gives back each ask with what the step learned. Settlement gives an `AskSettlement`. Discovery gives a `DiscoveredAsk`: the ask, the search it was part of, what was found, and the sender's ranking. The planner gives an `AskEvidence`. So no step keeps one list beside another, and a model's tool call turns an ask id into its `DiscoveredAsk` once. An `Intent` is built in one place, where the asks are made, and no later step takes one. A submitted form stands for one ask and passes that ask.

**The action of an ask.** The intent model returns an `action` for every ask: `support` (raise something new), `status` (check one already raised), `unclear` (they want something done and did not say which) or nothing (they want an answer). Only `unclear` is asked, as "new or old?". It is never guessed: a wrong guess is a second complaint, or a ticket number the farmer does not have. With no action there is no form question at all. `unclear` is its own type, so it can never pick a form. A known action also makes the provider search a service search, however the ask is worded: "how do I file a complaint" finds the grievance provider.

**When an ask needs a place at all.** An ask that names no place is not always missing one: "how do I grow potatoes" has an answer from nowhere in particular. The schema pack decides. A pack that indexes a location (`WeatherObservation`, `MandiPrice` via `market.location`, `AgricultureFacility`) needs a place; a pack that indexes none (`KnowledgeAdvisory`) does not. `DomainSchema.needs_place` reads this off the pack's `indexable_paths`. The check runs right after intent, as part of settlement (above), over the packs the index lists for the ask's category (`is_place_needed` in `core/schema_packs/service.py`): the ask goes on when any of them needs no place, and the composer asks for a place when every one does. An ask with no pack is not asked for a place. The planner's `select` tool applies the same rule per option, so an advisory is called without a point and a forecast is not. On a mixed turn the answerable ask is written and the question follows. Nothing is added to an answer written without a place; the classifier is never asked whether a place matters. Discovery reads the same rule through the same function: a discover call carries the spatial filter only when every pack it asks for needs a place. An ask with no pack, such as a scheme ask, carries no filter either. A grievance, an advisory or a scheme is searched everywhere, even when the user's place is known, because a filter on coverage areas drops every resource that has none.

**Which provider answers — the calling sender's ranking (ADR-0019, ADR-0020).** Several providers can serve the same topic in the same place, and which one answers is the **adopter's** decision rather than the model's. The experience layer names itself in the request context's `senderId` field; the rankings live in the network registry, never in the DSS — asked on every turn, one search fetching the sender's row and the `default` row together — per sender and per capability, an ordered list of provider ids — first choice, second choice. The ranking is applied once, on the way out of the discovery stage (`orchestration/discovery.py`), so everything downstream — the no-match check, the planner's candidates, `describe_capability`, and the Direct answers the catalog already holds — reads an already-ranked set and knows nothing about senders. A registry that cannot be reached costs the ranking, never the turn.

Three rules shape it. **A ranking is exclusive**: a provider it does not name is never called, because vetting a source is the point and an ordering-only list could never rule one out. **The fallback is per capability, not per sender**: a sender that ranks only `Weather` is served the default's `Market` list, and a caller that named no sender — or one nobody registered — gets the default throughout and is never refused. **A ranking's capability is a subject category** (`Weather`, `Market`), not a resolved `@type`: an adopter picks providers for weather, and one category can resolve to several `@type`s.

The planner's `select` then makes one call per *ask* rather than per candidate: every ranked provider serving the chosen capability's `@type` is consulted concurrently, and the answer is built from the first ranked provider that returned anything. The rest are recorded and dropped — the unused answers are what tells the team later whether the ranking is ordered the right way round. When the first provider's data cannot answer the ask, the planner calls `select_next`, which swaps in the next ranked provider's data without calling anyone again (ADR-0019). The planner judges whether the data is enough; each switch is logged as `next_provider_used`. Direct answers the catalog already holds do not go through `select` and still come from the best-ranked provider.

A mandi price is asked for over the days the question names. The planner sets the `validity` window from the Market skill, using today's date from its prompt, read in `DSS_LOCAL_TIMEZONE` (India time by default, as the providers date their data): a named period as asked, the week up to a named day, and the week up to today when no day is named or it is after today. A week, because markets report late and not every day. When the model sends no window, `core/planner/resource_attributes.py` adds the week up to today, because Agmarknet refuses a MandiPrice `select` without one. Agmarknet answers for the asked market's whole district, so one `select` brings back many markets and days, and the planner passes them on as it does any data. The Market skill, offered only on a Market turn, tells the planner to keep other markets' prices rather than read them as the wrong place (ADR-0025). The composer's general prompt has it give the asked place's latest figure, or say it had none and give each other place's latest, naming the place and date of every figure.

The rankings are registry rows (`DSS_PROVIDER_PREFERENCES_BASE_URL`; unset means no ranking applies anywhere) behind an async `ProviderPreferences` port, so where they come from is the composition root's business and nobody else's. The merge rule lives in `core/provider_preferences`, not in the adapter, so no reader of the rows can drift on what "falls back to the default" means.

**The scheme an ask names (as implemented on this branch — ADR-0021).** The intent classifier is shown the **scheme catalog** the tenant mounts as CSV (`DSS_SCHEMES_CONFIG_PATH`; nothing ships in the image): each row's code, name and aliases. It returns a `scheme_code` per ask, or null. `classify_intent` keeps the code only if the catalog holds it, so the model cannot invent a scheme. A kept code puts the whole `Scheme` on the ask as `Ask.scheme`, beside `place`, so the form step and the provider filter read a key, never words, and the ask's `agriculture_subjects` becomes the official name. The catalog's `scheme_code` is the network's code, verbatim and case-exact. The classifier's category stands; nothing after intent changes it. The intent span shows each ask's code, `[PMFBY]`, so a wrong match can be read there.

This is a **pre-discovery hint, not a governed-code source.** Routing uses `subject_categories` alone (§5.2), so what the official name buys is a subject the planner can build a request from and the composer can name back to the farmer. Governed codes still come only from a provider's own advertised vocabulary via `describe_capability` (§5.4). The match is the model's judgement, not a lookup, so only an eval shows how often it is wrong; and the prompt grows by about one line per scheme.

**Discovering a scheme ask (ADR-0009).** Discovery resolves an ask's `(subject_categories, interaction_type)` to the `@type` values a provider can serve, using an index built from each schema pack: a catalog pack's example `subjectCategories`, an API pack's `@type` (see Forms from API schema packs below). No published pack declares `Scheme`, so a scheme ask resolved to nothing and `/discover` was never called for it. A scheme ask is therefore discovered on its **subject category alone**: the `/discover` jsonpath filter already matches `subjectCategories` rather than `@type`, so the request is well-formed with no `@type` — `schemaContext` is omitted rather than sent empty. This is a named exception, not a general fallback; for every other category an unresolved pair is our own index hole and still raises `CapabilityUnresolved`.

**Forms from API schema packs (#205).** A second kind of pack, the API schema pack (e.g. `Grievance`), describes a call the DSS makes for a farmer: filing a grievance (`support`), reading a case (`status`). Its root names one schema per call in `x-oan-schema-by-action`, and each call has one leaf per scheme (`PMFBYSupport`). At boot the DSS reads every leaf into an `ActionSchema`: each `mustSend` path, its rules, and who fills it — fixed by the schema, the provider discovery found, or the farmer. The farmer's paths become a `FormDefinition`, held in a `FormRegistry` keyed by `(scheme, category, action)` and handed to the orchestrator. `catalog/publish` is not a form; discovery reads it. Every action is registered. An `init` call (PM-KISAN's, which sends the farmer an OTP) gets no form of its own: what it sends comes from the details form. Its form, under the `init` context, is what the farmer fills once `init` has run: the init fields of an action that needs it, e.g. the OTP. A field the farmer fills only once `init` has run is marked as an init field, kept off the details form and filled only from what the farmer sends after `init`. The pack does not mark these fields yet, so for now any field under `challenge` counts; v2 packs will mark them. The form path runs `init` before the call that needs it (§5.1). It sits in the same folder as the catalog packs; its `profile.json` says `"semantic_model": "provider-api"`, a catalog pack's says `"generalised"`. Discovery indexes an API pack differently from a catalog pack, because its examples carry no `subjectCategories`. Its category is the name its `@type` ends in (`openagrinet:Grievance` → `Grievance`). Its action type comes from the `interaction_type` in its `profile.json`: `Advise` → `Knowledge`, `Observe` and `Transact` → `Service`; an API pack with any other `interaction_type` is left out, and the log says which. So filing a grievance finds the grievance providers. Asking how to file one finds them too: an ask with a known action is searched as a service, however it is worded. This is a stopgap until network-specs says how an API pack declares its categories. No API packs, or a bad one, never stops the boot: the registry is empty or leaves that pack out, and the log says which. The pack has no labels yet, so a field's label is its path in words, except the OTP: when `init` sent an OTP, its form's field reads "Enter OTP", fixed in code. Labels are written in English and translated on the way out, with the button text. The registry keeps each leaf's `ActionSchema`, and the `support` call's body is built from it: fixed values from the pack, `provider.*` from the capability discovery returned, the rest from the form, plus `@context` and `@type` from the pack's `x-jsonld`. The reply rides `message.support.channels[0]`, as the request did.

**Domain language.** Terms used precisely throughout this document and the code:

| Term | Meaning |
|---|---|
| **Ask** | One thing a turn wants: a `subject_categories` + `interaction_type` + optional `agriculture_subjects` + `place`. A turn may hold several, each with its own place. |
| **ResolvedPlace** | A place that resolved: `name`, an ordered `within` chain of ancestors (coarsest first, no level words — country/state/district for India, whatever levels an adopter's own geography uses), `geometry`, and `source` (how it was decided). |
| **AmbiguousPlace** | A name that matched more than one area — `unresolved_name` plus every `AreaMatch` candidate, so the farmer can be asked which one. |
| **UnresolvedPlace** | A name no place source carries, or a whole state or region (`region` set). A region is never used as the place: one point cannot stand for a state, so the farmer is asked for a smaller place in it. |
| **PlaceSource** | How a `ResolvedPlace` was decided: `named` (the farmer said it, this turn), `carried` (carried forward from earlier in the session), `asserted_area` (the platform's `location.area`, resolved through the same lookup), `asserted_geometry` (the platform's `location.geometry`, used as-is), `near_user` (the user named a whole state, or a word in its name; this is their own place inside it, so the answer must name it). |
| **Sender** | The experience-layer application that sent the turn, named in the request context's `senderId`. Names the caller, never the farmer. Selects whose provider ranking applies; an unknown one is answered on the default, never refused. |
| **BPP** | The network participant that published a catalog, named by its `bppId` and `bppUri`. Every select, support or status call is addressed to it: `receiverId` and `bppUri` on the wire. A catalog that names no BPP cannot be called and is dropped at discovery. |
| **Provider ranking** | One sender's ordered provider ids for one capability, best first. Exclusive — a provider it does not name is never called. Falls back to a default per capability. |
| **Capability (ranking)** | What a ranking is keyed on: an ask's own subject category (`Weather`, `Market`) — the registry's word for it. Not the resolved `@type` that discovery calls a capability. |
| **Scheme catalog** | The tenant-mounted list of government schemes the deployment serves — `scheme_code`, `scheme_name`, `scheme_aliases`. Tenant-owned domain data, not operator config. |
| **Capability index** | `(subject_categories, action_type) → @type` values. A catalog pack is indexed under the `subjectCategories` in its examples, for both action types. An API pack is indexed under the name its `@type` ends in, for the action type its `interaction_type` names. What discovery routes on; a missing pair means the DSS cannot name a type, not that no provider serves it. |
| **API schema pack** | A pack whose `profile.json` says `"semantic_model": "provider-api"`. It describes calls the DSS makes for a farmer (`support`, `status`), one leaf per scheme. Forms are built from it; its `catalog/publish` leaf is what a desk advertises. |
| **Form registry** | The forms built from the API packs at boot, keyed by `(scheme, category, action)`. The orchestrator finds a form by that key; it never holds the farmer's values. |
| **Alias** | One way a farmer might name a scheme ("PKVY", "organic farming scheme") or a place ("Bangalore" for "Bengaluru Urban"). Indexed normalized; a scheme alias must be scheme-distinctive, never a bare commodity word. |
| **Canonicalize** | Replace an ask's free-text subject with the catalog's official scheme name, *without* changing what kind of ask it is. |
| **Governed code** | A value a provider advertises as one it serves (`supportedCommodities: 78=Tomato`). Comes from the network, never from DSS config. |
| **Network action** | What an outbound message is for. Two: `discover` and `select`. Both answer on the same call, so there is no separate reply message. |
| **Network context** | The envelope on every network message: action, version, ids and timestamp. A discover names the schema it asks about; a select names who is asking whom. The two are different shapes, not one shape with blanks. |
| **Network schema context** | Which schema a discover asks about — the pack's own JSON-LD `@context` URL with the `@type` as a fragment. Confusingly close to the term above, and a different thing: one is the envelope, the other is a field inside it. Absent when no type was resolved, never empty. |
| **Network schema type** | A resource's `@type`, as a prefixed name: `openagrinet:MandiPrice`. The code calls it `capability` where it is being planned against. An open set — whichever schema packs a deployment mounts. |
| **Network transaction id** | The id tying a farmer's question to every network call made answering it. The caller's, or minted at the edge when they send none, and never replaced mid-turn. It is also the turn's `traceId`. |

**Layered extraction (v1 direction).** Each layer is cheaper than the next; the pipeline stops at the first layer that returns a confident intent. The layers, in order:

1. **Session cache.** In-session lookup keyed by `(session_id, normalised_query)`. Hits the case where a user repeats or lightly rephrases the same question inside one conversation. Constant time, no model call, no embedding lookup. Scoped to one conversation, so it may be written inline during the turn.
2. **Global frequency cache.** Cross-session cache of the most frequently seen `normalised_query → intent` mappings for this tenant. Populated from earlier LLM-classified intents. Bounded size, LRU eviction, TTL to protect against taxonomy drift. Constant time.
3. **Pattern / regex match.** Handcrafted rules for high-confidence deterministic cases — mobile numbers, explicit slash-commands, canonical Provider names, structured queries the adopter knows about. Declared in tenant config; runs before any model is loaded. Deterministic.
4. **Embedding similarity.** Query embedding matched against artifact embeddings (built from descriptions + example queries + tagged domains). Fast, cheap.
5. **LLM classifier fallback.** If similarity confidence is low or the query is ambiguous, a small LLM call determines intent using artifact metadata. The result is written back to the global frequency cache so the next occurrence is served from layer 2.

Each layer emits its outcome (`hit` / `miss` / `low_confidence`) to operational evidence so the tenant can see the cache-hit ratio and where LLM cost is being spent.

**Cross-session cache writes happen after the answer, not during the turn.** Because intent recognition does not wait on a moderation verdict (§3.0, they run in parallel), an in-turn write to the tenant-wide layer-2 cache would let an unmoderated turn influence later turns in other sessions. The write is therefore gated on two conditions: moderation allowed the turn, **and** the turn produced a reviewed, accepted response. A turn that ended in reviewer rejection, a no-match (§7), or a Provider failure does not teach the cache that its classification was good.

Accepted trade-off: layer 2 warms more slowly, since only successful turns contribute. A cache that learns from failures is worse than a cold one.

Cache keys use the **normalised** query. Raw user utterances can carry personal data (§8.3), and a cross-session, tenant-wide store of raw utterances would be a durable record of user content — which §6.1 does not permit. Normalisation and entity stripping before key construction avoids the problem rather than mitigating it.

**Taxonomy.** The DSS ships a base taxonomy (`dairy`, `finance`, `weather`, `agri-scheme`, `livestock-health`, `soil-health`, `crop-advisory`, `mandi-prices`, …). Adopters extend locally. The DPG governs the taxonomy centrally — extensions that become widely used get promoted; deprecated tags follow a versioning lifecycle. The same taxonomy is used at **knowledge ingestion** so RAG retrieval respects the same intent structure that routing uses.

**Adopter obligation:**
- Every MCP tool declaration includes a domain tag and a description.
- Every Provider catalog includes a capability descriptor (domain + intent patterns + example queries).
- Every Skill frontmatter declares its domain and example queries.
- These are enforced by schema validation.

### 5.3 Deployment model 

- Distributed as a versioned container image (`agent-core:X.Y.Z`).
- Adopters pull the image, run it in their network alongside the Experience API, mount their `/config` volume.
- Same immutable image across all adopters and versions.
- Extension happens through mounted config, not code changes.

### 5.4 Catalog access — the DSS does not own the catalog

**Catalog caching lives outside the DSS.** The DSS queries capability discovery through the Network Consumer Adapter, which owns catalog caching, subscription, TTL, and invalidation. This follows directly from §1.2: the DSS does not maintain the authoritative catalog index, nor resolve Provider endpoints, keys, schemas, or participation status. An embedded, subscription-fed catalog inside the DSS would be difficult to distinguish from exactly that.

The DSS **may** cache its own selection decisions — "for this intent, this capability was chosen" — to avoid re-deriving a selection for a similar query. The constraint is what may be cached:

- **Cacheable:** capability *references* (capability + schema version), which is a record of what the DSS decided.
- **Not cacheable:** endpoints, keys, or participation status, which is a record of what is live.

Every cached reference is still resolved through the adapter at execution time, so the adapter remains free to report that a capability is unavailable or now resolves elsewhere. Provider participation changes without notice — deregistration, endpoint moves, schema bumps, serving-area changes, transient unhealthiness — and the adapter is the only component positioned to know. Caching a reference skips the selection *reasoning*; it must never skip the *resolution*.

As with intent caching (§5.2), only selections from turns that produced an accepted response are cached.

### 5.5 Plan as a first-class artifact

The planner produces an explicit **plan** — a structured, inspectable artifact — rather than deciding one step at a time and leaving the plan implicit in a tool-call trace. Three reasons, each tied to a commitment made elsewhere in this document:

- **Policy can see the whole turn.** A per-call checkpoint can only judge one call in isolation, which makes combination rules ("these two data categories must not be disclosed in the same turn") inexpressible. Evaluating a plan before execution makes them expressible.
- **Evidence comes almost free.** §6.3 requires a record of selected capability and dependency class *without* storing content. A plan is structurally that — intent-to-act with no payloads in it.
- **Adopters can verify their configuration.** A plan shows what a given config produced without anyone reading model transcripts. That is the difference between "configuration-driven" as a claim and as something an adopter can check.

**Costs accepted.** A plan is built against capability information that can shift before a later step executes; there is a planning phase before any output can stream, which matters most on voice; and a wrong plan commits to several steps of wrongness where a step-at-a-time approach would self-correct. Bounded iteration on the sufficiency check (§3.2) is what recovers the self-correction.

**Plan reuse is deferred.** A prepared-statement model — cache the plan shape for a recurring intent, bind entities per turn — is attractive, and the intent object (§5.2) is already shaped for it (`primary_domain` + `action_type` as the statement, `entities{}` as bind parameters). It is **not** a v1 commitment, because the analogy breaks in one important place: a query optimiser is deterministic and owns its schema, whereas a planner samples one plan among several possible ones. A frozen bad plan yields a confidently wrong answer, not merely a slow one. Two further hazards: a semantic analogue of parameter sniffing (a plan compiled for one region hardcoding a Provider wrong for another), and imprecise invalidation (nothing tells the DSS which cached plans referenced a capability that just changed). Policy must in any case be re-evaluated per execution — it can depend on bound entities, context, and time — so a plan cache saves the planning call, not the policy check.

v1 therefore plans fresh every turn and **instruments plan-shape recurrence**, so the decision to build a plan cache rests on a measured hit rate rather than an assumption. If built, two guardrails: cache only plans from accepted turns, and bind only entities the planner explicitly declared bindable — never inferred.

---

## 6. Personal data, security, and operational evidence

### 6.1 PII posture -- Needs more discussions.

> **The current deployment deviates from this section, deliberately.** See
> ADR-0007 and `dss-design-v2.md` §8.11, which carry the detail — this document
> is being retired, so it is not restated here.

**Shared DSS processing does not receive raw personal data.** Personal payloads required by a declared Provider capability follow the protected direct Experience-to-Provider path and are not inserted into prompts, tool registries, shared context stores, logs, traces, or analytics.

- A **Provider-scoped subject reference** — opaque to everyone except the intended Provider — may be transported by Experience and both network adapter edges without being persisted or logged by intermediaries.
- **Data-use authorization** (a compact signed artifact or a resolvable reference) states what a named Provider may do, for a declared purpose, with permitted data categories, permitted operation, validity, and revocation status. The intended Provider validates it before resolving the reference or processing protected fields.
- If a deployment enables an extension that decrypts, translates, maps, or otherwise processes personal fields, that extension is an **explicit personal-data processor**. Its purpose, data categories, retention, isolation, authorization proof, and evidence obligations must be declared separately.

### 6.2 Redaction interceptor (implementation choice)

Any DPG code path that writes to durable storage — logs, traces, telemetry payloads, metrics, session snapshots, error dumps, audit records — must route through a **redaction interceptor** before the write lands. Redaction is enforced at the **sink layer** (logger, tracer, telemetry emitter), not per component. A DSS component may log a message that references raw PII; the sink strips or pseudonymises it before persistence. This makes the rule non-bypassable by construction.

- **Baseline rules ship with DSS.** Phone / mobile numbers and Aadhaar-like patterns covered out of the box.
- **Adopter-extensible.** Adopters declare additional patterns (farmer IDs, land-record numbers, coordinates precise enough to identify a plot, jurisdiction-specific identifiers) via mounted config.
- **Redaction vs pseudonymisation.** Baseline is redaction (`phone=***`). Adopters may opt fields into pseudonymisation (`phone=usr_a1b2c3`) when stable trace-correlation across a session is needed without leaking the raw value.
- **Consequence, once built.** Persisted artifacts observable by the DPG — Langfuse traces, application logs, telemetry, on-disk error dumps — never contain raw PII. Correlation across a session is preserved through pseudonymous tokens where declared. **This is the target, and it is now partly the present state.** ADR-0014 built the sink-layer step this section describes, for the sinks that face the wider audience. It sits in the OpenTelemetry Collector rather than in the process: spans are stripped of the six attributes carrying message text before they reach ClickHouse, and the log bridge exports INFO and above so provider request and response bodies — DEBUG-only — never leave the process at all. What is still missing is the rest of the design: pattern-based redaction of PII appearing *inside* text that is exported, the baseline phone/Aadhaar rules, adopter-declared patterns, and pseudonymisation. And one sink is deliberately exempt: Langfuse still receives message content verbatim, which is the bounded deviation ADR-0007 §5 recorded and ADR-0014 narrowed rather than closed. Application logs were already honoured — external request *and* response bodies go to DEBUG, so an INFO-level deployment logs the shape of a call and not its words.

**Request-path redaction (ADR-0015, proposed).** Identifiers inside the farmer's own text — Aadhaar, PAN, GSTIN, IFSC, card, phone, email, PM Kisan registration number, AgriStack farmer and farm IDs, and a name the farmer announces — are replaced with tags (`«phone_1»`) once, in the orchestrator, before the model call and before any write. This is not the sink step above: it runs at the source, so the prompt is protected too. Rules are adopter config (`DSS_REDACTION_CONFIG_PATH`), off unless `DSS_REDACTION_ENABLED=true`. A kept value reaches only the `/select` call for that turn and the farmer's own answer; Aadhaar and card are destroyed by default. Finding PII is a port (`ports/pii_identifier.py`, adapters in `adapters/pii_identifier/` — regex today); redacting it is core (`core/redaction/`: policy, tags, value map). The rules file lists the identifiers, which run side by side (`orchestration/redaction.py`). **Names by model (ADR-0016, proposed):** a `spacy` identifier (`en_core_web_sm`, English only). IndicNER, for Indian scripts, is built on `feat/136-onnx-identifier` and held back. **Wired (#133).** Redaction is the first stage of every turn (`Stage.REDACTION`), before the audit write and before intent ∥ moderation. Every later stage sees tags. The planner hands the map to `CapabilityInvocation.select(..., reveal=)`; the orchestrator puts kept values back into the events the farmer gets, while the audit record keeps tags. Counts per entity and failed identifiers go to telemetry (`dss.redaction.found`, `dss.redaction.failed`), never values. Built at boot in `entrypoint/composition/`; off, the turn passes through.

Concrete redaction-interceptor design (library integration vs sink processor, wire format for pseudonymisation tokens, adopter rule schema, per-sink coverage) is a v1 implementation detail — tracked in §8.

### 6.3 Operational evidence

The DSS emits non-personal evidence events for every turn:

- Random interaction identifier and DSS stage.
- Selected capability and dependency class.
- Policy, moderation, routing, and response-review outcome.
- Tool, adapter, model, persona, policy, and reviewer versions where applicable.
- Latency, timeout, retry, cancellation, escalation, and terminal outcome.
- Confidence or quality category **without storing the request or response content**.

How it leaves the process today (ADR-0007, ADR-0012):

- **Traces** — one span per turn and per stage, over OpenTelemetry into self-hosted Langfuse. They answer "why was this turn slow".
- **Metrics** — turn and stage duration, time to first word, turn count and cost, and tokens per stage, over the same endpoint. They answer "is this deployment slower or dearer than the last one". Off unless a collector is configured, since Langfuse drops metrics.
- **Logs** — over the same endpoint to ClickHouse, read in HyperDX (ADR-0024). Facts are log attributes, not text, so HyperDX can filter on them. Every turn line carries `transaction_id`, `turn_message_id`, `session_id` and `sender_id`; an absent one is left off. One line per HTTP request (not the health probe), one before and after each model call, and one per network call with its `message_id`, `network_id` and `provider_id`. A caught failure is WARNING with its type; an uncaught one is ERROR with its stack. Bodies stay at DEBUG and are never exported.
- **Labels stay bounded and non-personal** — stage, model, status and model profile only. Never a farmer's words, a provider, or a place. A test pins the allowed set.
- **What a caller sends never shapes a span** — HTTP requests get metrics, not spans, and inbound OpenTelemetry Baggage is not copied onto spans.
- Span code lives in `orchestration/` and `adapters/`, never `core/`.

---

## 7. Failure behaviour

- **Unsafe or disallowed requests** return a controlled rejection without invoking downstream capabilities.
- **Ambiguous requests** ask for clarification before a capability is invoked.
- **No suitable capability** returns a no-match outcome rather than a fabricated answer. This also covers the case where capabilities were invoked but the result was judged insufficient to answer the need (§3.2).
- **Dependency and Provider failures** preserve the Provider status and follow the declared retry or escalation policy.
- **Low-confidence or reviewer-rejected responses** are qualified, retried, or escalated according to policy. Reviewer-triggered retries re-render the response; they do not re-execute the plan (§3.2).
- **A DSS failure does not change Provider-owned state or hide an accepted Provider obligation.**

---

## 8. Assumptions and open items

### 8.1 Assumptions (what the DSS relies on from its neighbours)

- The Experience API validates the deployment assertion and supplies only permitted interaction context.
- The **Network Consumer Adapter** owns Discovery queries, Registry resolution, schema validation, signing, verification, correlation, and callback handling.
- Each Provider remains authoritative for its capability, workflow state, and result.
- Persona, policy, tool, reviewer, and model configurations are versioned and can be traced for operational review.

### 8.2 Implementation choices, not architectural mandates

The architecture is deliberately silent on these; this repo makes explicit choices, and alternative implementations may substitute equivalent behaviour:

- **Plan-then-execute** is one possible reasoning strategy — this repo uses it, with the plan as a first-class artifact (§5.5) and bounded iteration on a sufficiency check (§3.2). A single-step plan degenerates to a direct tool call and should not pay planning overhead. An implementation may use ReAct, another reasoning strategy, or a deterministic workflow while preserving the same DSS contract.
- **MCP** is one possible local-tool integration protocol — this repo uses it. An implementation may use another tool protocol.
- The logical functions may run in one process or in separately deployed modules. Deployment choices do not change the Experience Layer boundary or move Provider and Network Exchange responsibilities into the DSS.
- **Speed is measured by a benchmark, not a test** (ADR-0013). `benchmarks/` sends 30 fixed questions to a running DSS, with real models and faked providers, and reports time to the first answer piece, total time, time per stage and tokens per model call. A load mode runs several turns at once on a DSS limited to 1 CPU and 1 GiB. It lives outside `src/` and does not ship. How to run it: `docs/PLAYBOOK.md`.

### 8.3 Open items

DSS-scoped, deferred to v1 design and later governance:

- **Minimum DSS contracts** — request, response, tool, context, evidence, error. Now includes the **plan schema** (§5.5), since the plan is a first-class artifact that policy evaluates and evidence records.
- **Plan execution mechanics.** Step-failure handling, retry budgets, whether mid-execution replanning is ever permitted, and how partial side effects from an already-committed Provider call are reasoned about (§7 forbids changing Provider-owned state or hiding an accepted obligation). Direction: keep v1 failure behaviour simple and legible; the compensation problem is real and should not be entered accidentally.
- **Sufficiency check semantics** (§3.2) — how "enough to answer" is evaluated, its iteration bound, and the guarantee that bound exhaustion yields the §7 no-match outcome rather than a best-effort answer built from insufficient data.
- **Corrective-retry scope** (§5.5, §5.1) — confirming the retry re-renders in composition rather than re-executing the plan, and its bound.
- **Which deployment profiles require a DSS**, and which may use a deterministic Experience implementation.
- **Translation (#174).** Built for the languages a deployment lists (§5.1). The constraint from ADR-0011 is accepted, not solved: a translated answer starts only once the whole answer is written, then streams, so a translated farmer waits longer for the first piece. A translated fixed reply arrives as pieces (one call per block, in turn), where an untranslated one is a single final frame. The DSS has no language detection: it assumes the farmer types in `target_lang`. Open: routing by `source_lang` once the channel can detect it (readers of the farmer's text — intent, moderation, translate in — would key on it; writers on `target_lang`); falling back to answering directly when translation fails, instead of failing the turn; a cause code for translation failure; caching translated history; whether the `to`-language text belongs in `turns.jsonl`; each layer as its own `TurnRunner`.
- **DSS-internal caches vs user context.** §5.2 and §5.4 give the DSS caches of its own decisions (intent classifications, capability references). These must stay a distinct store from the Experience-owned conversation history and profile, which the DSS reads but never writes (§1.2). Open: whether they share infrastructure, and how the boundary is enforced rather than merely intended.
- **Evaluation thresholds, confidence categories, and human-escalation requirements.**
- **Conformance tests** that prove an alternative reasoning engine or tool adapter preserves the DSS contract.
- **Exact primitive schemas.** Direction locked; concrete schemas designed with the first prototype.
- **Skill routing algorithm.** Trigger-first-then-LLM is the v1 direction; details tuned during prototyping.
- **Response Reviewers vs post-response Policies.** May unify or stay separate.
- **Router scope.** Whether Skills go through the same Router as tools/Providers.
- **Voice-channel specifics.** Concurrent moderation patterns and voice-specific latency budgets.
- **Registry of MCP tool schemas.** Currently spec/docs contracts only; promote to Schema Registry later if cross-adopter interop needs emerge.
- **Name identification (ADR-0016).** Proposed. Open: a model that works on romanised Hinglish (spaCy tags "gehu" as a person); measured accuracy on our own synthetic set; crop words that are also names; names in Indian scripts (IndicNER, held back); moving models to a separate service.
- **Request-path redaction (ADR-0015).** Proposed; wired into the turn. Open: whether a schema pack should declare which fields may receive a kept value (today the planner decides); failing closed on a runtime error (today a failed identifier is dropped, and if all fail the turn continues raw); rejecting slow patterns at boot; carrying tags across turns; declaring phrases beyond English; telling the farmer not to share an Aadhaar; protecting crop and scheme words from being read as names; letting chosen stages (intent, moderation) see a value — tracked on #133.
- **Redaction interceptor implementation.** §6.2 fixes the PII posture and sink-layer enforcement model. Open: library integration vs sink processor, pseudonymisation-token wire format, adopter rule-schema shape, per-sink coverage. **Partly built, by ADR-0014.** The sink-layer step exists in the OpenTelemetry Collector: message-carrying span attributes are deleted before ClickHouse, and the log bridge exports INFO and above so provider bodies never leave the process. That is placement and coarse suppression, not redaction. Still open: pattern-based redaction of PII inside exported text, the baseline phone/Aadhaar rules, the adopter rule-schema shape, pseudonymisation-token wire format, and whether the remaining sink — Langfuse, which still gets content verbatim under ADR-0007 §5 — should keep its exemption or be brought behind the same step.
- **Stream resumability.** A dropped connection loses the pieces already sent; the DSS finishes the turn server-side and the caller recovers it from session history. ADR-0011 keeps this unchanged — no `id:` line, no `Last-Event-ID`. The known pattern is buffering each piece against `trace_id` so any replica can serve the rest on reconnect, which matters most on voice.
- **Adopter-supplied place source.** The place chain (§5.2) is built to take one more source behind the same lookup. Open: whether it is a plain service that follows our match shape or an MCP tool, how an adopter configures it, and who enforces "exact names only" (the source, or the DSS checking what comes back). The order is fixed: area file, the adopter's source, then Photon. Photon cache hit and miss metrics are also not built.
- **Request envelope `history` typing.** Concrete `TurnHistoryEntry` shape (roles, tool-call trace inclusion, redaction posture) deferred.
- **`UserDetails` extensibility.** Whether tenant-specific profile fields (farmer ID, region, land size) attach through an open `extra` dict on `UserDetails` or route through Context Providers projecting from a separate `user_context` payload. Leaning toward the latter.
- **PII posture — DSS envelope and forwarding rules.** The DPG architecture prescribes "shared DSS processing does not receive raw personal data" (Posture A). This repo's §5.1 envelope currently carries `user_id` and `phone`, and §6.2 implies raw PII may transit DSS with sink-layer redaction as the primary control (Posture B). Open questions: (1) which fields belong on `UserTurn` — session/interaction IDs and Provider-scoped opaque references only, or also raw identifiers? (2) does the DSS see free-text `query` when the query itself carries PII (names, addresses spoken by the user), and if so, is pre-DSS scrubbing an Experience-layer responsibility or a DSS one? *Partly answered by ADR-0015: the DSS scrubs identifiers with a fixed shape and announced names itself, before any stage sees them. Names in passing and places are #136.* (3) if PII may enter DSS in-flight, do we need per-Provider forwarding allowlists (which fields flow to which capability) in addition to sink-layer redaction? (4) how does personalisation ("Hi Ramesh…") work when DSS can't see the name — templated response with post-DSS substitution by the participating deployment, or opaque user-segment tokens? Needs discussion before v1 envelope is locked.
- **Resend OTP has no limit yet (#209, ADR-0026).** Each press texts the farmer and restarts the waiting entry's 180 seconds, so a looping client can send SMS and hold the details without end. A follow-up story adds a cap (default three), a cooldown, the OTP's expiry and a resend count. Until then a button label is translated per turn with no cache, and a translated label may pass WhatsApp's 20 characters: a channel adapter may use its own text for a known `name`.
- **Session state (ADR-0022).** What a form turn does when Redis cannot be reached: refuse, or start from an empty state (today's placeholder). What a killed process leaves behind: an OTP already used can look open until its entry expires.
- **Calling `init` (#207).** The pack says where `init`'s attributes go, but not what wraps them. The contract id and the one resource around them are copied from `status`, a guess until the pack says. The `/init` path is Beckn convention, as `/support` is.
- **Filing a form (#205). The pack gives no duplicate key, so a filing the provider took but answered late can be filed twice on a retry; one `messageId` per filing is the nearest thing until the pack names one. The `/support` path is Beckn convention; the pack's README never names it. Whether a ticket number is personal data (#206 asks the same). The scheme code as a `/discover` filter, which would also stop the offer path offering a form no provider serves. Form labels in the farmer's language. A pack pattern's `$` matches before a trailing newline in Python, as it does in the common Python validator, not as ECMA reads it. The `pre_tool_call` checkpoint for tenant policies before a provider call. Edge translation on the form path, which the text path has.

---

## 9. Related documents
- Model Context Protocol specification — https://modelcontextprotocol.io (implementation choice, §8.2).
