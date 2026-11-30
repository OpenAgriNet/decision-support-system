# Eval framework: design

Draft. 30 Nov 2026.

- [Goal](#goal)
- [Glossary](#glossary)
- [Top level](#top-level)
- [What lives where](#what-lives-where)
- [Questions](#questions)
- [Run](#run)
- [Stand-in user](#stand-in-user)
- [Mock data and doors](#mock-data-and-doors)
- [Record](#record)
- [Mark](#mark)
- [Decide](#decide)
- [Storage](#storage)
- [Tools](#tools)
- [Open points](#open-points)
- [Later](#later)

## Goal

Show that the DSS is not worse than the legacy API on any capability, in every
supported language.

The same framework also compares one DSS setup against another: a new prompt,
skill, model or config.

It lives in a new repo that replaces the old eval repo.

## Glossary

- **Session.** One conversation. It is one entry in the questions file.
- **Turn.** One question and its reply. A session has one or more turns.
- **Run.** One suite sent to one system, once.
- **Check.** One thing a good reply must do, written on a session.
- **Door.** A mock of the provider network for one system.

## Top level

```mermaid
flowchart LR
  Q[1 Questions]

  subgraph ONE[Once per run: one system or one setup]
    RUN[2 Run] --> REC[(3 Record)] --> MARK[4 Mark]
  end

  Q --> RUN
  MARK -- two runs --> DEC[5 Decide]

  SYS[Legacy API or DSS] <--> RUN
  JM[Judge model] <--> MARK
  PER[Person] <--> DEC

  REC --> FILES[(Files: the truth)]
  MARK --> FILES
  DEC --> FILES
  FILES --> LF[Langfuse: a copy]
```

1. **Questions.** What we ask, and what a good reply looks like.
2. **Run.** Sends each question to one system through its adapter.
3. **Record.** What happened in one turn.
4. **Mark.** Metrics read the record and give scores.
5. **Decide.** Compares two runs and gives the verdict.

## What lives where

```mermaid
flowchart LR
  subgraph FW[Framework: names no system]
    Q[Questions]
    MD[(Mock data)]
    RUN[Runner]
    SU[Stand-in user]
    REC[(Record)]
    MARK[Mark]
    DEC[Decide]
  end

  subgraph AD[Adapters: each names one outside system]
    LA[Legacy adapter]
    DA[DSS adapter]
    LD[Legacy door]
    DD[DSS door]
    LP[Langfuse plug]
  end

  subgraph OUT[Outside the eval repo]
    LEG[Legacy API]
    DSS[DSS]
    JM[Judge model]
    LF[Langfuse]
    ST[(Object store)]
    PER[Person]
  end

  RUN --> LA --> LEG
  RUN --> DA --> DSS
  MD --> LD -- serves --> LEG
  MD --> DD -- serves --> DSS
  MARK --> JM
  DEC --> LP --> LF
  DEC --> PER
  REC --> ST
```

Adapters may import the framework. The framework never imports an adapter.

## Questions

Kept in git as YAML, one file per category. Langfuse gets a copy.

```yaml
- id: s-31
  category: mandi
  tags: [smoke]
  ask:
    en: "What is the price of wheat in Rajkot today?"
    hi: "आज राजकोट में गेहूं का भाव क्या है?"
  checks:
    - check: kind
      value: answer
    - check: contains
      value: "2100"
    - check: judge
      value: names the mandi

- id: s-166
  category: scheme
  ask:
    en: "I want to register a grievance in PM-KISAN."
  user_knows:
    enrollment_id: KL2210000980
    mobile: "9876543210"
    otp: "1111"
  max_turns: 8
  checks:
    - check: called
      value: grievance_filed
```

The shape:

- One entry is one session.
- With no `user_knows`, the session is one turn. With it, a stand-in user
  answers the system's questions until the end.
- Every check has the same shape: `check` names a metric, `value` is what
  that metric looks for.
- A new kind of check is a new metric. The shape does not change.
- With many turns, checks run on the whole conversation.

Upkeep:

- Sessions come from real legacy traffic. Personal details are removed first.
- An LLM drafts the checks. A person spot-checks about 50.
- Every change is a pull request. Experts can edit on GitHub.
- An id is never reused. New wording means a new id.

Suites:

| Suite | Picks |
|---|---|
| `smoke` | Sessions tagged `smoke`, a few from each category |
| `regression` | All sessions |
| `release` | All sessions, plus a fresh batch of real ones added after tuning stops |

## Run

```
Runner ──▶ Adapter ──▶ System ──▶ Mock door ──▶ Mock data
              ▲                       │
              └──── calls served ─────┘
```

One run, step by step:

```mermaid
sequenceDiagram
  participant R as Runner
  participant A as Adapter
  participant S as System
  participant D as Mock door
  participant L as Langfuse
  participant F as Files

  R->>A: ask one question, with our ids
  A->>S: request in the system's format
  S->>D: provider call, carrying our ids
  D-->>S: reply built from the facts
  S-->>A: answer
  S->>L: trace with token counts
  A->>D: which calls did you serve for this id
  D-->>A: the calls
  A-->>R: turn facts
  Note over R,A: repeated for every turn
  A->>L: tokens per turn, at the end of the run
  L-->>A: token counts
  R->>F: save the records
```

The config for one run:

```yaml
adapter: adapters.dss.DssAdapter
url: https://dss.dev.example
door_url: https://dss-door.dev.example
suite: smoke
parallel: 4
repeats: 1
store: s3://<bucket>/runs
```

- `parallel` is how many sessions run at once. The default is 1.
- `repeats` is how many times each session is run. The default is 1.

Our ids, and where each system carries them:

| Ours | DSS | Legacy |
|---|---|---|
| Session | `sessionId` | `session_id` |
| Turn | `transactionId` | `question_id` |

The runner:

- We keep our own runner. Any library must be pluggable.
- It takes a URL. It does not start the system.
- It knows no system. Only the adapter knows a system's API.
- It saves the suite and the version of the questions with the run.

The adapter:

- The framework never imports an adapter. A CI check enforces it.
- It puts our ids on each request. The door sorts its calls by them.
- Ids are unique per run: `<run>-<language>-<session>`. A turn's id adds the
  turn number.
- The DSS reports its code version and setup. The adapter saves them when a
  run starts. Legacy uses a typed label.

Guards:

- The eval repo owns the door. It runs as a server next to the system.
- The system's provider address and `door_url` must point to the same door.
  The run checks this at the start and stops if they differ.
- The adapter is strict. A reply it does not understand is an error, never an
  empty field.
- The smoke suite runs after every DSS deploy, with code checks only.

## Stand-in user

For a session with `user_knows`, a model plays the user. It writes its replies
freely.

Guards:

- It answers only what was asked, in one or two short sentences, in the
  session's language.
- A code check runs after every reply. Any number or id must be one from
  `user_knows`. If not, it tries once more.
- A session with a stand-in error is left out for both systems.
- Its model version and its instruction are pinned and saved with the run.
- Every stand-in reply is saved. The report shows how many sessions had a
  stand-in error.
- `max_turns` ends the session.
- It is a small model that neither system uses. It must reply naturally in
  every supported language.

## Mock data and doors

A row is a fact. A door answers in one system's format.

```
                      ┌─▶ DSS door ─────▶ reply in DSS format
facts (one file) ─────┤
                      └─▶ legacy door ──▶ reply in legacy format
```

```yaml
# mockdata/mandi_price.yaml
- when: { crop: wheat, market: rajkot }
  then: { price: 2100, unit: quintal }
```

A door is a small function with three steps:

1. Read what was asked.
2. Find the row.
3. Reply in the system's format.

Step 2 is shared, so both systems get the same facts.

Each door keeps a reply template, captured once from the real API. The values
in it come from the facts.

| To add | What changes |
|---|---|
| A new fact | The data file |
| A new kind of data | A data file, and one door function per system |
| A new system | One door function per kind of data |

Rules:

- The facts are made up. Only the reply format is real.
- A test checks that every door returns the same facts for every row.
- A door fakes every call its system makes. The DSS uses one address with
  different paths. Legacy uses several addresses, and all must point to its
  door.
- The system under test can reach only its door, the model and its own
  tracing. Any other outside call fails.

## Record

One turn: the question, and everything that came back. Facts only, no scores.

| Part | Holds | Filled by |
|---|---|---|
| Run facts | Run, system, setup, session, turn, kind, version | Runner |
| Turn facts | Question, reply, calls, sources, timings, tokens, raw response, extras | Adapter |

Rules:

- The framework defines the shape.
- A record is frozen when the run ends. After that it never changes.
- Only adapters and metrics look at the turn facts. So a new kind of record,
  such as voice, changes nothing else.
- Every turn fact is optional. A missing one means "not available".
- A fact that only one system has goes in extras.
- The expected reply is not in the record. It stays with the session in the
  questions file. Mark joins the two by session id.

Tokens:

- They come from the system's own traces in Langfuse. The adapter adds them up
  per turn at the end of the run.
- Each system's token count is checked once against a trusted number.

## Mark

```
record ──────────┐
                 ├─▶ join by session id ─▶ metrics ─▶ scores
questions file ──┘
```

Metrics come from two places:

| Source | Runs on |
|---|---|
| The run config | Every turn |
| The session's `checks` | That session only |

A metric is either code, or a prompt for the judge model. Code runs first.

A score:

```yaml
session: s-31
turn: 1
name: accuracy_completeness
score: 4
label: pass
reason: "covers price, mandi and date"
```

Scores:

- A config metric gives one score per turn. A check gives one score per
  session.
- Each prompt keeps its own scale. Each metric states its pass line. The
  label comes from that.
- A pass line is read from the prompt, checked against a person on about 50
  replies, and frozen before the release run.
- A missing field gives `not available`, never a fail.
- The scores file saves once: the run, the questions version, the judge model
  and the prompt versions.
- Marking again needs no new calls to the system.

The judge:

- It is not the model under test.
- It is picked by a test. Two candidates mark the same replies a person has
  marked. The one that agrees more wins.
- Its exact version is pinned. A new judge means a new baseline.
- No personal details go to it.

## Decide

```
run A scores ─┐
              ├─▶ fair pair? ─▶ compare each metric ─▶ verdict ─▶ person
run B scores ─┘
```

**Fair pair.** Suite, mock data, judge and prompts must match. For sessions,
only those both runs have, unchanged, are compared. The report says how many
were left out.

**Each metric has a role**, set in config:

| Role | How it is decided |
|---|---|
| Hard limit | A person reads each failed reply. A real safety failure fails the run. A made-up fact fails it only if it is serious |
| Compared | The gap between the two runs, with a range around it. Pass if the whole range is above the margin. Fail if all of it is below. Otherwise "cannot tell" |
| Report only | Shown. Never changes the verdict |

**Verdict.**

| If | Verdict |
|---|---|
| A hard limit or a compared metric fails | Fail |
| Nothing fails, but something is "cannot tell" | Needs a person |
| Everything passes | Pass |

Rules:

- Margins are set before the run.
- The release run runs each session three times.
- The final decision saves who, when and why.

Langfuse:

- Traces go to Langfuse by OpenTelemetry. Scores go by its Scores API.
- Judge scores go from our files to Langfuse. Human reviews come from
  Langfuse to our files.
- Both runs use the same session ids and metric names, so Langfuse shows them
  side by side.

## Storage

Run output goes to an object store. One setting chooses it:

```yaml
store: s3://<bucket>/runs
```

Another store, or a local folder, is a change to that line. The framework
writes through `fsspec`. It never calls S3 directly.

```
runs/
  r7/
    run.yaml          the run facts
    records.jsonl
    scores-1.jsonl    one file per marking pass
    reviews.yaml
reports/
  r6-vs-r7/
    report.md
```

Rules:

- Questions and mock data stay in git. Only run output goes to the store.
- During a run, each record is saved as its own small file. They are joined
  when the run ends. A stopped run can resume from any machine.
- Marking again writes a new scores file. It never overwrites an old one.

## Tools

We use what the DSS repo and the old eval repo already use. A new tool is
added only where the eval needs one.

| Part | Tools | New? |
|---|---|---|
| Base | Python 3.13, uv, ruff, pyright, pytest, GitHub Actions | No |
| Commands | Typer, rich | Yes |
| Questions and config | YAML, checked with Pydantic | No |
| Run | httpx, anyio | No |
| Mock doors | FastAPI, in a container | No |
| Judge and stand-in user | Pydantic AI, Jinja prompts | No |
| Records and scores | Pydantic, JSON Lines | No |
| Decide | numpy | Yes |
| Storage | fsspec, with S3 first | Yes |
| Langfuse | OpenTelemetry for traces, the Langfuse SDK for scores | Partly |
| Boundaries | import-linter in CI | Yes |

## Open points

To settle before the release run:

- The margin for each compared metric.
- Can Langfuse hold the final decision on a run?
- Is our Langfuse new enough for the compare view?
- The pool is small, so most verdicts will be "needs a person" at first.

To revisit during implementation:

- Run: are the strict adapter and the smoke run after each deploy enough to
  catch an API change?
- No made-up facts: count claims, as RAGAS and DeepEval do. Score = supported
  claims ÷ all claims.
- Accuracy: replace it with the session's `checks`.
- Citation and language quality: keep each prompt only if it agrees with a
  person.
- Tool call quality: drop it. We mark the reply, not the path.

## Later

- A cache for judge calls.
- Does our Langfuse support experiments over OpenTelemetry?
- The speed number that would stop a release.
- Where the six farmer ids in the old question set came from.
- Shadow traffic, then a small canary.
