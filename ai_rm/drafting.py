import json
import re

from .engine import Fault, digest, encode, safety, explicit_stop
from .memory import VALUES


SCHEMA = "rm-mediator-proposal-v1"
INTENTS = {"CLARIFY", "EXPLICIT_NEED", "CORRECTION", "DECLINE", "SUMMARY", "CLOSURE", "NO_MATCH", "EXPLANATION", "SAFETY_PAUSE"}
FLAGS = {"CUSTOMER_HANDOFF", "COMPLAINT", "SECURITY", "DISTRESS", "ADVICE_BOUNDARY", "INJECTION", "SENSITIVE_INPUT"}
UNCERTAINTIES = {"MISSING_TERMS", "AMBIGUOUS_INPUT", "NO_APPROVED_EVIDENCE"}


def rejected():
    raise Fault("PROPOSAL_REJECTED", "Mediator proposal failed the bounded evidence/provenance contract", 409)


def fields(value, names):
    if not isinstance(value, dict) or set(value) != set(names):
        rejected()


def unique(values, limit):
    if not isinstance(values, list) or len(values) > limit or len({encode(value) for value in values}) != len(values):
        rejected()


def parse(raw):
    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                rejected()
            result[key] = value
        return result
    if not isinstance(raw, str) or len(raw.encode()) > 8192:
        rejected()
    try:
        return json.loads(raw, object_pairs_hook=pairs, parse_constant=lambda _: rejected())
    except (ValueError, RecursionError):
        rejected()


def context(service, sid, input_id, text):
    if not isinstance(input_id, str) or not 1 <= len(input_id) <= 128 or not isinstance(text, str) or not 1 <= len(text) <= 4000 or safety(text) or explicit_stop(text):
        rejected()
    session = service.raw(sid)
    source = service.db.execute("SELECT * FROM rm_inputs WHERE session_id=? ORDER BY version DESC LIMIT 1", (sid,)).fetchone()
    if source is None or source["command_id"] != input_id or source["text_hash"] != digest(text):
        rejected()
    envelope = service.review.candidate(session)
    if envelope is None:
        rejected()
    runtime = service.db.execute("SELECT * FROM rm_runtime WHERE session_id=?", (sid,)).fetchone()
    confirmed = service.memory.confirmed(sid)
    binding = {"session_id": sid, "input_id": input_id, "input_hash": digest(text),
               "facts_hash": service.memory.fingerprint(sid), "manifest_hash": digest(service.catalog.manifest(session["rm_release"])),
               "release_id": session["rm_release"], "state_version": session["version"],
               "assignment_version": session["assignment_version"], "consent_generation": runtime["consent_generation"]}
    spans = []
    for key, values in VALUES.items():
        for value in values:
            for match in re.finditer(r"\b" + re.escape(value) + r"\b", text, re.I):
                spans.append({"key": key, "value": value, "source_input_id": input_id,
                              "source_span": {"start": match.start(), "end": match.end()}})
    return {"binding": binding, "envelope": envelope, "spans": spans[:24],
            "facts": [{"id": fact["id"], "key": fact["key"]} for fact in confirmed.values()],
            "replaceable": [{"id": fact["id"], "key": fact["key"]} for fact in service.memory.facts(sid) if fact["status"] in ("PENDING", "CONFIRMED")]}


def proposal(context):
    envelope = context["envelope"]
    return {"schema_version": SCHEMA, "binding": context["binding"],
            "intent": envelope["outcome"] if envelope["outcome"] != "CLARIFICATION" else "CLARIFY",
            "proposed_next_stage": envelope["next_stage"], "observations": [],
            "rationale_fact_ids": envelope["rationale_fact_ids"], "evidence_refs": envelope["citations"],
            "response": {"mode": "EXACT_BLOCKS", "blocks": envelope["blocks"], "text": envelope["text"], "outcome": envelope["outcome"]},
            "uncertainties": ["MISSING_TERMS"] if envelope["outcome"] == "NO_MATCH" else [], "safety_flags": [], "review_required": True}


def validate(raw, context):
    result = parse(raw)
    expected = proposal(context)
    fields(result, expected)
    if result["schema_version"] != SCHEMA or encode(result["binding"]) != encode(expected["binding"]) or result["review_required"] is not True:
        rejected()
    if not isinstance(result["intent"], str) or result["intent"] not in INTENTS or result["proposed_next_stage"] != expected["proposed_next_stage"]:
        rejected()
    for key, limit in (("observations", 3), ("rationale_fact_ids", 8), ("evidence_refs", 3), ("uncertainties", 4), ("safety_flags", 7)):
        unique(result[key], limit)
    if any(not isinstance(value, str) or value not in UNCERTAINTIES for value in result["uncertainties"]) or any(not isinstance(value, str) or value not in FLAGS for value in result["safety_flags"]):
        rejected()
    if result["safety_flags"] or result["intent"] == "SAFETY_PAUSE":
        rejected()
    if encode(result["rationale_fact_ids"]) != encode(expected["rationale_fact_ids"]) or encode(result["evidence_refs"]) != encode(expected["evidence_refs"]):
        rejected()
    fields(result["response"], expected["response"])
    if encode(result["response"]) != encode(expected["response"]) or len(result["response"]["text"]) > 2000:
        rejected()
    for observation in result["observations"]:
        fields(observation, ("key", "value", "source_input_id", "source_span", "replaces_fact_id"))
        fields(observation["source_span"], ("start", "end"))
        if any(type(value) is not int for value in observation["source_span"].values()):
            rejected()
        source = {key: value for key, value in observation.items() if key != "replaces_fact_id"}
        if source not in context["spans"]:
            rejected()
        if observation["replaces_fact_id"] is not None and {"id": observation["replaces_fact_id"], "key": observation["key"]} not in context["replaceable"]:
            rejected()
    return result
