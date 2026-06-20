# AutoPR - Architecture

Current architecture of the autonomous **issue-to-merge** system. AutoPR
turns a GitHub webhook event into a triaged, planned, coded, QA-gated, reviewed,
and merged pull request, with deterministic policy gates and resumable
human-review checkpoints along the way.

A designed overview image is in [`architecture.png`](architecture.png); the
Mermaid diagrams below are aligned to the current code paths.

---

## 1. System overview

Work is modeled as a **run** persisted in PostgreSQL and advanced through a
validated state machine by the orchestrator. The API never executes pipeline
work directly - it verifies signatures, filters supported webhook actions, and
enqueues jobs onto Redis. A separate worker process reserves jobs and drives the
coordinator, which runs agent stages through Ray workers and handles plain
orchestration steps locally. Shared observability helpers emit traces, metrics,
and logs across intake, queue processing, agents, QA tools, and LLM calls.

```mermaid
flowchart TB
    subgraph TRIG["External Triggers"]
        GH["GitHub Webhooks<br/>issues opened/reopened · approved PR reviews"]
        SLACK_BTN["Slack review buttons<br/>(approve / disapprove)"]
    end
    subgraph INTAKE["API & Intake Layer · apps/api · FastAPI"]
        WH["POST /webhooks/github<br/>verify → parse → filter → enqueue"]
        RUNS["GET /runs/{run_id}"]
        INTL["GET /internal/review/decision"]
        MET["GET /metrics · Prometheus"]
    end
    subgraph QUEUE["Async Job Queue · infra/redis · Redis"]
        QK["pending list"]
        PK["processing list"]
        DLQ["dead-letter list"]
    end
    subgraph WORKER["Worker · apps/worker"]
        WK["queue consumer<br/>reserve → dispatch (webhook|resume) → ack / fail"]
    end
    subgraph ORCH["Orchestrator · core/orchestrator"]
        CO["Coordinator"]
        SM["StateMachine<br/>validated transitions"]
        REG["Step Registry"]
        RES["Resume (post-approval)"]
    end
    subgraph ENGINE["Pipeline Steps · Ray actors + step logic"]
        direction LR
        TR["Triage"] --> PRE["Prepare"] --> PL["Plan"] --> CD["Code"] --> QA["QA"] --> PUB["Publish"] --> PRO["PR Open"] --> RV["Review"] --> MG["Merge"]
        QA -->|"retry while qa_retry_count < QA_MAX_RETRIES"| CD
    end
    subgraph QAJOBS["QA Tool Jobs · infra/ray/jobs/qa.py"]
        LINT["lint · ruff"]
        TEST["tests · pytest"]
        COV["coverage"]
        SEC["security · bandit"]
    end
    subgraph POLICY["Policy & Human Review"]
        PE["Policy engine<br/>core/policies"]
        RR["review_requests<br/>(resumable gates)"]
        SN["Slack notifications"]
    end
    subgraph DATA["Data & Persistence · infra/storage · PostgreSQL"]
        T1["runs"]
        T2["run_events"]
        T3["artifacts"]
        T4["review_requests"]
        T5["dead_letter_jobs"]
    end
    subgraph OBS["Observability · OpenTelemetry"]
        OTEL["OTel Collector"]
        PROM["Prometheus"]
        TEMPO["Tempo · traces"]
        LOKI["Loki · logs"]
        GRAF["Grafana dashboards"]
    end
    subgraph EXT["External Services"]
        GHAPI["GitHub REST API"]
        LLM["LLM Gateway<br/>Ollama · Anthropic · Google · OpenAI"]
    end
    GH --> WH
    SLACK_BTN --> INTL
    WH --> QK
    INTL -->|resume job| QK
    QK --> PK --> WK
    PK -. attempts exhausted .-> DLQ
    DLQ -.-> T5
    WK --> CO
    WK -.-> RES
    CO --> SM
    CO --> REG
    REG --> ENGINE
    QA --> QAJOBS
    RV --> PE
    PUB & RV -->|needs_review| RR --> SN
    ENGINE --> DATA
    ENGINE -->|"git + REST"| GHAPI
    ENGINE -->|"agent prompts"| LLM
    RUNS --> DATA
    OBS --> GRAF
    INTAKE & WORKER & ENGINE -. OTLP .-> OTEL --> PROM & TEMPO & LOKI
    MET --> PROM

    %% Responsibility colors: subtle fills for groups, stronger borders for nodes.
    classDef trigger fill:#eff6ff,stroke:#2563eb,color:#172554,stroke-width:1.5px;
    classDef intake fill:#ecfeff,stroke:#0891b2,color:#164e63,stroke-width:1.5px;
    classDef queue fill:#fff7ed,stroke:#ea580c,color:#7c2d12,stroke-width:1.5px;
    classDef worker fill:#fefce8,stroke:#ca8a04,color:#713f12,stroke-width:1.5px;
    classDef orch fill:#f5f3ff,stroke:#7c3aed,color:#3b0764,stroke-width:1.5px;
    classDef engine fill:#eef2ff,stroke:#4f46e5,color:#312e81,stroke-width:1.5px;
    classDef qa fill:#f0fdf4,stroke:#16a34a,color:#14532d,stroke-width:1.5px;
    classDef policy fill:#fff1f2,stroke:#e11d48,color:#881337,stroke-width:1.5px;
    classDef data fill:#f0f9ff,stroke:#0284c7,color:#0c4a6e,stroke-width:1.5px;
    classDef obs fill:#f8fafc,stroke:#64748b,color:#334155,stroke-width:1.5px;
    classDef external fill:#fdf4ff,stroke:#c026d3,color:#701a75,stroke-width:1.5px;

    class GH,SLACK_BTN trigger;
    class WH,RUNS,INTL,MET intake;
    class QK,PK,DLQ queue;
    class WK worker;
    class CO,SM,REG,RES orch;
    class TR,PRE,PL,CD,QA,PUB,PRO,RV,MG engine;
    class LINT,TEST,COV,SEC qa;
    class PE,RR,SN policy;
    class T1,T2,T3,T4,T5 data;
    class OTEL,PROM,TEMPO,LOKI,GRAF obs;
    class GHAPI,LLM external;

    style TRIG fill:#eff6ff,stroke:#93c5fd,color:#172554;
    style INTAKE fill:#ecfeff,stroke:#67e8f9,color:#164e63;
    style QUEUE fill:#fff7ed,stroke:#fdba74,color:#7c2d12;
    style WORKER fill:#fefce8,stroke:#fde047,color:#713f12;
    style ORCH fill:#f5f3ff,stroke:#c4b5fd,color:#3b0764;
    style ENGINE fill:#eef2ff,stroke:#a5b4fc,color:#312e81;
    style QAJOBS fill:#f0fdf4,stroke:#86efac,color:#14532d;
    style POLICY fill:#fff1f2,stroke:#fda4af,color:#881337;
    style DATA fill:#f0f9ff,stroke:#7dd3fc,color:#0c4a6e;
    style OBS fill:#f8fafc,stroke:#cbd5e1,color:#334155;
    style EXT fill:#fdf4ff,stroke:#f0abfc,color:#701a75;
```

