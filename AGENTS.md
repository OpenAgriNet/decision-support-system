# decision-support-system

## Service Overview
A reasoning runtime that interprets user queries and delivers curated answers from across network provider sources. This repo implements the **Decision Support System (DSS)** — an Experience Layer module of the OpenAgriNet (OAN) DPG, covering the Agriculture and Livestock domain (fishery may extend the taxonomy later).

## Architecture & domain reference
Do not duplicate architecture, domain model, or design-decision detail here — it goes stale immediately. The authoritative sources are:
- **`docs/DSS_ARCHITECTURE.md`** — DSS boundary, responsibilities, interfaces, logical functions, extension model, domain language, PII posture, open items. Read this before making any design decision.
- **`docs/ADR/`** — accepted architecture decisions.

**Keep the architecture doc current.** Whenever a design decision is made (framework choice, API shape, database/messaging choice, PII handling, etc.), update `docs/DSS_ARCHITECTURE.md` in the same change — do not let code and doc drift apart.

**Write an ADR for new tech-stack or design-direction decisions.** Any choice with real trade-offs — a new framework, library, database, messaging system, architectural pattern, or reversal of an existing ADR — gets a new `docs/ADR/NNNN-title.md` following the existing ADR format (context, decision drivers, considered options, decision outcome, consequences). Don't make load-bearing decisions silently in code or PR descriptions.

**Update this Tech Stack section whenever an ADR is accepted.** The list below is the current stack — kept current so this file can be trusted without re-reading every ADR. Whenever an ADR status flips to Accepted, update the entry here (and remove/replace what it supersedes) in the same change.

## Tech Stack
- Language: Python
- Orchestration framework: Pydantic AI
- HTTP framework: FastAPI on uvicorn (ADR-0006). One route, `POST /v1/turns`;
  `Accept` selects a single JSON body or the SSE stream. The composer always
  streams (ADR-0011) — SSE frames its pieces as `claim.delta`, JSON drains them.
  A form is a `form` content item, sent whole; the farmer sends it back as a
  `form` item, and a form handed back is a `form_error` item. A form may list
  `actions` (buttons beside submit); a press is the `form` item sent back
  with `action` set and no values, run on its own path (ADR-0026). Today only Resend OTP, on an OTP init form.
  A client that can only show text sends `message.attributes.response.acceptsForms: false`
  (default `true`) and is asked for the form's fields as questions instead.
- Async concurrency: anyio
- Dependency injection: Pydantic
- Package manager: uv
- Test framework: pytest
- Prompts: Jinja2 templates under `prompts/<component>/<lang>/`, registered in
  `configs/prompts.yaml` (ADR-0018). Each LLM component asks the
  `PromptProvider` port for its system prompt in the turn's target language;
  a language with no version falls back to English and the gap is traced. `en`
  is required per component and placeholders are validated at boot. Hindi
  ships as a marked demo. System-authored text (refusals, place pick lists,
  no-provider answers) stays English in code and is rendered in the turn's
  target language on the way out by the `localizer` prompt on the composer's
  binding — English skips the call, failures fall back to English.
- Telemetry destination: one OTLP endpoint, pointed at an OpenTelemetry Collector
  that fans out (ADR-0014) — traces to self-hosted Langfuse (ADR-0007) with message
  content, and traces + metrics + logs to an existing ClickHouse with that content
  deleted. Grafana reads ClickHouse. Nothing imports `langfuse` or a ClickHouse
  client: the endpoint is the seam, and routing is `otel/collector.yaml`.
- Tracing: OpenTelemetry over OTLP. Span code lives in `orchestration/` and
  `adapters/` only; `core/` never opens one (ADR-0012), which
  `tests/unit/test_core_isolation.py` enforces.
