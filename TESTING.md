# Testing and verification

The application is exercised with synthetic fixtures and offline provider boundaries. No real customer data, paid model calls, bank transactions or external handoffs are needed.

## Run the suite

From the repository root, with Python 3.11+ and Node.js available:

```sh
python3 -m unittest discover -s tests -v
node --test tests/rm_client.test.js
node --check ai_rm/rm.js
node --check ai_rm/rm-client.js
```

The Python suite invokes the browser transport checks when Node is available; the standalone Node command also makes those results easy to inspect. A missing Node executable is reported as a skip in the relevant Python check. The optional [GitHub Actions template](docs/ci/github-actions.yml) runs both runtimes explicitly once installed with workflow permission.

Baseline verification on 27 November 2026: **144 Python tests passed; 8 JavaScript transport tests passed** on the exported workbench source. Current command output is authoritative; these are historical counts, not a guarantee about a later revision.

## What the tests cover

- Role, owner and assigned-RM access boundaries.
- Opening-disclosure approval and the server's stage/action matrix.
- Explicit fact confirmation, correction, expiry, provenance and topic suppression.
- Approved-block validation, pending-text isolation and stale publication prevention.
- Duplicate command/approval handling, version conflicts and exact browser retries.
- Stop/withdrawal interruption, approval races and invalidated playback/results.
- Pinned manifests, evidence revocation and independent release approval.
- Additive migrations, restarts and whole-database recovery.
- Offline reservations, fake accounting, cancellation, unknown usage and reconciliation.
- Collections contact gates, promises, partial payments, receipt deduplication and reports.
- Preview-connect opt-in behavior and response/header contracts.

Useful focused runs:

```sh
python3 -m unittest discover -s tests -p 'test_rm_workflow.py' -v
python3 -m unittest discover -s tests -p 'test_rm_review.py' -v
python3 -m unittest discover -s tests -p 'test_rm_jobs.py' -v
python3 -m unittest discover -s tests -p 'test_collections.py' -v
```

## Terminal demonstrations

```sh
python3 demo.py
python3 collections_demo.py
```

`demo.py` uses in-memory state and demonstrates legacy consent, a cited response, simulated handoff, synthetic evaluation, release approval/promotion and audit verification. Its 12-case evaluator is separate from the regression suite.

`collections_demo.py` injects a fixed clock and deliberately constructed eight-case outcomes. Expect `8 → 7 → 5 → 5 → 4 → 3 → 2` on its cumulative PTP path, with two of three matured promises met on time. These are fixtures, not real recovery measurements. `--output work/collections-report.json` saves an optional local report.

## Browser acceptance

```sh
python3 scripts/run_demo.py
```

Open `/rm` and follow the [operator walkthrough](docs/RM_OPERATOR_GUIDE.md#4-first-walkthrough-alex). Check both roles: the customer must not see pending suggestion text; the assigned RM must approve the opening and each published response. Confirm facts explicitly, correct the topic, inspect suppression, request a summary, then close. Check stop/withdrawal, version conflicts, reconnect and uncertain-command recovery separately.

Structural HTML/JS tests do not establish browser usability or accessibility. Real speech, interruption quality, multilingual performance and paid-provider behavior are not verified by the offline suite. Browser screenshots illustrate synthetic state only.

The collections lab uses current time when run normally, so contact attempts can be correctly refused outside the synthetic contact window. Its deterministic demo injects a clock rather than bypassing that gate.

## Recovery and data handling

Use a fresh synthetic database for independent datasets. Back up the entire SQLite database before upgrading or recovery work; capture WAL state consistently using SQLite's backup facilities or stop the service first. Do not delete tables or reservations as routine troubleshooting. A timed-out fake job may still have an uncertain reservation; recovery and operator reconciliation must preserve that distinction.

Do not use recordings, credentials or real customer information as test fixtures. Keep runtime databases, logs, local configuration and captured media outside version control. See [SECURITY.md](SECURITY.md).