AutoPR runs two workflow types. `ISSUE_TO_PR` covers the full `RECEIVED →
MERGED` path; `PR_TO_MERGE` starts from an already-open PR.

| Run type | Trigger | Stages (ordered `PipelineStep`s) |
|----------|---------|----------------------------------|
| `ISSUE_TO_PR` | `issues` opened/reopened when `AUTOPR_WEBHOOK_RUN_ON_ISSUES` is enabled (default `true`) | `triage → prepare → plan → code → qa → publish → pr_open → review → merge` |
| `PR_TO_MERGE` | submitted approved `pull_request_review` when `AUTOPR_WEBHOOK_MERGE_ON_APPROVAL` is enabled (default `false`) | `review → merge` |

---

## 2. Sequence diagram

End-to-end path from a webhook to a merged PR, including the QA retry loop, the
human-review pause, and the post-approval resume.

```mermaid
sequenceDiagram
    participant GH as GitHub
    participant API as FastAPI Intake
    participant RQ as Redis Queue
    participant WK as Worker
    participant CO as Coordinator
    participant EXEC as Step Execution
    participant DB as PostgreSQL
    participant SL as Slack
    GH->>API: webhook (issues / pull_request_review)
    API->>API: verify signature + parse + feature/action filtering
    API->>RQ: enqueue WebhookQueueMessage(s) (with trace context)
    API-->>GH: 202 Accepted
    WK->>RQ: reserve (BLMOVE pending → processing)
    WK->>CO: dispatch webhook job → run
    loop each PipelineStep
        CO->>CO: step.before() transitions
        CO->>EXEC: step.execute() (plain step or Ray worker)
        EXEC->>EXEC: LangGraph nodes / git / QA tools / LLM
        EXEC-->>CO: StageResult
        CO->>DB: upsert run + append event + save artifact
        CO->>CO: step.after() transitions
        alt failing QA and retries left
            CO->>CO: QA_RUNNING → CODING (+ qa_feedback)
            CO->>EXEC: rerun code then QA
        else resumable needs_review (publish gate / LLM soft gate)
            CO->>DB: create review_request
            CO->>SL: notify reviewers (approve/disapprove links)
            CO->>CO: pause run
        else non-success with no retry path
            CO->>CO: break pipeline
        end
    end
    WK->>RQ: ack (or fail → requeue / DLQ → dead_letter_jobs)
    Note over SL,API: Reviewer clicks approve → GET /internal/review/decision
    SL->>API: review decision (token)
    API->>RQ: enqueue resume job (approved)
    WK->>CO: resume_after_approval → re-enter pipeline at gate
```

