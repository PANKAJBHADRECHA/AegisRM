# Collections journey and bottleneck laboratory

This increment extends AegisRM with structured synthetic collection events. It is an independent learning implementation informed by public product research, not Riverline code or a replica of its private system.

## Run

The local interface can also exercise the collections API. Start it from the repository root after setting the four documented development tokens plus a distinct `RM_OPERATOR_TOKEN`, then open `http://127.0.0.1:8080/`. The interface supports synthetic case creation, state and event-history inspection, event entry and the aggregate report. It never contacts a borrower or moves money.

```sh
python3 collections_demo.py
python3 -m unittest discover -s tests -v
```

The reproducible fixture uses an injected clock (16–19 November 2026), eight synthetic loans and 25 accepted events. It exposes this cumulative PTP-path funnel:

`8 allocated → 7 attempted → 5 connected → 5 identity-verified → 4 proposed → 3 confirmed → 2 fully paid`

Two of three matured promises are met on time. Synthetic verified recovery is ₹2,000 of ₹8,000 allocated. These outcomes were deliberately constructed to demonstrate diagnostics. They are not Riverline performance, production results or expected recovery. Durations are supplied fixture values, not stopwatch measurements of real provider calls.

The report flags coverage, reachability, unconfirmed promises, reconciliation, handoff acknowledgment and missed matured promises. Findings can overlap and are investigation prompts, not explanations of causation. Small samples are labeled. Direct payments outside the cumulative promise path are reported separately.

## Operator API

Keep the four existing development role tokens described in README.md and optionally add a distinct operator token **before starting/restarting the server**:

```sh
export RM_OPERATOR_TOKEN="$(python3 -c 'import secrets; print(secrets.token_hex(32))')"
```

The new token is optional, so old run commands still work. Without it, collection operations have no authenticated operator. Customer, author, reviewer and release tokens cannot call collection routes. One local operator identity owns its case portfolio; this is not enterprise tenant/IAM integration.

- `POST /v1/collections/cases`: create a synthetic case.
- `GET /v1/collections/cases/{id}`: read its shared journey state.
- `POST /v1/collections/cases/{id}/events`: ingest one structured event transactionally.
- `GET /v1/collections/report`: aggregate only the current operator's cases/events.

Create request:

```json
{
  "synthetic": true,
  "borrower_ref": "syn-borrower-one",
  "loan_ref": "syn-loan-one",
  "balance_minor": 100000,
  "days_past_due": 30,
  "contact_permitted": true
}
```

Money is integer INR minor units: 100000 means ₹1,000. DPD is an allocation-time snapshot. The same borrower may have multiple loans; duplicate owner/borrower/loan combinations are rejected. Contact caps/holds span that borrower's loans. Financial promises and balances remain loan-specific.

Event envelope:

```json
{
  "event_id": "syn-event-one",
  "expected_version": 0,
  "kind": "contact_attempt",
  "channel": "voice",
  "data": {"outcome": "connected"}
}
```

Each accepted event increments version. Replaying the identical envelope for the same case returns its stored result; changing input or case with the same operator/event ID conflicts. Cross-channel writers use the same version. Rejected actions do not advance journey state; minimised reason-code diagnostics are recorded after rollback. No arbitrary timestamp or transcript is accepted. Production adapters must authenticate the event source; the local operator token can simulate events and is not a cryptographic verification of identity or payment.

## Supported events

