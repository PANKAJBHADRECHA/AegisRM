# RM workbench: setup and operator guide

## 1. What you can use now

The `/rm` page is a synthetic, deterministic relationship-manager workbench. Play the fictional customer, inspect explicit facts, switch to the assigned RM, review suggestions and approve a simulated response. No bank, real customer, model provider, payment or staffed handoff is connected by this workbench. Do not enter real names, account details, credentials or customer audio.

The original Conversation and Collections labs remain at `/`. Their credentials and workflows are separate from the RM page. The RM API remains the authority for roles, ownership, stage, consent, evidence, versions and publication; the UI cannot override its checks.

An offline backend exercises durable jobs and shared reservations with fake text/ASR/TTS results, and the `/rm` workbench now surfaces these controls through the authenticated RM/operator routes (job status/cancel, budget snapshot, transcript review/submit, playback authorization and operator provider-controls) in the **Offline jobs, audio & provider controls** panel. This is partial M4–M6 work, not completed provider milestones, browser acceptance or organizational approval. Deterministic RM testing still does not require a provider key.

## 2. Environment and launch

Use Python 3.11+ from the repository root. There are no third-party Python or frontend runtime dependencies. Node is optional for running JavaScript unit tests only.

The application reads exported environment variables with `os.environ`. It does **not** load `.env` files. A file named `.env` alone has no effect. If your deployment environment injects variables, use the exact names below; never paste their values into tracked documentation.

| Variable | Requirement / behavior |
|---|---|
| `RM_CUSTOMER_TOKEN` | Required at startup; owner of fictional sessions; launcher actor `local-customer`. |
| `RM_AUTHOR_TOKEN` | Required at startup; creates/evaluates release proposals; not an RM response approver. |
| `RM_REVIEWER_TOKEN` | Required at startup; independent release reviewer, not the assigned response RM. |
| `RM_RELEASE_TOKEN` | Required at startup; release promotion/rollback and authorized reassignment. |
| `RM_RM_TOKEN` | Optional to start the legacy server, required for this RM workflow; launcher actor `local-rm`. |
| `RM_OPERATOR_TOKEN` | Optional; enables access to Collections as `local-operator`. |
| `RM_ENABLE_LAB` | Set exactly `1` for RM API access; otherwise disabled. |
| `RM_DEFAULT_ASSIGNEE` | Optional; use `local-rm` with this launcher. Must match a configured RM actor. If omitted, first sorted configured RM actor is used. Invalid explicit value or no RM prevents session creation. |
| `RM_ENABLE_AUDIO` | Keep `0`. Legacy audio request validation remains, but the outbound adapter now rejects all live activation, even with this flag set to `1`. |
| `RM_ENABLE_TEXT` | Keep `0`. Reserved flag; text-provider execution is not implemented even if `1`. |
| `RM_ENABLE_PREVIEW_CONNECT` | Default off. Set to exactly `1` **only** for a local or cloud sandbox preview running on synthetic data, to let the RM workbench and legacy lab page fill in the local development identities. Off or any other value keeps today's behaviour (empty fields, no notice). |
| `OPENAI_API_KEY` | Not needed for the workbench or fake jobs. `.env.example` contains only `NONFUNCTIONAL_PLACEHOLDER_DO_NOT_USE`. Missing/placeholder keys produce `PLACEHOLDER_KEY` at a live activation boundary; other keys still produce `LIVE_NOT_READY`. Never put a real key in this example or browser inputs. |
| `RM_PROVIDER_MODE` | Defaults to `disabled`. Only `offline` permits the explicitly injected fake adapter in backend tests. Other values attempt live activation and are rejected. No network-enabled mode exists in this batch. |
| `RM_PROVIDER_KILL_SWITCH` | Defaults to `1`; anything except exactly `0` blocks new offline jobs and result acceptance. The database also has a persistent kill switch, initially on. Both must allow operation for fake dispatch. |

