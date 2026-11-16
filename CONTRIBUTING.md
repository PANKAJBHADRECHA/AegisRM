# Contributing

AegisRM is a synthetic reference prototype. Contributions should preserve the explicit authority boundaries and make behavior easier to verify.

## Before changing a workflow

Read [the architecture](ARCHITECTURE.md) and run the [test suite](TESTING.md). Keep changes focused; describe the concrete problem, resulting behavior and validation in the pull request.

Preserve these invariants:

- The server decides permitted transitions; browser or model output cannot grant authority.
- Consent and opening approval precede product discussion.
- Pending facts and drafts never become customer-approved facts or published responses implicitly.
- State, assignment, consent or evidence changes invalidate dependent approvals/results.
- Retrying a command preserves its identity and body; stale writes do not auto-resubmit.
- Stop and withdrawal can interrupt ordinary work.
- Reported payment does not settle a balance; only a deduplicated synthetic receipt does.
- Unknown usage remains unknown. Synthetic budget units are never presented as money.

## Validation

```sh
python3 -m unittest discover -s tests -v
node --test tests/rm_client.test.js
node --check ai_rm/rm.js
node --check ai_rm/rm-client.js
git diff --check
```

Add regression coverage for new failure modes and update the relevant documentation. Use temporary databases and synthetic records. Do not introduce live provider calls, real recordings, credentials, personal data or unrestricted action tools into tests or examples.

For UI changes, check the customer/RM views, disabled states, exact retries, keyboard access and narrow layouts. Record what you actually checked; do not equate structural tests with browser acceptance.

Report sensitive issues privately as described in [SECURITY.md](SECURITY.md).
