# AegisRM

**A turn-based relationship-manager workbench with explicit consent, human review, and durable conversation state.**

![Python](https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white)
![Runtime dependencies](https://img.shields.io/badge/runtime_dependencies-standard_library-315C48)

AegisRM explores a practical question: **how should an AI-assisted financial conversation move forward when every claim, fact, and action needs a clear owner?**

The server owns the workflow. A customer provides and confirms a need; the system prepares a bounded suggestion; the assigned relationship manager reviews it; only an approved response reaches the fictional customer view. Every turn carries a version and a retry identifier, so corrections, interruptions, and uncertain responses can be handled explicitly.

**Current scope:** a working synthetic-data prototype with deterministic responses, a browser workbench, an offline job harness, and a separate collections laboratory. No bank, live model provider, payment service, or staffed handoff is connected.

[Quick start](#quick-start) · [Turn-based workflow](#the-turn-based-workflow) · [Architecture](#architecture) · [Operator guide](docs/RM_OPERATOR_GUIDE.md) · [Tests](TESTING.md)

## What you can explore

- **Review before publication.** Pending suggestions stay out of the customer view. The assigned RM can validate, make permitted block edits, reject, or approve them.
- **Explicit conversation memory.** Facts have provenance, confirmation, expiry, and supersession. A correction invalidates suggestions based on the old fact.
- **Server-owned turns.** A state machine decides which actions are allowed. The browser renders those permissions; it cannot advance the workflow by itself.
- **Retry and interruption handling.** Exact command receipts, version checks, and transactional writes prevent repeated submissions from creating duplicate publications. Stop and withdrawal have a separate safety path.
- **Grounded responses.** Versioned synthetic evidence and approved response blocks constrain the content. Missing card terms produce a no-match result rather than an invented offer.
- **Governed change.** Evaluation, independent release approval, pinned manifests, evidence revocation, and rollback are separate from response approval.
- **Collections diagnostics.** A separate event-driven lab tracks proposed/confirmed promises, reported/verified payments, holds, and funnel bottlenecks.
- **Offline job controls.** Fake text/ASR/TTS jobs exercise reservations, cancellation, recovery, and uncertain usage. Accounting uses synthetic units, not money.

## Quick start

Requires **Python 3.11+**. No Python packages, model API keys, frontend build, or database service are needed. Node.js is only needed for the JavaScript tests.

```sh
git clone https://github.com/PANKAJBHADRECHA/AegisRM.git
cd AegisRM

# Run the terminal demonstrations.
python3 demo.py
python3 collections_demo.py

# Open the interactive, local-only preview.
python3 scripts/run_demo.py
```

Open **[http://127.0.0.1:8080/rm](http://127.0.0.1:8080/rm)** for the turn-based workbench. The original conversation and collections labs are at **[http://127.0.0.1:8080/](http://127.0.0.1:8080/)**.

The preview launcher creates temporary development identities and opts into local auto-connect. It binds to loopback, keeps provider calls disabled, and stores fictional application state in `work/preview.sqlite3`. It prints no tokens. Credentials rotate on restart; the fictional dataset persists. Press **Ctrl+C** to stop. If the port is occupied, run `python3 scripts/run_demo.py --port 8081`.

Use fictional information only. Local auto-connect intentionally exposes demo customer/RM/operator identities to anyone who can reach that local preview; it is not deployment authentication. For manual token setup without auto-connect, see the [operator guide](docs/RM_OPERATOR_GUIDE.md).

## The turn-based workflow

Each exchange is a controlled transition, not an unrestricted prompt-history loop.

```mermaid
flowchart LR
    A[Consent] --> B[Opening disclosure]
    B --> C{Assigned RM approval}
    C --> D[Discover need]
    D --> E[Confirm explicit facts]
    E --> F[Prepare grounded suggestion]
    F --> G{Assigned RM review}
    G -->|Approve| H[Publish to fictional customer]
    G -->|Reject| R[Hold until a new customer turn]
    R --> D
    H --> I[Next turn or summary]
    I --> D
    I --> J[Close]
```

The server stages are `OPENING`, `DISCOVER`, `CONFIRM_NEED`, `EXPLAIN`, `AGREE_NEXT_STEP`, `HANDOFF`, and `CLOSED`. Consent gates activation; RM approval gates publication. Stop, withdrawal, and safety escalation interrupt the ordinary flow.

### Try one complete conversation

1. In `/rm`, connect as **Fictional customer** and start **Alex: fictional product learning**. Read the disclosure and give simulation consent.
2. Switch to **Assigned RM**, open the same session, and approve the opening suggestion. Product discussion cannot skip this opening approval.
3. Switch back to the customer and submit: `I'd like to understand a credit card, not apply.` Confirm the exact pending facts and discussion permission.
4. As RM, inspect the suggestion and evidence. The fixture has no card terms, so it returns **NO_MATCH**. Approve that bounded response.
5. As customer, submit: `Actually I meant savings. No card discussion.` Confirm the corrected need; review and approve the savings explanation as RM.
6. Request `summary then close`. Approve the summary and closure. The session ends without an application, transaction, or real transfer.

The workbench exposes **server-permitted actions**, confirmed and pending facts, suppressed topics, publication history, and review status. A bare “yes” does not silently confirm a fact. Changing a fact, assignment, consent, or evidence invalidates dependent work.

### A command is bound to a specific turn

```json
{
  "command_id": "customer-turn-001",
  "expected_version": 3,
  "text": "I'd like to understand a credit card, not apply."
}
```

The RM turn endpoint is `POST /v1/rm/sessions/{session_id}/turns`, authenticated as the owning customer. A matching command retry returns its stored receipt; reusing an identifier with different input is rejected. Ordinary stale writes return a conflict. After an uncertain response, **Retry exact command** preserves the original path, credentials, identifier, version, and serialized body.

After a browser reload, reconnect and inspect the authorized session history before issuing new commands: exact in-page request bodies are intentionally not persisted in browser storage. See the [operator guide](docs/RM_OPERATOR_GUIDE.md#6-reload-concurrent-actions-and-exact-retries) for recovery details.

## Architecture

```mermaid
flowchart TD
    UI[Customer and RM workbench] --> API[Authenticated conversation API]
    API --> WF[Workflow reducer and permitted actions]
    WF --> MEM[Confirmed facts and provenance]
    WF --> CAT[Versioned synthetic catalog]
    MEM --> REVIEW[Bounded draft and assigned RM review]
    CAT --> REVIEW
    REVIEW --> GATE[Revalidate state, evidence and approval]
    GATE --> PUB[Approved customer publication]
    API --> DB[(SQLite state, receipts and audit)]
    REVIEW --> DB
    PUB --> DB
    API --> JOBS[Optional offline jobs and reservations]
    API --> COLL[Separate collections event service]
```

The model/provider boundary is replaceable; conversation authority stays in deterministic server code. Drafts are tied to state, facts, assignment, release, and evidence. Approval rechecks those dependencies inside a transaction before publication. Offline job execution happens outside the database write lock, with result acceptance checked again afterward.

The collections service shares storage and audit infrastructure but has its own records and rules. RM conversations do not read collection tables or automatically turn conversational text into payment evidence.

Key implementation paths:

- [`conversation.py`](ai_rm/conversation.py), [`workflow.py`](ai_rm/workflow.py): commands, lifecycle, stages, and role-specific allowed actions.
- [`memory.py`](ai_rm/memory.py), [`catalog.py`](ai_rm/catalog.py), [`review.py`](ai_rm/review.py): fact provenance, evidence, bounded drafts, and approval bindings.
- [`jobs.py`](ai_rm/jobs.py), [`budgets.py`](ai_rm/budgets.py), [`worker.py`](ai_rm/worker.py): offline job lifecycle, reservations, uncertainty, and recovery.
- [`audio.py`](ai_rm/audio.py), [`drafting.py`](ai_rm/drafting.py), [`delivery.py`](ai_rm/delivery.py): reviewed synthetic transcripts, shadow proposals, and approval-bound playback authorization.
- [`collections.py`](ai_rm/collections.py): synthetic case events, promises, ledger evidence, suppression, and reports.
- [`server.py`](ai_rm/server.py), [`rm-client.js`](ai_rm/rm-client.js): HTTP boundary and exact-command browser transport.

See [ARCHITECTURE.md](ARCHITECTURE.md) for implementation boundaries and the [strict workflow design](docs/technical-design/rm-strict-conversation-workflows.md) for the detailed contracts.

## Collections laboratory

```sh
python3 collections_demo.py
```

The reproducible eight-case fixture follows this cumulative promise-to-pay path:

```text
8 allocated → 7 attempted → 5 connected → 5 verified
            → 4 promises proposed → 3 confirmed → 2 fully paid
```

It distinguishes a proposed promise from explicit confirmation, and a reported payment from a verified synthetic receipt. Holds and contact caps apply across a borrower's loans. The report surfaces coverage, reachability, confirmation, reconciliation, handoff acknowledgment, and matured-promise investigation points.

All outcomes and timings are constructed. Conditional denominators, future promise dates, partial payments, and direct payments are handled separately. These numbers are not a production recovery benchmark. See [COLLECTIONS_LAB.md](COLLECTIONS_LAB.md).

## Tests

```sh
python3 -m unittest discover -s tests -v
node --test tests/rm_client.test.js
```

The suites exercise ownership and assignment, consent, the stage/action matrix, fact correction and expiry, stale approvals, exact retry, concurrent interruption/publication, evidence revocation, restart recovery, offline reservation accounting, and collections reconciliation. Provider boundaries use offline fakes and mocks; the suite makes no paid model calls.

A [GitHub Actions template](docs/ci/github-actions.yml) covers Python 3.11 and 3.13. Copy it to `.github/workflows/tests.yml` using a GitHub identity with workflow permission to enable CI. Test output is the source of truth for current counts. [Testing guide](TESTING.md).

## Scope and limitations

AegisRM is a synthetic engineering prototype. Responses use deterministic approved fixtures; it does not claim generative model quality, financial suitability, regulatory compliance, or production readiness.

Live provider activation fails closed, including when a real-looking key is supplied. Fake ASR/TTS exercise review and cancellation contracts; they do not establish usable live speech. Fake budget units are not currency or verified vendor costs. Handoffs never contact a staffed queue, and ledger events never move money.

The local bearer-token scheme, illustrative English safety rules, SQLite storage, and hash-linked audit are development controls. Production identity, encryption and retention, multilingual evaluations, real provider and ledger adapters, independent security/model review, and operational ownership remain future work.

## Documentation

- [Operator guide and end-to-end walkthrough](docs/RM_OPERATOR_GUIDE.md)
- [Architecture and trust boundaries](ARCHITECTURE.md)
- [Testing and verification](TESTING.md)
- [Collections lab and metric definitions](COLLECTIONS_LAB.md)
- [Detailed design notes](docs/technical-design/rm-strict-conversation-workflows.md)
- [Contributing](CONTRIBUTING.md) · [Security policy](SECURITY.md)