`RM_ENABLE_PREVIEW_CONNECT=1` exposes these ephemeral local sandbox tokens (customer, RM and operator, and no others) unauthenticated at `GET /v1/preview/identities` to anyone who can load the page. Those tokens are development identities, not production authentication. **Do not enable this for any deployment that holds real customer information.** The author, reviewer and release tokens are never returned, and no token is ever written to logs, headers or page HTML.

All configured role tokens must be distinct ASCII strings of at least 24 characters. These are local development identities, not production login or verified customer identity. There is no supported Claude/model/budget/currency/pricing environment configuration. Offline budgets are configured explicitly through the backend API described in section 9, not invented environment names. `.env.example` is a safe reference, not an automatically loaded configuration or a complete server setup; it contains no role credentials.

Generate credentials in a private shell, without shell tracing (`set -x`) or shared terminal recording:

```bash
export RM_CUSTOMER_TOKEN="$(python3 -c 'import secrets; print(secrets.token_hex(32))')"
export RM_AUTHOR_TOKEN="$(python3 -c 'import secrets; print(secrets.token_hex(32))')"
export RM_REVIEWER_TOKEN="$(python3 -c 'import secrets; print(secrets.token_hex(32))')"
export RM_RELEASE_TOKEN="$(python3 -c 'import secrets; print(secrets.token_hex(32))')"
export RM_RM_TOKEN="$(python3 -c 'import secrets; print(secrets.token_hex(32))')"
export RM_OPERATOR_TOKEN="$(python3 -c 'import secrets; print(secrets.token_hex(32))')"
export RM_ENABLE_LAB=1
export RM_DEFAULT_ASSIGNEE=local-rm
export RM_ENABLE_AUDIO=0
export RM_ENABLE_TEXT=0
python3 -m ai_rm.server --database work/rm.sqlite3 --port 8080
```

Run from your clone of the repository using your local Python executable. The RM workbench is at `http://127.0.0.1:8080/rm`, the original labs at `/`, and the health endpoint at `/health`. A loopback URL on another computer does not reach your machine. The server is for local development; do not expose its development identities as production authentication.

## 3. Token handling

The generation commands do not print secrets. Retain the shell or securely store credentials outside the repository if you need to restart with the same values. If you must copy a token for the local page, display only the customer or RM token in a private terminal using `printf '%s\n' "$RM_CUSTOMER_TOKEN"` or `printf '%s\n' "$RM_RM_TOKEN"`; this reveals it in terminal scrollback. Do not do this in shared logs/screenshots. Clear the clipboard after pasting and avoid screen sharing during setup. Never paste provider keys into token fields.

Tokens remain in page memory and password inputs, not localStorage/sessionStorage. Reload requires entering credentials again. Disconnect clears both token inputs and remembered session IDs. Closing the tab also discards page memory. Do not share a browser session containing credentials.

Generating new token values rotates authentication, but launcher actor names stay fixed: this does not create a new isolated customer identity in an existing database. Use a separate synthetic database for independent demo datasets. Do not delete an existing database as routine troubleshooting.

## 4. First walkthrough: Alex

1. Open `/rm`. Enter the customer token and RM token in their respective fields. Select **Fictional customer**, then **Connect / switch role**. The role selector also offers **Operator (offline controls)** for the provider/job panel (section 5.1).
2. Choose **Alex: fictional product learning** (`syn-learning-01`); start a synthetic session. Read the disclosure and give simulation consent.
3. Select **Assigned RM**, connect, and open the assigned session from the inbox. The opening suggestion is pending, not a customer message. **Approve in simulation** publishes it and advances to `DISCOVER`.
4. Switch back to the customer and reopen the same session. Submit `I'd like to understand a credit card, not apply.` Pending `topic` and `purpose` facts appear. Confirm each exact value, explicitly checking discussion permission when intended. An unchecked permission box removes existing discussion permission; it is not inferred.
5. Switch to RM. Inspect the current pending suggestion, evidence IDs/versions and limitations. Card terms are absent: the result is `NO_MATCH`, not a card recommendation. Approve it and inspect the separate approved customer messages.
6. As customer, submit `Actually I meant savings. No card discussion.` The old topic is superseded and card offers suppressed. Confirm the pending savings fact with discussion permission. As RM, review and approve the savings explanation.
7. As customer, submit `summary then close`. As RM, approve the summary and then the new closure draft. The session becomes `COMPLETED` / `CLOSED`, and customer/review actions are disabled.