---

## 3. Component responsibilities

| Component | Path | Responsibility |
|-----------|------|----------------|
| Intake API | `apps/api` | Verify + filter GitHub webhooks, enqueue enabled workflow jobs, expose run lookup, review-decision endpoint, and `/metrics`. Never runs pipeline work. |
| Worker | `apps/worker` | Reserve queue messages, dispatch webhook vs resume jobs, ack/fail, record dead-letters, send DLQ notifications. Owns Ray + git execution. |
| CLI | `apps/cli` | `autopr-git` - local git + GitHub operations. |
| Coordinator | `core/orchestrator/coordinator.py` | Own the run model, drive registered steps, persist every stage result + event, handle QA retries, raise review gates, record final state. |
| State machine | `core/orchestrator/state_machine.py`, `transitions.py` | Validate per-run-type transitions; record immutable transition history. |
| Pipeline steps | `core/orchestrator/steps/` | Own stage `before`/`execute`/`after` transitions; bridge coordinator ↔ Ray workers; apply policy/gate logic. |
| Resume | `core/orchestrator/resume.py` | Rebuild context and re-enter the pipeline at a gated stage after approval (runs in worker). |
| Agents | `core/agents/{triage,plan,code,qa,publish,pr,review,merge}` | Focused LangGraph graphs (`graph.py`/`nodes.py`/`runner.py`, prompts where needed) producing typed outputs. |
| Ray actors | `infra/ray` | Host agents + parallel QA tool workers; `runtime.py` initializes Ray; trace context restored per worker. |
| QA execution | `infra/qa`, `infra/ray/jobs/qa.py` | Materialize generated files over a cloned repo in isolated workspaces; run lint/test/coverage/security; aggregate results. |
| LLM gateway | `infra/llm` | Provider selection, per-model rate limits + concurrency caps, pricing/cost + token tracking, structured-output chains, prompt loading. |
| Policy engine | `core/policies` | Deterministic merge gates (high-risk, sensitive paths, non-green QA) and reviewer-facing finding formatting. |
| GitHub integration | `infra/github`, `infra/repo_worker` | REST client, webhook signature + payload filtering, local git clone/commit/push. |
| Storage | `infra/storage` | SQLAlchemy schema + persistence helpers for runs, events, artifacts, review requests, dead letters. |
| Queue | `infra/redis` | Redis-backed pending/processing/DLQ queue with retries, resume messages, and depth sampling. |
| Notifications | `infra/slack` | Needs-review, review-decision, and dead-letter Slack messages with signed action tokens. |
| Observability | `observability/` | Logging, tracing (`@traced`/`@traced_remote`), and metrics helpers shared by every process. |

### Pipeline engine detail

