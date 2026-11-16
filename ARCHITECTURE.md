# Architecture

AegisRM is a local, synthetic-data prototype for supervised financial conversations. It is implemented as a modular Python service with SQLite and a buildless browser workbench. The conversation, collections and offline-job domains share infrastructure while retaining separate authority rules.

## Conversation authority

The server owns lifecycle, stage, assignment, consent and version. The browser reads a role-filtered projection, including `allowed_events`, and renders those permissions. A forced or stale client request is still checked by the backend.

The stages are `OPENING`, `DISCOVER`, `CONFIRM_NEED`, `EXPLAIN`, `AGREE_NEXT_STEP`, `HANDOFF`, and `CLOSED`. Session status is distinct: `NEW`, `ACTIVE`, `WAITING_FOR_HUMAN`, or `COMPLETED`.

The opening disclosure must be approved by the assigned RM before a product transition. Facts are collected as pending observations and require exact-value confirmation. Changes, corrections, expiry, reassignment, stop, withdrawal and evidence revocation invalidate dependent drafts or results. Stop/withdrawal use a safety interrupt path and do not wait for the normal turn to finish.

## One turn, one durable command receipt

1. Authenticate the actor and authorize ownership or assignment.
2. Check the command identifier and exact request fingerprint. Return a stored receipt for a matching retry; reject conflicting reuse.
3. Check the expected state version and permitted action. Safety interrupts have explicit handling for stale versions.
4. Apply deterministic policy and workflow rules, expire stale memory and invalidate dependent work.
5. Create only an approved-block suggestion bound to the current state, facts, assignment, release and evidence.
6. Commit state, history, audit and command receipt in the transaction.
7. Return a server projection. A new suggestion remains invisible to the customer until RM approval.

The RM review transaction revalidates the complete binding before publication. An old approval cannot authorize modified text or a new state. A reject does not publish or automatically advance the conversation. A model or browser cannot confer authority.

## Data and modules

- `engine.py`: SQLite transactions, legacy conversation API, response validation and hash-linked events.
- `migrations.py`: additive schema migrations for RM state and offline jobs.
- `conversation.py`, `workflow.py`: role-filtered projections, durable commands, lifecycle and stage permissions.
- `memory.py`: fact provenance, explicit confirmation, supersession and expiry.
- `catalog.py`, `review.py`: immutable synthetic fixture manifests, evidence revocation, bounded response validation and assigned-RM approval.
- `jobs.py`, `budgets.py`, `worker.py`: fake job reservations, leases, uncertainty, recovery and shared accounting limits.
- `drafting.py`, `audio.py`, `delivery.py`: shadow mediator proposals, reviewed synthetic transcripts and publication-bound playback authorization.
- `operations.py`: scoped job, budget and operator-control API routes.
- `collections.py`: separate borrower/loan events, promises, receipt reconciliation, holds and portfolio reports.
- `server.py`: local HTTP boundary, role credentials, capabilities and static assets.
- `rm-client.js`, `rm.js`: browser transport, exact-command retries, role switching and server-state presentation.

The approved synthetic content has versioned sources and effective dates. Missing fees, rates, eligibility or card terms remain unknown. Validation permits current approved blocks and required disclosures; it does not certify arbitrary generated claims.

## Collections boundary

Collection state is shared across simulated channels for each borrower/loan. Contact caps and suppression span the borrower's loans within the local operator scope. Explicit PTP confirmation is separate from a proposal. Claimed payment is separate from a deduplicated synthetic-ledger receipt.

The RM conversation service does not query collection tables or infer settlement from a transcript. The collections report exposes cumulative denominators, matured promises, verified amounts and descriptive investigation points. Supplied synthetic timings are not measured telephony latency.

See [COLLECTIONS_LAB.md](COLLECTIONS_LAB.md).

## Offline jobs and accounting

Fake execution runs outside the SQLite write lock. Reservation, claim, cancellation and result acceptance use short transactions. Fake text, ASR and TTS share a reservation model; a missing or unknown usage outcome remains held rather than being treated as zero cost. Recoverable work is explicitly processed by the offline worker; it is not automatically sent to a provider.

A consent or state change can invalidate a result while leaving uncertain accounting exposure held. Reconciliation records fake usage but does not resurrect or publish the old result. A kill switch and circuit breaker restrict further offline work.

These units are synthetic microcredits, not currency. Live activation fails closed with either `PLACEHOLDER_KEY` or `LIVE_NOT_READY`. An API key does not enable a live provider. Fake audio validates review/delivery contracts; it is not real speech functionality.

## Browser and local preview

The workbench is served by the same loopback HTTP service as the API. Credentials remain in page memory. Tab storage holds selected session IDs and a generic interrupted-command warning, never tokens, request bodies or transcript text.

Within a page, an uncertain command preserves its original serialized body and credential for an explicit retry. Reload discards that body; the user must reconnect and inspect server history. This is intentionally different from durable server-side receipts.

The optional local preview feature exposes temporary customer, RM and operator development identities for auto-connect. It is off by default in the server and explicitly enabled by `scripts/run_demo.py` for a local fictional-data preview. Author, reviewer and release identities are not returned. No public hosting configuration is provided.

## Audit, privacy and limitations

Events are hash linked and access scoped. New input audit records minimize raw text; older datasets are not retroactively rewritten. Hash linking is not an externally anchored immutable log. The application does not encrypt SQLite files or implement a production retention/deletion program. Role tokens are development identities, not enterprise or customer verification.

The English rule set and deterministic fixtures establish specific testable behavior, not comprehensive safety, fairness or compliance. There is no production bank, lender, ledger, telephony, live model or staffed support integration.

## Extension path

Before any real customer or paid-provider use: define the authorized use case and policy owners; integrate identity and encrypted storage/retention; publish approved real knowledge; add audited provider/ledger adapters through the existing authority boundaries; validate multilingual and adversarial behavior; connect acknowledged human operations; and independently review monitoring, emergency suppression, privacy and release controls.

Detailed design proposals, including future work, are retained in [docs/technical-design](docs/technical-design/). They are not claims of completed production capabilities.