Stop and withdrawal are immediate customer commands, not RM approval requests. They remain available while an ordinary request has an uncertain outcome. A simulated handoff never contacts staff. To run another journey, create a new session; closed sessions cannot reopen.

### 4.1 Permitted actions come from the server

The **Permitted actions** strip above the message box lists exactly the actions the server currently allows for the connected role. Those labels are derived from the session projection's `allowed_events`, which the reducer computes; the workbench does not hard-code them. A disallowed action is not shown as a button (for example, no **Give simulation consent** once the session is active), and the server rejects it if a client forces the request anyway. Generic customer input and safety interruptions may remain available during opening; product transitions require approval of the opening disclosure. Switching roles re-reads the projection, so the visible actions always match the current session and role.

## 5. Reviewing, correcting and inspecting

- The customer projection shows draft status only. Pending text, edit fields and review actions appear only in the assigned RM view. A different RM or owner receives `NOT_FOUND`; release reviewer credentials do not confer response approval.
- Facts show status, collection/expiry timestamps and expandable provenance/supersession links. **Create pending correction** does not confirm the replacement; use **Confirm exact value** afterwards. The current fact vocabulary is deliberately limited to card/savings/deposit, learning and granted discussion permission.
- **Reverse approved block order** is a supported bounded edit. Text edits must still match approved blocks exactly. New fees, promises, omitted disclosures or arbitrary paraphrases fail with `OUTPUT_REJECTED`. **Save edit** and **Validate edited suggestion** both persist a validated envelope and advance the version under the existing API; validation is not a preview-only operation.
- Unsaved edits cannot be silently approved. Save/validate first. **Reject** does not publish; a later customer command can create a new suggestion. **Approve in simulation** is the only response publication action.
- The inspector shows manifest/gate versions, assignment, confirmed needs, suppressed topics, command identifiers and review statuses. Successful commands report their audit identifier. The history contains event reasons rather than raw customer transcripts, matching the minimized backend storage.
- Customer messages shown in the transcript are approved historical publications. No pending RM text is presented as delivered. Live provider usage/pricing is **not implemented**. Offline fake-unit accounting is shown in the **Offline jobs, audio & provider controls** panel (section 5.1); it is labelled as fake microcredits and never represented as money or as zero-cost live usage.

### 5.1 Offline jobs, audio and provider controls

The **Offline jobs, audio & provider controls** card drives the offline backend that the previous batch added. It never makes a paid provider call.

- **Spending status (fake units).** Shows held and reported totals in fake microcredits for the selected session. `live_ready` is always false. These are synthetic accounting units, not currency.
- **Offline jobs.** Lists each job's kind, status, deadline, cancellation flag and fake-unit accounting. Queued or dispatching jobs offer **Cancel job**. Text jobs run only as shadow mediator proposals (a suggestion, never published); an RM can expand the shadow proposal.
- **Request synthetic speech (TTS).** An RM picks an already-approved published message and requests a TTS job. The request is refused if the message is not a current approved publication, and playback authorization is refused after stop or withdrawal. The output is a synthetic marker, not real speech.
- **Synthetic speech-to-text.** A customer consents to one synthetic clip, then the workbench uploads a tiny silent synthetic WAV (no microphone, no real audio). The upload is a real PCM-WAV validation of the offline path. After the operator runs the worker once, a transcript appears for **review and correction**; the customer must submit the exact reviewed text, which becomes a customer input rather than an auto-confirmed fact.
- **Provider controls (operator token).** The operator role sees paid-activation status (**BLOCKED**), the persistent kill switch, fake call/session/day limits and the `fake-` pricing version (immutable after the first reservation), a **Run offline worker once** action and an **uncertain-charge reconciliation** form (idempotent per amount/reference, never resurrects a result). A placeholder or missing key still fails with `PLACEHOLDER_KEY`; any other key fails with `LIVE_NOT_READY`.

