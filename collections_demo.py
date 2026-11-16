"""Reproducible synthetic bottlenecks. Never dials, sends messages, or moves money."""
import argparse
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path

from ai_rm.engine import Engine
from ai_rm.collections import Collections


def run():
    engine = Engine(":memory:")
    clock = [datetime(2026, 11, 16, 5, 0, tzinfo=timezone.utc)]
    service = Collections(engine, lambda: clock[0])
    actor = "synthetic-operator"
    sequence = 0

    def event(cid, kind, data=None, channel="voice"):
        nonlocal sequence
        sequence += 1
        case = service.get(cid, actor)
        result = service.ingest(cid, actor, {"event_id": f"syn-event-{sequence}", "expected_version": case["version"],
                               "kind": kind, "channel": channel, "data": data or {}})
        return result

    for index in range(8):
        case = service.create(actor, {"synthetic": True, "borrower_ref": f"syn-borrower-{index}", "loan_ref": f"syn-loan-{index}",
                                      "balance_minor": 100000, "days_past_due": (index + 1) * 20, "contact_permitted": True})
        cid = case["id"]
        if index == 7:
            continue  # Allocated but never contacted: coverage gap.
        event(cid, "contact_attempt", {"outcome": "no_answer" if index < 2 else "connected"})
        if index < 2:
            continue
        event(cid, "identity_verified")
        if index == 6:
            event(cid, "payment_reported", channel="email")
            continue
        proposal = event(cid, "ptp_proposed", {"amount_minor": 100000, "due_date": "2026-11-17"}, channel="whatsapp")
        if index == 2:
            continue
        proposal_id = proposal["case"]["state"]["promise"]["proposal_event_id"]
        event(cid, "ptp_confirmed", {"proposal_event_id": proposal_id, "explicit_confirmation": True})
        event(cid, "turn_observed", {"asr_ms": 350, "policy_ms": 8, "retrieval_ms": 24,
                                    "model_ms": 1400 + index * 100, "validation_ms": 12, "tts_ms": 260})
        if index in (3, 4):
            event(cid, "payment_verified", {"amount_minor": 100000, "ledger_reference": f"syn-receipt-{index}", "source": "synthetic_ledger"})
    clock[0] += timedelta(days=3)
    report = service.report(actor)
    report["audit_chain_valid"] = engine.verify_audit()
    report["fixture"] = "collections-lab-v1; simulated clock and deliberately constructed outcomes"
    engine.close()
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", help="Optional JSON report file")
    args = parser.parse_args()
    report = run()
    if args.output:
        path = Path(args.output)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(report, indent=2) + "\n")
        print("Saved synthetic report:", path)
    else:
        print(json.dumps(report, indent=2))
