"""Run a synthetic conversation and governed release locally; no external calls."""
import json
from ai_rm.engine import Engine


def run():
    engine = Engine(":memory:")
    session = engine.create_session("synthetic-customer")
    sid = session["session_id"]
    print(json.dumps(session, indent=2))
    engine.consent(sid, "synthetic-customer", True, 0)
    for index, text in enumerate(("Tell me about savings", "I want a human representative"), 1):
        response = engine.turn(sid, "synthetic-customer", {"turn_id": f"turn-{index}", "expected_version": index,
            "channel": "chat", "input": {"text": text, "final": True}})
        print(json.dumps(response, indent=2))
    pid = engine.propose({"retrieval_limit": 2}, "synthetic-author")["proposal_id"]
    report = engine.evaluate(pid)
    print(f"Offline synthetic evaluation: {report['passed_count']}/{report['total']}")
    engine.approve(pid, "synthetic-reviewer")
    print(json.dumps(engine.promote(pid), indent=2))
    print("Audit chain verified:", engine.verify_audit())
    engine.close()


if __name__ == "__main__":
    run()