The worker is only invoked by the **Run offline worker once** button or `python3 -m ai_rm.worker`. It processes offline fake jobs, honours recoverable queueing and cancellation, keeps uncertain charges held, and never auto-retries or dispatches a paid provider.

## 6. Reload, concurrent actions and exact retries

Only selected session IDs (per role) and a generic interrupted-command marker are stored in tab sessionStorage. Credentials, drafts, raw input, request bodies and transcript text are not persisted there. Re-enter credentials after reload; the UI restores the remembered session only if it is in the authenticated session list. If storage is unavailable, manually select from the inbox.

Every command binds a new ID to the original path, exact JSON body, expected version and credential. Network loss, timeout, malformed response or server 5xx leaves the command uncertain. The **Retry exact command** button reuses those exact bytes and original credentials; no automatic retries occur. Switching roles/credentials or issuing ordinary mutations is blocked until the uncertainty is resolved. Stop/withdrawal uses a separate safety executor and can interrupt an ordinary command. Its retry is separate too.

A 4xx rejection is displayed with its server code; the client reloads current session state rather than silently applying an edit to a new version. Revalidation after approval/stop/expiry is always server-owned. A recovered historical receipt triggers a fresh GET, never a fresh publication. Select **Reload session** after actions in another tab; there is no background polling.

Reloading during uncertainty loses the exact request body intentionally to avoid persisting raw input or credentials. A warning survives: reconnect and inspect session history and approved messages before issuing anything new. Do not recreate an approval or session blindly. Exact retry across a browser reload is not provided; exact retry within the current page is. Backend exact-retry storage remains durable.

## 7. Troubleshooting

| Symptom | Action |
|---|---|
| Startup token error | Set all four required roles, plus a distinct RM token for this workflow; use ASCII values at least 24 characters long. |
| `RM_DISABLED` | Export `RM_ENABLE_LAB=1` in the server environment and restart through the preview operator. |
| Cannot create session | Confirm `RM_RM_TOKEN` exists and `RM_DEFAULT_ASSIGNEE` is omitted or `local-rm`. Customers cannot choose arbitrary assignees. |
| `NOT_FOUND` / empty inbox | Check the selected role and token. Session ownership and assignment are enforced; this is not proof that the database lost the session. |
| `STALE_DRAFT` / version conflict | Reload; re-inspect the current facts, consent and draft. Do not reuse an approval for modified content. |
| `OUTPUT_REJECTED` | Restore approved wording/disclosures; an RM edit cannot bypass the output gate. |
| Browser cannot connect | Check cwd, exported environment, port and parent preview routing. No external network is needed for deterministic mode. |
| Health says voice enabled | This build reports `voice_enabled: false` because live adapters are blocked. An older running process may still report the prior configuration-only value; restart the service from the current checkout. Keep `RM_ENABLE_AUDIO=0`. |

## 8. Test and acceptance evidence

Run from the repository root:

```bash
python3 -m unittest discover -s tests -p 'test_rm_ui.py' -v
python3 -m unittest discover -s tests -p 'test_rm_api.py' -v
node --test tests/rm_client.test.js
python3 -m unittest discover -s tests -v
python3 demo.py
git diff --check
```

API tests use temporary local HTTP fixtures and mocked provider boundaries, not a persistent preview or live provider. `test_rm_ui.py` checks structural labels/references for the allowed-actions strip and the offline jobs/audio/provider panels, asserts no `innerHTML`/credential-persistence/live-provider endpoints in the script, and runs the JS lint plus the transport tests; it does not prove real browser usability. `test_rm_api.py` exercises the operations routes (`/provider-controls`, scoped jobs/budget, recording upload, transcript staging) through the real HTTP handler. If Node is missing, the Python JS test reports a skip rather than pretending coverage.

Browser acceptance still requires a separately recorded run:

- Complete Alex's full journey with both roles, no-match, correction, invalid edit, successful bounded edit, validation, approval, rejection, summary and closure.
- Confirm customer view contains only approved response text; wrong-owner/wrong-RM access is denied.
- Reload and reconnect with each role; verify restored authorized state and no persisted credentials. Switch sessions during delayed reads; stale responses must not overwrite the selected session.
- Exercise lost responses/exact retry, stop during an ordinary request, stale approval from another tab and no duplicate publication.
- Confirm the **Permitted actions** strip matches the server projection per role, and that the offline panel shows fake-unit accounting, blocks TTS until an approval exists and cancels playback after stop/withdrawal.
- Navigate all controls using keyboard, visible focus, labels and announced errors; inspect narrow-screen layout and zoom. HTML structure alone is not accessibility signoff.
- Recheck the original Conversation and Collections labs without enabling audio.

Record browser/version, viewport, cases, failures and screenshots in a separate verification report. This guide does not claim those browser checks have passed.

## 9. Live activation remains gated

The workbench itself makes no paid calls. Legacy Conversation and Collections remain available, but both outbound legacy OpenAI audio functions now fail closed **before any network call**. A real-looking key and `RM_ENABLE_AUDIO=1` cannot bypass this boundary. Health reports voice unavailable. This deliberately prevents the old audio path from bypassing the new offline-only controls. No OpenAI/Claude API implementation, current model capability or vendor pricing is asserted.

### Implemented offline controls

- Schema version 3 adds durable `rm_jobs`, `rm_reservations` and `rm_provider_controls` (version 2) plus `rm_runtime`, `rm_inputs`, `rm_recordings`, `rm_transcripts` and `rm_playbacks` (version 3), preserving existing RM and legacy tables. Migrations are additive and transactional; a failed migration rolls back with no partial schema. Back up the entire database before upgrading.
- `Jobs(service, FakeProvider(...))` is an explicitly injected offline service; the default `DisabledAdapter` cannot dispatch, and there is no automatic dispatcher or daemon. `Jobs.submit` authorizes the session owner for ASR or assigned RM for text/TTS and binds request ID, version, facts, evidence, consent and assignment. Matching retries reuse the original job/reservation; conflicting reuse is rejected. `ai_rm/operations.py` exposes scoped `GET/POST .../jobs`, `GET .../budget`, `GET .../commands/{id}` receipts and the operator `provider-controls` routes over the authenticated HTTP surface; `ai_rm/worker.py` runs a recoverable offline loop (`python3 -m ai_rm.worker --database work/rm.sqlite3 --once`).
- `Jobs.budgets.configure(call_limit, session_limit, day_limit, pricing_version)` accepts nonnegative integer **fake microcredits** (millionths of a synthetic accounting credit, not money). Limits default to zero. Each job supplies a positive maximum fake-unit reservation; there is no automatic vendor-price calculation. An explicit `fake-...` version is snapshotted with every reservation. Configuration becomes immutable after the first reservation. No currency conversion, live prices or billing claims are implied.
- Reservations and leases are atomic SQLite transactions. Text, ASR and TTS draw from the same per-call, per-session and shared UTC-day allowance. Outstanding holds from previous days still count against today's availability. One outstanding job per session and two dispatched/uncertain jobs globally are allowed. At most four attempts of each kind per session, 50 shared attempts per UTC day and 20 per identity/day are permitted. Cancelled attempts count too.
- Reservation/claim and result reconciliation use short transactions; fake execution happens outside the SQLite write lock. Deadlines are 20 seconds for text, 30 seconds for audio simulations. Late results are discarded; the backend cannot forcibly interrupt arbitrary injected Python code. No automatic retry or background dispatcher exists.
- Unknown usage, timeout or interrupted dispatch becomes `UNCERTAIN`, with the full reservation held. Stop, withdrawal, correction, reassignment and other session mutations cancel queued work and invalidate in-flight/results. Queued reservations can be released; already-dispatched uncertainty is never released merely because of cancellation, restart or midnight. Known charges are recorded even when output is discarded. An over-reservation usage report is recorded and turns on the persistent kill switch.
- `Jobs.set_kill(True)` persistently blocks work, cancels queued jobs and invalidates results while holding uncertain exposure. The environment switch independently blocks dispatch/acceptance but does not itself sweep queued rows. Three unknown/error results in 60 seconds open a persistent five-minute circuit breaker. `Jobs.set_kill(False)` only permits offline operation when the environment also permits it; it does not clear the breaker or enable live calls.
- Fake text results are shadow-only: exact approved-envelope validation, at most eight confirmed facts, three citations, 8,000 serialized context characters and 2,000 output text characters. They never create facts, RM drafts, approvals or customer messages. Revoked/changed dependencies hide cached results too. This is not the planned non-extractive model validator or a model-quality evaluation.
- The offline audio path (`ai_rm/audio.py`) validates an uploaded PCM WAV container (16-bit, one/two channels, 8/16/24/48 kHz, decoded duration ≤30 s) and produces a transcript staged for review. The customer can revise the text (bumping the revision) and must explicitly submit the exact reviewed text hash before it can influence the conversation; the submitted transcript is recorded as a versioned input, not an auto-confirmed fact. Fake ASR results carry `confidence: null` and `review_required: true`. Fake TTS requires an existing current named RM approval: `ai_rm/delivery.py` revalidates the publication's full envelope/evidence/facts/assignment binding, and playback authorization is refused after cancellation or closure. Rendered audio remains a synthetic simulation marker, not real speech.