Each agent is a LangGraph graph; agent stages run as Ray remote actors and
exchange typed Pydantic contracts. Pipeline steps own state transitions; the
worker process owns Ray + git + LLM execution. `Prepare` clones the target repo
once (idempotent across QA retries) so the planner targets real files and QA
layers generated files on top of the real tree.

The code step orders plan steps by declared dependencies. Independent steps at
the same dependency level are dispatched concurrently through `CodeWorker`, and
later levels receive files generated by earlier levels as context.

| Stage | Type | Ray worker | Emits |
|-------|------|-----------|-------|
| Triage | LangGraph agent | `TriageWorker` | `TriageResult` |
| Prepare | Plain step | - | `repo_path` + `repo_map` |
| Plan | LangGraph agent | `PlanWorker` | `PlanOutput` |
| Code | LangGraph agent | `CodeWorker` | `CodeOutput` |
| QA | LangGraph agent | `QAWorker` (+ tool workers) | `QAOutput` |
| Publish | LangGraph agent | `PublishWorker` | git workspace push |
| PR Open | LangGraph agent | `PRWorker` | `PROpenOutput` |
| Review | LangGraph agent | `ReviewWorker` | `ReviewOutput` |
| Merge | LangGraph agent | `MergeWorker` | merge result |

The QA step fans out four checks as **parallel Ray workers** (`LintWorker`,
`TestWorker`, `CoverageWorker`, `SecurityWorker`). Each job materializes the
generated files into an isolated workspace, runs its tool inside a `Sandbox`,
cancels stragglers after the configured timeout, and then the QA agent
aggregates the tool results into one `QAOutput`.

---

## 4. Failure handling

AutoPR degrades safely at every layer; nothing silently drops.

| Failure | Handling |
|---------|----------|
| Failing QA stage | Coordinator routes `QA_RUNNING → CODING` with formatted QA feedback, up to `QA_MAX_RETRIES` (default `1`). |
| Runaway loops | `AUTOPR_MAX_AUTONOMOUS_LOOPS` (default `50`) caps total step executions; exceeding it blocks the run. |
| Unrecoverable stage | Missing inputs, clone failures, or hard policy blocks return a `BLOCKED` stage result; the run terminates in `BLOCKED` with a reason event. |
| Invalid transition | `StateMachine` raises `InvalidStateTransitionError` rather than allowing an illegal jump (no-op same-state transitions are allowed for idempotency). |
| Hard policy block | Review step sets `BLOCKED` and posts a reviewer-facing PR comment explaining the blocking findings. |
| Job processing error | Worker calls `queue.fail()`: message is requeued with an incremented attempt count until `AUTOPR_WEBHOOK_MAX_ATTEMPTS` (default `5`), then moved to the DLQ. |
| Dead letter | DLQ entries are persisted to `dead_letter_jobs` and a Slack dead-letter notification is sent. |
| Remote write safety | `AUTOPR_EXECUTE_REMOTE_ACTIONS` gates Publish/PR/Merge writes; unset/false prepares outputs but skips remote Git/GitHub mutations. |
| LLM output parse failure | Structured-output chains validate against Pydantic and record `autopr_llm_parse_errors`; parser retries apply. |
| Queue/connection blips | Reserve uses blocking `BLMOVE` with timeout and tolerates transient timeout/connection errors. |

Terminal `BLOCKED` is written without transition validation so the run can
always be stopped and audited regardless of current state.

---

## 5. Storage model

PostgreSQL is the durable store (SQLAlchemy, sync + async engines). Schema is
created idempotently on import under a Postgres advisory lock.

| Table | Stored data |
|-------|-------------|
| `runs` | Latest run snapshot - state, run type, repo, issue/PR number, serialized payload, timestamps. |
| `run_events` | Append-only timeline - transitions, stage results, review gates, resume decisions. |
| `artifacts` | Named per-stage artifacts keyed by run id (`stage_result:<idx>:<stage>`), unique per `(run_id, key)`. |
| `review_requests` | Pending / decided / applied human-review gates, Slack message refs, decision + execution run links. |
| `dead_letter_jobs` | Queue messages that exhausted retry attempts, with attempts and last error. |

Run state is persisted on the `runs` row, with `run_events` providing the
append-only audit trail for transitions, stage results, gates, and resume
decisions. It follows this lifecycle:

```mermaid
stateDiagram-v2
    [*] --> RECEIVED
    RECEIVED --> TRIAGED
    TRIAGED --> PLANNED
    PLANNED --> CODING
    CODING --> QA_RUNNING
    QA_RUNNING --> CODING: QA failed and retries left
    QA_RUNNING --> PUBLISHED: QA green
    PUBLISHED --> PR_OPENED
    PR_OPENED --> REVIEW_PENDING
    REVIEW_PENDING --> READY_TO_MERGE
    PR_OPENED --> READY_TO_MERGE
    READY_TO_MERGE --> MERGED
    MERGED --> [*]
    RECEIVED --> BLOCKED
    TRIAGED --> BLOCKED
    PLANNED --> BLOCKED
    CODING --> BLOCKED
    QA_RUNNING --> BLOCKED
    PUBLISHED --> BLOCKED
    PR_OPENED --> BLOCKED
    REVIEW_PENDING --> BLOCKED
    READY_TO_MERGE --> BLOCKED
    BLOCKED --> [*]
```

Every coordinator action upserts the run snapshot and appends an event. Status
lookup and audit use the stored run aggregate; approved human-review resumes use
the stored run plus the captured `review_requests.context`.

---

## 6. Queue lifecycle

`infra/redis/webhook_queue.py` implements a Redis-backed queue separating
pending, processing, and dead-letter work. It carries both webhook jobs and
human-review resume jobs, and propagates trace context through the envelope.

```mermaid
flowchart LR
    ENQ["enqueue / enqueue_resume<br/>LPUSH pending"] --> PEND["pending<br/>autopr:webhook:queue"]
    PEND -->|"reserve · BLMOVE RIGHT→LEFT"| PROC["processing<br/>autopr:webhook:processing"]
    PROC -->|"ack · LREM"| DONE([processed])
    PROC -->|"fail · attempts < max"| PEND
    PROC -->|"fail · attempts ≥ max"| DLQ["dead-letter<br/>autopr:webhook:dlq"]
    DLQ --> PERSIST["persist dead_letter_jobs<br/>+ Slack notify"]
```

- **Reserve** atomically moves a message pending → processing via blocking
  `BLMOVE` (visibility while in flight).
- **Ack** removes the raw message from the processing list on success.
- **Fail** increments `attempts`, records `last_error`, and either requeues to
  pending or, once `AUTOPR_WEBHOOK_MAX_ATTEMPTS` is reached, dead-letters it.
- A background **queue-depth sampler** exports `autopr_queue_depth{queue=...}`
  for pending/processing/dlq.
- Message kinds: `webhook` (rehydrated to `IssueToPRContext`/`PRToMergeContext`)
  and `resume` (carries `run_id`, `request_id`, `stage_index`, context).

---

## 7. HITL resume flow

Human-in-the-loop gates pause a run, persist enough context to resume it later,
and re-enter the pipeline exactly where it stopped after approval.

```mermaid
sequenceDiagram
    participant CO as Coordinator
    participant DB as PostgreSQL
    participant SL as Slack
    participant REV as Reviewer
    participant API as FastAPI
    participant RQ as Redis Queue
    participant WK as Worker
    CO->>CO: stage returns needs_review<br/>(publish gate or LLM soft gate)
    CO->>DB: create review_request (status=pending, stage_index, context)
    CO->>SL: send needs-review (signed approve/disapprove links)
    CO->>DB: attach slack_message_ref
    Note over CO: run pauses
    REV->>API: GET /internal/review/decision?token=...
    API->>DB: record_review_decision
    alt approved
        API->>RQ: enqueue_resume(run_id, request_id, stage_index, context)
        WK->>WK: resume_after_approval → re-enter at stage_index
        WK->>DB: mark_review_request_applied + review_decision_applied event
    else disapproved
        API->>DB: mark_review_request_applied + review_decision_applied event
        API->>API: comment_on_pull_request with findings
    end
```

Gate kinds:

- **Publish gate** - Publish step returns `needs_review`; the run pauses before
  remote write.
- **LLM soft gate** - Review agent's LLM merge-risk review reports
  `medium`/`high` risk and hasn't been approved; AutoPR refuses to auto-merge.