- Metrics: same endpoint, same slot pattern (ADR-0012 §6). Turn and stage duration,
  counts, tokens and cost as `dss.*`; HTTP request metrics from
  `opentelemetry-instrumentation-fastapi`. On by default (`OTEL_METRICS_EXPORTER=otlp`)
  and delta temporality, because ClickHouse is behind the collector. Stage names come
  from `observability/stages.py` and are a dashboard contract that
  `grafana/dashboards/dss.json` makes visible.
- Logs: the `dss` logger bridged to OTLP at INFO and above
  (`adapters/observability/logs.py`). The handler's level is a PII control, not a
  volume one — provider request/response bodies are DEBUG-only and must never be
  exported (ADR-0014). Facts go on the record as attributes, never in the text
  (ADR-0024): pass them as `extra`, or through `observability/trace_log.py`.
  A filter adds the turn's ids (`transaction_id`, `turn_message_id`,
  `session_id`, `sender_id`) to every line; stderr prints them as `key=value`.
  One access line per HTTP request; the `/openapi.json` health probe only when it fails.
- Place sources: an ordered chain behind `AreaLookup`. The area CSV first, then
  Photon (an OpenStreetMap place search) over HTTP when `DSS_PHOTON_BASE_URL` is
  set. An optional cache on `async-lru`, off by default. Counted in
  `dss.area_lookup.count`. An adopter's own source is a later story.