### Offline recovery and verification

Configuration and reconciliation are operator-only routes (`POST /v1/rm/provider-controls/configure|kill|reconcile|run`, `GET /v1/rm/provider-controls`) requiring the `operator` role and `expected_version` zero; there is still no production authorization layer beyond local bearer identities. Run the focused offline tests with `python3 -m unittest discover -s tests -p test_rm_jobs.py -v`; they supply fake configuration explicitly and block network access.

After a simulated crash, call `Jobs.recover()`. Expired undispatched jobs release reservations. Expired dispatches become uncertain and are never redispatched; unexpired dispatched jobs remain held until their deadline. Use `Jobs.budgets.snapshot()` to distinguish held exposure from reported fake usage. Its `live_ready` is always false. Use `Jobs.reconcile(job_id, actual, receipt)` only after independently establishing the actual fake charge, including a confirmed zero charge, with a nonempty accounting reference. It is idempotent for the same amount/reference; a conflicting reconciliation fails. Reconciliation never delivers the old result. Do not clear tables, reset holds, or assume a timeout means no charge.

### Remaining live gates

M4 still needs independent gate review; the operations routes are now wired into the workbench UI. M5 still needs an approved provider adapter, an independently versioned non-extractive shadow validator, a challenge corpus, model evaluations and separate experiment approval; the current `rm-mediator-proposal-v1` path is deterministic and shadow-only. M6 still needs a real provider and recorded browser record-review-submit/interruption acceptance; the offline staging, duration validation, consent-generation binding, transcript review and stale-playback refusal exist and are reachable from the workbench, but no real provider is connected. The legacy engine's absent-confidence behavior is unchanged; it is not used by fake ASR and must be corrected before live voice.

Before any separately authorized paid experiment, verify the adapter/model against current official vendor documentation, obtain vendor/privacy/security approvals, configure approved currency/pricing and explicit money caps, and integrate every paid path with durable reservations, cancellation and billing reconciliation. Rehearse real adapter failure semantics with mocks before any permissioned live check. Adding a key is not authorization or readiness.

No vendor integration, stochastic quality, live voice, retention/deletion rehearsal, production access controls, organizational signoff or M7 completion is claimed. Real customer use remains prohibited. Back up the entire SQLite database before upgrades; preserve legacy/collections data and existing setup files. See [TESTING](../TESTING.md) for implemented backup/recovery boundaries and [build plan](../ARCHITECTURE.md) for remaining gates.

## 10. Verification

See [TESTING.md](../TESTING.md) for current commands and recorded baseline results. Automated structural checks do not establish a complete browser, accessibility, real-audio or production acceptance result.