Only these two paths create persisted `review_requests` today. Other
`needs_review` stage results follow the normal non-success path: QA may retry if
its retry budget remains; otherwise execution stops without a resume message.

Resume runs in the **worker** (which owns Ray + git), forces
`execute_remote_actions=true` and `review_approved=true`, sets
`llm_soft_gate_approved=true` for LLM soft gates, and replays from the stored
`stage_index`. Hard policy denials are *not* soft gates - they block outright
with a PR comment.

---

## 8. Observability flow

API and worker entrypoints configure structured logging and tracing on startup;
Ray workers install logging through the Ray runtime hook, and traced remote
calls restore propagated context per task. Prometheus metrics are exposed from
the API and worker processes, while LLM metrics are emitted by LLM callbacks
when model calls run. Trace context is injected into the queue envelope and
restored inside Ray workers, so a single trace spans intake → queue →
coordinator → agent → LLM.

```mermaid
flowchart LR
    subgraph APP["App processes"]
        A1["api · worker · ray workers"]
    end
    A1 -->|"OTLP traces"| OTEL["OTel Collector"]
    A1 -->|"OTLP logs"| OTEL
    A1 -->|"OTLP metrics (LLM)"| OTEL
    A1 -->|"/metrics scrape (queue/stage/QA)"| PROM["Prometheus"]
    OTEL --> TEMPO["Tempo · traces"]
    OTEL --> LOKI["Loki · logs"]
    OTEL --> PROM
    TEMPO & LOKI & PROM --> GRAF["Grafana dashboards"]
```

| Signal | App side | Backend |
|--------|----------|---------|
| Traces | `tracing.py` - `@traced` / `@traced_remote`, context propagation across queue + Ray | OTel Collector → Tempo |
| Metrics | `metrics.py` - Prometheus client (queue/stage/QA) + OTel meter (LLM) | `/metrics` scrape + Collector → Prometheus |
| Logs | `logging.py` - structured stdlib logging + OTLP handler | OTel Collector → Loki |

Key metrics: webhook + queue counters and a queue-depth gauge; run and stage
counters plus stage-duration histograms; QA tool results/durations; and LLM
requests, in-flight, input/output tokens, tokens-per-request, tokens-per-second,
estimated USD cost, and parse errors. Provisioned Grafana dashboards:
`pipeline-overview`, `stage-funnel`, `queue-health`, `llm-metrics`,
`traces-explorer`.

---

## 9. Design trade-offs

| Decision | Why it matters | Cost accepted |
|----------|----------------|---------------|
| API/worker split | Webhook intake returns quickly and stays isolated from slow LLM, git, and QA work. | Jobs are asynchronous and at-least-once, so stage execution must be idempotent and observable. |
| Redis list queue (not a broker) | Gives explicit pending/processing/DLQ semantics with a small operational surface. | No native scheduling, priority, or leased visibility timeout; stuck processing entries need operational handling. |
| PostgreSQL run snapshot + event log | Run lookup, audit, artifacts, dead letters, and human-review resumes share one durable store. | Schema and payload changes must preserve compatibility with serialized run and review-request context. |
| Typed multi-agent pipeline on Ray | Focused LangGraph agents are easier to test and trace, while Ray gives concurrency for coding levels and QA tools. | Failures can happen at contract, serialization, actor startup, and distributed runtime boundaries. |
| Parallel QA with bounded retries | Lint, tests, coverage, and security run concurrently, and one automatic correction loop handles common model mistakes. | QA results must be aggregated carefully; retry budgets can mask flaky checks or stop before deeper failures are repaired. |
| Hard policy blocks vs LLM soft gates | Deterministic policy findings block merge outright; medium/high LLM merge risk requires human approval instead of trusting the model. | Some runs pause on reviewer availability, and hard blocks require external fixes rather than autonomous continuation. |
| Default-off remote writes with resumable approval | Local runs can exercise planning, coding, and QA without mutating GitHub; approval resumes the exact gated stage with remote execution enabled. | True end-to-end publish/merge flows depend on captured context, signed review decisions, and explicit remote-action enablement. |

### Non-goals (current scope)

Scheduler-based execution, JWT auth, cloud secret-manager integration, and
Kubernetes deployment are intentionally out of scope.