1. `contact_attempt`: `{"outcome":"connected"}`, `no_answer`, or `carrier_rejected`. Records a simulated attempt; it never dials or sends a message. All channels share the synthetic window/cap.
2. `identity_verified`: `{}`. Requires a connected interaction and an open case. Simulation only; production verification needs channel/session binding and expiry.
3. `ptp_proposed`: `{"amount_minor":50000,"due_date":"2026-11-20"}`. Requires identity, a positive amount within balance and an ISO date from server-local today through 90 days ahead. Use a current date when running later. Stored with event/channel provenance.
4. `ptp_confirmed`: `{"proposal_event_id":"syn-proposal-id","explicit_confirmation":true}`. Requires the current proposal. Any supported channel may explicitly confirm; channel alone never makes a promise confirmed.
5. `hardship`, `dispute`, `wrong_person`, `opt_out`, `human_requested`, `payment_reported`: `{}`. Place a hold and create a simulated handoff. The first unresolved hold reason remains. Opt-out removes the local synthetic contact permission. Holds do not clear automatically.
6. `handoff_acknowledged`: `{}`. Marks the pending simulated handoff acknowledged. It does not resolve the case or reopen outreach.
7. `payment_verified`: `{"amount_minor":50000,"ledger_reference":"syn-receipt-one","source":"synthetic_ledger"}`. The operator simulates a trusted ledger event. Applies a partial/full receipt once; full settlement marks the case paid. Reported-paid alone never changes balance. No money movement occurs.
8. `turn_observed`: `{"asr_ms":350,"policy_ms":8,"retrieval_ms":24,"model_ms":1900,"validation_ms":12,"tts_ms":260}`. Integer milliseconds, 0–600000 per stage. This accepts supplied observations; no real model/audio tracing is wired up.

For a PTP sequence, use a new event ID and the returned case version at every step: connected → identity verified → proposal → explicit confirmation. Do not write a proposal from a vague utterance or infer a confirmation from channel/voice tone.

## Contact policy and safety boundary

Policy `synthetic-collections-v1` uses Asia/Kolkata time, 09:00 inclusive to 18:00 exclusive, three accepted attempts per borrower in the rolling prior 24 hours, and a 15-minute simulated handoff acknowledgment SLO. These are demonstration settings, not approved legal/bank policy. There is no timer, retry campaign, collection call, contact list or number rotation.

The system suppresses contact for unpermitted outreach, a borrower-level unresolved hold, a paid loan, an excluded time or the contact cap. A paid loan's safety hold still protects sibling loans. There is currently no authorized hold-resolution/correction endpoint: add a separately approved staff workflow rather than editing the database to resume contact.

Promises cannot be silently overwritten or downgraded. Actual corrections, cancellations and disputes require a future auditable revision workflow. Holds may still be raised after confirmation. A proposal does not establish a binding agreement or confer settlement authority.

## Measurement definitions

- Funnel: unique cases intersected cumulatively with each prior milestone, not numbers of calls or messages. Each row includes its denominator and loss count. It is a descriptive PTP-path funnel, not a time-to-event causal model.
- Recovery: total verified payment amounts divided by originally allocated balances, within the current operator's synthetic portfolio.
- Matured promise: confirmed due date strictly before the report's local date. No early classification of today's or future promises as broken.
- Kept on time: verified payment amounts after confirmation and no later than due date meet the promised amount. A fulfilled partial promise need not pay the whole loan.
- Reconciliation finding: a reported-payment case still has an outstanding balance. A partial verified payment does not clear the remaining discrepancy.
- Latency: nearest-rank p50/p95 per supplied stage; pipeline p95 is calculated from the sums of individual observations, not the sum of stage p95s. Queueing, overlapped streaming and transport are outside the total. `largest_stage_p95` is descriptive, not proof of the cause of end-to-end tail latency.
- Denials: deduplicated by operator/case/event/reason code; only valid envelopes reaching the action path are recorded. General HTTP schema/auth failures are not part of this metric.
- Evidence: aggregate demonstration metadata. It is not a GRC certification, a complete controls catalog, an Arcbase integration or proof that the whole audit chain is externally immutable. `audit_chain_valid` is checked by the standalone demo; the API report does not claim global integrity for another operator's events.

## Next interfaces

Connect the existing conversation controller to a proposed-event schema, then have deterministic authority gates validate source evidence before applying events. Add authentic bank identity and signed ledger/telephony adapters, a staffed handoff outbox, borrower-requested callback scheduling, verification expiry, contact preferences, payment reversal/correction, emergency suppression, real provider tracing and a synthetic adversarial evaluation harness. Keep the current governed release approvals; this report does not automatically change prompts or collections policy.

Background reading and attribution: [REFERENCES.md](docs/REFERENCES.md).