- Provider preference: which providers a sender wants, per capability (an
  ask's subject category), best first
  (ADR-0019, ADR-0020). The caller names itself in the request context's
  `senderId` field; the ranking is applied once on the way out of discovery,
  so everything downstream reads an already-ranked set. A ranking is
  exclusive — a provider it does not name is never called — and falls back to
  a default per capability, so an unknown or absent sender is answered rather than
  refused. One `select` consults every ranked provider for the ask and answers
  from the first that returned anything; the rest are logged. When that
  data cannot answer the ask, the planner calls `select_next` to use the
  next ranked provider's data instead (ADR-0019). The rankings
  live in the network registry, never in the DSS: when
  `DSS_PROVIDER_PREFERENCES_BASE_URL` is set, the async `ProviderPreferences`
  port is served per turn with one search fetching the sender's row and
  `default` together (the registry's `or` filter), and a lookup failure costs
  the ranking, never the turn. Unset
  (the default), no ranking applies anywhere.
- Settlement: after intent and discovery, beside moderation (ADR-0023,
  ADR-0027, proposed), code checks that each ask has the facts it
  needs, before any provider is called. Discovery searches every ask; only
  the settled asks' discovery goes on, so the planner never sees an
  unsettled one. Each fact
  is a slot: action, scheme, place. Which slots an ask needs comes from its
  packs (place) and the form registry (scheme, action). An ask with a
  missing or unsure slot gets one question, worded by the composer, beside
  the answers to the other asks; a scheme with no form here is not served.
  The intent model returns each ask's
  `action`: `support`, `status`, `unclear` or nothing, and only `unclear` is
  asked. For a text-only client, a form's fields become slots too, from the
  form's `ActionSchema` (fixed from the schema, provider from discovery,
  farmer from the farmer), asked a group at a time: what init does not need,
  then what it needs, then the OTP (ADR-0028, proposed). The session keeps
  the turn's asks, each with one id for the session. Intent is told the open
  form journeys by id (fields, never values), returns whether the message
  continues, leaves waiting or drops each, and the values it gives; code
  swaps tags back, checks each value against its field's rules, and applies
  what intent said without second-guessing it. Other asks
  are read again from the history. Once every field is in, code files the
  form in the same turn, with the form path's own steps, before the planner
  runs; the provider's answer joins the evidence. A scheme with init sends
  init, keeps the details waiting, and asks for the OTP in text; intent
  reads it, and the details go with it. The OTP is never saved.
- Session state: Redis (ADR-0022), through `redis` (redis-py). A `SessionStore`
  (orchestration) over a plain `KeyValueStore` port: `get`, `set` with a time
  to live, and redis-py's single-server lock (not Redlock), ownerless, with
  required `lease_seconds` and `acquire_timeout_seconds`. Every turn runs in a
  session, one at a time per session; text turns keep their asks and form
  field values (never the OTP's), keyed by `sender_id:session_id`, one hour
  per entry. Optional: unset
  `DSS_REDIS_URL` means no store, and a turn's session lasts that turn.
  It reverses "the DSS never owns session state" for form flows. Its own Redis: password, TLS,
  no saving to disk. Tests run a real Redis with `testcontainers`, Ryuk off.
- Speed benchmark: `benchmarks/` CLI, real models with the mock network; load mode
  runs the DSS in a 1 CPU / 1 GiB container (ADR-0013).

## Build & Run
Install: `uv sync`
Lint: `uv run ruff check .` (CI blocks on `src/` only; tests, benchmarks and tools are reported) · Format: `uv run ruff format .`
Test: `uv run pytest` — tier 6 (eval) is excluded; run it deliberately with `uv run pytest -m eval`
Run locally: `uv run uvicorn --factory dss.entrypoint.app:create_app --port 8077` — `POST /v1/turns`, `Accept` selects JSON or SSE; on SSE the answer arrives as one `claim.delta` per piece as the composer writes it, then `claim.completed`. The full pipeline is wired (`orchestration/orchestrator.py` is the live runner: intent → moderation → discovery → planner → composer); discovery + invocation are gated on the three network settings, so without them a local turn is `no_match`. See [`docs/PLAYBOOK.md`](./docs/PLAYBOOK.md) for curl recipes, knobs, and what is still fake.

## Conventions
Naming, versioning, changelog, git workflow, logging, and linting conventions are documented separately in [`CONVENTIONS.md`](./CONVENTIONS.md) — read that file before naming anything, writing a commit, or opening a PR.

## Code Quality
Before writing or changing code under `src/` or `tests/`, load the `writing-code` skill (`.claude/skills/writing-code/SKILL.md`). Code review is opt-in: a person runs `/review <pr | branch | path>`. Don't load it on your own.

## Writing Style
Applies to ADRs, PR descriptions, code comments, and any other document.
- Simple words, short sentences.
- No verbosity — say only what's needed.
- Write for a non-technical reader — a product owner, anyone without a software background.

## Folder Structure

Hexagonal / ports-and-adapters. The hard rule: **only `orchestration/` imports the orchestration framework (Pydantic AI).** `core/` never imports it — core services take and return plain domain objects, so they stay unit-testable without a framework runtime and a future framework swap only rewrites `orchestration/` (and maybe some of `adapters/`), never `core/`.

```
src/dss/
├── core/                     # Framework-agnostic domain logic — plain Python in, plain Python out.
│                             # One subpackage per DSS logical function (see docs/DSS_ARCHITECTURE.md §3):
│                             # moderation, intent, enrichment, routing, persona, execution, review, channel, redaction,
│                             # stream_response (the composer's answer, yielded as it is written).
│                             # Create a subpackage when its slice is built, not ahead of it.
│                             # Never imports Pydantic AI, pydantic-graph, MCP, or any vendor SDK.
│   ├── <function>/           # Each logical function owns its types alongside its service:
│   │                         #   models.py   — the types this function produces/consumes
│   │                         #   service.py  — module-level functions, not use-case classes
│   │                         # Split models.py into a models/ package only when it earns it
│   │                         # (many types); a two-type models/ package is over-structured.
│   └── shared/               # Models and behaviour used across core services (UserTurn, UserDetails).
│                             # Cross-cutting only — a type used by one function lives with it.
│
├── ports/                    # Interfaces the core depends on (Protocols/ABCs) — no implementation here.
│                             # e.g. LLMProvider, ToolGateway, NetworkConsumerAdapter, CatalogCache, EvidenceSink.
│                             # This is the seam that lets core be tested with fakes and adapters be swapped.
│
├── adapters/                 # Concrete implementations of ports — the only place vendor/framework/network
│                             # code is allowed to live outside orchestration/. One subpackage per port family:
│                             # llm/ (vLLM, OpenAI, Azure, Anthropic clients), mcp/ (tool gateway), cache/, evidence/.
│
├── orchestration/            # The ONLY package that imports the orchestration framework (Pydantic AI today).
│                             # Wires core services as steps/agents, defines control flow and policy checkpoints
│                             # (moderation / pre-tool-call / post-response), owns the framework's state schema.
│
├── config/                   # Loads and validates the 6 configuration primitives (Identity, Skills, Policies,
│                             # Context Providers, Response Reviewers, Clarification text) mounted under /config
│                             # per the extension model.
│
└── entrypoint/                # Whatever exposes the DSS to the Experience API — REST/gRPC/in-process is currently
                              # undecided (see docs/DSS_ARCHITECTURE.md); add an ADR when this is chosen.
```

## Testing Patterns
- Framework: pytest
- Style: TDD — write the failing test first before implementing.
- Test location: `tests/`, mirroring `src/dss/` (e.g. `tests/unit/core/routing/test_service.py`).

**Before writing any test, find your code's tier in this table and follow its row exactly:**

| Tier | Path | Code under test | Doubles / inputs | CI gate | Forbidden |
|---|---|---|---|---|---|
| 1. Core unit | `tests/unit/core/**` | `core/*/service.py` | Mock `ports/` Protocols; plain Python in/out | Every commit | Importing the orchestration framework; calling a real LLM/network |
| 2. Adapter contract | `tests/integration/adapters/**` | `adapters/**` | Recorded fixture or local test server | Every commit | Live network calls; asserting on `core/` business logic |
| 3. Orchestration integration | `tests/integration/orchestration/**` | `orchestration/**` (real Pydantic AI wiring) | Real graph/agent, mocked `ports/` below it | Every commit | Mocking the orchestration framework itself — that defeats the test's purpose |
| 4. LLM golden/replay | `tests/llm/golden/**` | Any LLM-in-the-loop flow | Recorded ("cassette") LLM responses, replayed | Every commit | Live LLM calls; asserting exact generated-text strings |
| 5. LLM structural | `tests/llm/structural/**` | LLM output shape | Real or replayed LLM call | Every commit | Asserting exact wording — assert schema/fields only (tool-call validates, `target_lang` honored, provenance present) |
| 6. LLM eval | `tests/eval/**` | End-to-end quality per domain | Live/small model, fixed query set, scored | Scheduled job only — **never** blocks a merge | Treating a score drop as a hard CI failure; running in the default `pytest` invocation |
| 7. E2E smoke | `tests/e2e/**` | Full `UserTurn → response` | Recorded/replayed LLM + tool responses | Every commit (keep this suite small) | Adding business-logic assertions here — that belongs in tier 1 |

**Hard rules:**
- One behavior → one tier. If a test needs two tiers' doubles at once, split it.
- Change a test before adding one. When a contract changes, update the test that already owns that behavior. Add a new test only for a new rule: one that can fail for a reason no existing test can.
- Tier 1 must outnumber every other tier combined. If it doesn't, you're testing at the wrong layer.
- Never assert exact LLM-generated text anywhere except tier 4 (where the cassette makes it deterministic).
- Tier 6 (eval) is diagnostic, not a gate — wire it to a schedule/dashboard, not to merge checks.
- Speed benchmarks live in `benchmarks/`, not `tests/`: a CLI with no pass or fail (ADR-0013). Its own code is tested in `tests/unit/benchmarks/` and `tests/integration/benchmarks/` like any other.

## Known Gotchas
- `docs/DSS_ARCHITECTURE.md` §8 (Open items) is the authoritative list of what's still undecided (PII posture, envelope shape, primitive schemas, etc.) — check it before assuming a contract is final.
- Interface shape (REST/gRPC/in-process), database, and messaging choices are all undecided as of this writing — do not assume any of them; check `docs/DSS_ARCHITECTURE.md` and `docs/ADR/` first, and add an ADR when one is chosen.
