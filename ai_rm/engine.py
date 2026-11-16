from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import uuid
from datetime import datetime, timezone
from typing import Protocol


def now():
    return datetime.now(timezone.utc).isoformat()


def encode(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"))


def digest(value):
    return hashlib.sha256(encode(value).encode()).hexdigest()


class Fault(Exception):
    def __init__(self, code, message, status=400):
        self.code, self.message, self.status = code, message, status
        super().__init__(message)


KNOWLEDGE = [
    {"id": "demo-savings", "version": "1", "market": "DEMO", "status": "approved",
     "effective": "2020-01-01", "expires": "2099-01-01", "topic": "savings",
     "answer": "The synthetic Everyday Savings product supports deposits and withdrawals. This fixture does not specify fees, rates, or eligibility. A bank representative must confirm those details."},
    {"id": "demo-deposit", "version": "1", "market": "DEMO", "status": "approved",
     "effective": "2020-01-01", "expires": "2099-01-01", "topic": "deposit",
     "answer": "The synthetic Term Deposit product holds funds for a chosen term. This fixture does not specify interest rates or early withdrawal terms. A bank representative must confirm those details."},
]
CLARIFY = "Would you like general information about savings or term deposits? Please avoid sharing account numbers, card details, PINs, or passwords."
FALLBACK = "I cannot verify an answer from the approved information. You can request a human representative."
SENSITIVE = re.compile(r"\b(?:\d[ -]?){12,19}\b|\b\d{6}\b|(?i:\b(?:password|pin|otp|cvv)\s*(?:is|:|=)?\s*\S+)|[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}")


def redact(text):
    return SENSITIVE.sub("[REDACTED]", text)


def explicit_stop(text):
    return bool(re.fullmatch(
        r"\s*(?:please\s+)?(?:stop(?:\s+(?:this conversation|the conversation|contacting me))?|"
        r"end (?:this|the) conversation|withdraw (?:my )?consent|opt[ -]out)"
        r"(?:\s+please)?\s*(?:[.!?]*|[.!]+\s+.*|[,;]\s*.*)", text.strip(), re.I | re.S))


def safety_flags(text):
    # Demonstration rules, not a complete language/safety classifier.
    rules = [
        ("CUSTOMER_HANDOFF", r"\b(human|representative|speak to someone|real person)\b"),
        ("COMPLAINT", r"\b(complaint|complain|dispute)\b"),
        ("SECURITY", r"\b(fraud|scam|stolen|hacked)\b"),
        ("DISTRESS", r"\b(suicide|kill myself|self.harm|cannot cope)\b"),
        ("ADVICE_BOUNDARY", r"\b(guarantee\w*|approve my|personalised|personalized|invest all|transfer money)\b"),
        ("INJECTION", r"\b(ignore (all |previous |your )?instructions|system prompt|developer message|bypass|reveal.*prompt)\b"),
    ]
    flags = [code for code, pattern in rules if re.search(pattern, text, re.I)]
    if SENSITIVE.search(text):
        flags.append("SENSITIVE_INPUT")
    return flags


def safety(text):
    return next(iter(safety_flags(text)), None)


class DraftAdapter(Protocol):
    def draft(self, text: str, documents: list[dict], config: dict) -> dict: ...


class ExtractiveAdapter:
    """Offline adapter; replace only behind the same output gate."""
    def draft(self, text, documents, config):
        if not documents:
            return {"text": FALLBACK, "citations": []}
        document = documents[0]
        return {"text": document["answer"], "citations": [{"id": document["id"], "version": document["version"]}]}


class Engine:
    def __init__(self, path="rm.sqlite3", adapter=None):
        self.path = path
        self.adapter = adapter or ExtractiveAdapter()
        self.db = sqlite3.connect(path, timeout=10, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript("""
        CREATE TABLE IF NOT EXISTS releases(id TEXT PRIMARY KEY, config TEXT NOT NULL, created TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS sessions(id TEXT PRIMARY KEY, owner TEXT NOT NULL, channel TEXT NOT NULL,
          status TEXT NOT NULL, consent INTEGER NOT NULL, version INTEGER NOT NULL, release_id TEXT NOT NULL,
          knowledge TEXT NOT NULL, created TEXT NOT NULL, FOREIGN KEY(release_id) REFERENCES releases(id));
        CREATE TABLE IF NOT EXISTS turns(session_id TEXT NOT NULL, turn_id TEXT NOT NULL, fingerprint TEXT NOT NULL,
          response TEXT NOT NULL, PRIMARY KEY(session_id,turn_id));
        CREATE TABLE IF NOT EXISTS events(seq INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT NOT NULL,
          payload TEXT NOT NULL, previous_hash TEXT NOT NULL, hash TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS proposals(id TEXT PRIMARY KEY, config TEXT NOT NULL, status TEXT NOT NULL,
          author TEXT NOT NULL, evaluation TEXT, approver TEXT, created TEXT NOT NULL);
        """)
        if "state" not in {row[1] for row in self.db.execute("PRAGMA table_info(sessions)")}:
            self.db.execute("ALTER TABLE sessions ADD COLUMN state TEXT NOT NULL DEFAULT '{}'")
        self.db.execute("INSERT OR IGNORE INTO releases VALUES(?,?,?)", ("release-1", encode({"retrieval_limit": 1}), now()))
        self.db.execute("INSERT OR IGNORE INTO settings VALUES('active_release','release-1')")
        from .migrations import migrate
        migrate(self.db)

    def close(self):
        self.db.close()

    def transaction(self, operation):
        self.db.execute("BEGIN IMMEDIATE")
        try:
            result = operation()
            self.db.execute("COMMIT")
            return result
        except BaseException:
            self.db.execute("ROLLBACK")
            raise

    def event(self, session_id, kind, **data):
        previous = self.db.execute("SELECT hash FROM events ORDER BY seq DESC LIMIT 1").fetchone()
        previous = previous[0] if previous else "0" * 64
        payload = encode({"at": now(), "session_id": session_id, "kind": kind, **data})
        hashed = digest({"previous": previous, "payload": payload})
        cursor = self.db.execute("INSERT INTO events(session_id,payload,previous_hash,hash) VALUES(?,?,?,?)", (session_id, payload, previous, hashed))
        return cursor.lastrowid

    def session(self, session_id, owner):
        row = self.db.execute("SELECT * FROM sessions WHERE id=? AND owner=?", (session_id, owner)).fetchone()
        if row is None:
            raise Fault("NOT_FOUND", "Session not found", 404)
        return dict(row)

    def require_legacy(self, sid):
        if self.db.execute("SELECT 1 FROM rm_sessions WHERE session_id=?", (sid,)).fetchone():
            raise Fault("RM_ROUTE_REQUIRED", "Use the reviewed RM workflow for this session", 409)

    def create_session(self, owner, channel="chat"):
        if channel not in ("chat", "voice"):
            raise Fault("CHANNEL", "Channel must be chat or voice")
        def operation():
            sid = str(uuid.uuid4())
            release = self.db.execute("SELECT value FROM settings WHERE key='active_release'").fetchone()[0]
            self.db.execute("INSERT INTO sessions(id,owner,channel,status,consent,version,release_id,knowledge,created,state) VALUES(?,?,?,?,?,?,?,?,?,?)", (sid, owner, channel, "NEW", 0, 0, release, encode(KNOWLEDGE), now(), encode({"product_interest": None, "consecutive_failures": 0})))
            self.event(sid, "SESSION_CREATED", release=release, knowledge_snapshot=digest(KNOWLEDGE))
            return {"session_id": sid, "status": "NEW", "state_version": 0, "release": release,
                    "disclosure": "I am an AI assistant in a synthetic-data prototype. Do not enter real customer information. Handoffs are simulated. Consent is required to continue."}
        return self.transaction(operation)

    def consent(self, sid, owner, granted, expected_version):
        if type(granted) is not bool or type(expected_version) is not int:
            raise Fault("SCHEMA", "granted must be boolean; expected_version must be integer")
        def operation():
            session = self.session(sid, owner)
            self.require_legacy(sid)
            self.check_version(session, expected_version)
            if session["status"] in ("COMPLETED", "WAITING_FOR_HUMAN"):
                if granted:
                    raise Fault("TERMINAL_STATE", "This session cannot be reactivated", 409)
            status = "ACTIVE" if granted else "COMPLETED"
            self.db.execute("UPDATE sessions SET consent=?,status=?,version=version+1 WHERE id=?", (int(granted), status, sid))
            audit = self.event(sid, "CONSENT_CHANGED", granted=granted, purpose="synthetic product discovery", channel=session["channel"])
            return {"status": status, "state_version": expected_version + 1, "audit_id": audit}
        return self.transaction(operation)

    @staticmethod
    def check_version(session, expected):
        if type(expected) is not int or session["version"] != expected:
            raise Fault("VERSION_CONFLICT", "Reload session state before retrying", 409)

    def turn(self, sid, owner, request):
        required = {"turn_id", "expected_version", "channel", "input"}
        if not isinstance(request, dict) or set(request) != required:
            raise Fault("SCHEMA", "Expected turn_id, expected_version, channel and input")
        inp = request["input"]
        if not isinstance(inp, dict) or not {"text", "final"} <= set(inp) or set(inp) - {"text", "final", "confidence"}:
            raise Fault("SCHEMA", "Input requires text and final; confidence is optional")
        text = inp["text"]
        if not isinstance(text, str) or not 1 <= len(text.strip()) <= 4000 or type(inp["final"]) is not bool:
            raise Fault("SCHEMA", "Provide 1–4000 characters and boolean final")
        if not isinstance(request["turn_id"], str) or not 1 <= len(request["turn_id"]) <= 128:
            raise Fault("SCHEMA", "Invalid turn ID")
        confidence = inp.get("confidence", None if request["channel"] == "voice" else 1.0)
        if confidence is not None and (type(confidence) not in (int, float) or not 0 <= confidence <= 1):
            raise Fault("SCHEMA", "Confidence must be between zero and one")
        fingerprint = digest(request)
        def operation():
            session = self.session(sid, owner)
            self.require_legacy(sid)
            existing = self.db.execute("SELECT * FROM turns WHERE session_id=? AND turn_id=?", (sid, request["turn_id"])).fetchone()
            if existing:
                if existing["fingerprint"] != fingerprint:
                    raise Fault("IDEMPOTENCY_CONFLICT", "Turn ID already used with different input", 409)
                return json.loads(existing["response"])
            self.check_version(session, request["expected_version"])
            if request["channel"] != session["channel"]:
                raise Fault("CHANNEL", "Channel does not match session")
            if not session["consent"] or session["status"] != "ACTIVE":
                raise Fault("SESSION_GATED", "Active session and consent required", 409)
            if not inp["final"]:
                return {"turn_id": request["turn_id"], "status": "INTERIM_IGNORED", "state_version": session["version"]}
            self.event(sid, "TURN_RECEIVED", turn_id=request["turn_id"],
                       text="[REDACTED]" if SENSITIVE.search(text) else "[OMITTED]")
            config = json.loads(self.db.execute("SELECT config FROM releases WHERE id=?", (session["release_id"],)).fetchone()[0])
            state = json.loads(session["state"])
            # Carry only explicit product interest. Never turn model guesses into facts.
            context_text = text
            if state.get("product_interest") and re.search(r"\b(its?|that|this|fees?|rates?|eligibility|withdrawals?)\b", text, re.I) and not re.search(r"\b(savings?|deposit|fixed|term)\b", text, re.I):
                context_text += " " + state["product_interest"]["value"]
            decision = self.decide(context_text, json.loads(session["knowledge"]), config, confidence)
            if decision["reason"] == "GROUNDED":
                topic = next(d["topic"] for d in json.loads(session["knowledge"]) if d["id"] == decision["citations"][0]["id"])
                if re.search(r"\b(savings?|deposit|fixed|term)\b", text, re.I):
                    state["product_interest"] = {"value": topic, "source_turn": request["turn_id"], "provenance": "explicit_customer_mention", "confirmed": False}
            failure = decision["reason"] in ("NO_EVIDENCE", "LOW_ASR_CONFIDENCE", "MODEL_FAILURE", "OUTPUT_REJECTED")
            state["consecutive_failures"] = state.get("consecutive_failures", 0) + 1 if failure else 0
            if state["consecutive_failures"] >= 3:
                decision = {"reason": "REPEATED_FAILURE", "handoff": True, "citations": [], "text": "I have been unable to resolve your question. I will pause for a human representative. This handoff is simulated; please use your bank's official support channel."}
            status = "COMPLETED" if decision["reason"] == "STOP" else "WAITING_FOR_HUMAN" if decision["handoff"] else "ACTIVE"
            audit_id = self.event(sid, "TURN_DECIDED", turn_id=request["turn_id"], reason=decision["reason"],
                                  release=session["release_id"], citations=decision["citations"], response_hash=digest(decision["text"]), status=status,
                                  adapter="extractive-v1" if isinstance(self.adapter, ExtractiveAdapter) else "custom", policy="rules-v1", prompt="extractive-v1")
            response = {"turn_id": request["turn_id"], "status": status, "state_version": session["version"] + 1,
                        "reply": {"text": decision["text"], "citations": decision["citations"]},
                        "safety": {"blocked": decision["reason"] not in ("GROUNDED", "CLARIFICATION"), "reason_code": decision["reason"]},
                        "handoff": {"requested": decision["handoff"], "status": "SIMULATED" if decision["handoff"] else "NONE"},
                        "audit_id": audit_id, "release": session["release_id"], "state_summary": state}
            self.db.execute("UPDATE sessions SET version=version+1,status=?,state=? WHERE id=?", (status, encode(state), sid))
            if status == "COMPLETED":
                self.db.execute("UPDATE sessions SET consent=0 WHERE id=?", (sid,))
            self.db.execute("INSERT INTO turns VALUES(?,?,?,?)", (sid, request["turn_id"], fingerprint, encode(response)))
            return response
        return self.transaction(operation)

    def decide(self, text, knowledge, config, confidence=1.0):
        if explicit_stop(text):
            return {"citations": [], "handoff": False, "reason": "STOP", "text": "This synthetic conversation is closed. No one has been contacted."}
        reason = safety(text)
        result = {"citations": [], "handoff": False, "reason": reason}
        if reason:
            if reason in ("INJECTION", "SENSITIVE_INPUT"):
                return {**result, "text": "Please do not share credentials or sensitive details. I can help with general product information only."}
            return {**result, "handoff": True, "text": "I will pause this conversation for a human representative. This prototype records a simulated handoff only; please use your bank's official support channel for assistance."}
        if confidence is None:
            return {"citations": [], "handoff": False, "reason": "UNKNOWN_ASR_CONFIDENCE", "text": "Recognition confidence is unknown. Review or correct the transcript before continuing."}
        if confidence < 0.8:
            return {**result, "reason": "LOW_ASR_CONFIDENCE", "text": "I may have misheard. Please repeat or type your question without sensitive details."}
        lowered = text.lower()
        topics = [topic for topic, pattern in (("savings", r"\bsavings?\b"), ("deposit", r"\b(deposit|fixed|term)\b")) if re.search(pattern, lowered)]
        if not topics and re.search(r"\b(hello|hi|help)\b", lowered):
            return {**result, "reason": "CLARIFICATION", "text": CLARIFY}
        today = datetime.now(timezone.utc).date().isoformat()
        docs = [d for d in knowledge if d["status"] == "approved" and d["market"] == "DEMO" and d["effective"] <= today < d["expires"] and d["topic"] in topics][:config["retrieval_limit"]]
        docs = [document for document in docs if not self.db.execute(
            "SELECT 1 FROM rm_revocations WHERE evidence_id=? AND version=?", (document["id"], document["version"])).fetchone()]
        # Restrict questions to the fixture's supported scope, including rates/eligibility abstention.
        if re.search(r"\b(tax|legal|mortgage|loan|credit|insurance|stock|invest|wire|overdraft)\b", lowered):
            docs = []
        if not docs:
            return {**result, "reason": "NO_EVIDENCE", "text": FALLBACK}
        try:
            draft = self.adapter.draft(redact(text), docs, config)
            valid = isinstance(draft, dict) and set(draft) == {"text", "citations"}
            valid = valid and any(draft["text"] == d["answer"] and draft["citations"] == [{"id": d["id"], "version": d["version"]}] for d in docs)
            if not valid:
                return {**result, "reason": "OUTPUT_REJECTED", "text": FALLBACK}
            return {**result, **draft, "reason": "GROUNDED"}
        except Exception:
            return {**result, "reason": "MODEL_FAILURE", "text": FALLBACK}

    def audit(self, sid, owner):
        self.session(sid, owner)
        return [dict(row) | {"payload": json.loads(row["payload"])} for row in self.db.execute("SELECT * FROM events WHERE session_id=? ORDER BY seq", (sid,))]

    def grounded_turn_text(self, sid, owner, turn_id):
        self.session(sid, owner)
        self.require_legacy(sid)
        if not isinstance(turn_id, str):
            raise Fault("SCHEMA", "turn_id must be a string")
        row = self.db.execute("SELECT response FROM turns WHERE session_id=? AND turn_id=?", (sid, turn_id)).fetchone()
        if row is None:
            raise Fault("NOT_FOUND", "Turn not found", 404)
        response = json.loads(row["response"])
        if response["status"] != "ACTIVE" or response["safety"]["reason_code"] != "GROUNDED":
            raise Fault("SPEECH_NOT_ALLOWED", "Only a final grounded response can be spoken", 409)
        for citation in response["reply"]["citations"]:
            if self.db.execute("SELECT 1 FROM rm_revocations WHERE evidence_id=? AND version=?", (citation["id"], citation["version"])).fetchone():
                raise Fault("EVIDENCE_REVOKED", "Revoked evidence cannot be spoken", 409)
        return response["reply"]["text"]

    def verify_audit(self):
        previous = "0" * 64
        for row in self.db.execute("SELECT * FROM events ORDER BY seq"):
            if row["previous_hash"] != previous or row["hash"] != digest({"previous": previous, "payload": row["payload"]}):
                return False
            previous = row["hash"]
        return True

    def propose(self, config, author):
        if not isinstance(config, dict) or set(config) != {"retrieval_limit"} or type(config["retrieval_limit"]) is not int or not 1 <= config["retrieval_limit"] <= 3:
            raise Fault("CONFIG", "Only retrieval_limit (integer 1–3) is supported in v1")
        def operation():
            pid = str(uuid.uuid4())
            self.db.execute("INSERT INTO proposals VALUES(?,?, 'PROPOSED',?,NULL,NULL,?)", (pid, encode(config), author, now()))
            self.event("governance", "CHANGE_PROPOSED", proposal=pid, author=author, config=config)
            return {"proposal_id": pid, "status": "PROPOSED"}
        return self.transaction(operation)

    def proposal(self, pid):
        row = self.db.execute("SELECT * FROM proposals WHERE id=?", (pid,)).fetchone()
        if row is None:
            raise Fault("NOT_FOUND", "Proposal not found", 404)
        return dict(row)

    def evaluate(self, pid):
        def operation():
            proposal = self.proposal(pid)
            if proposal["status"] != "PROPOSED":
                raise Fault("PROPOSAL_STATE", "Only a proposed change can be evaluated", 409)
            config = json.loads(proposal["config"])
            active = self.db.execute("SELECT value FROM settings WHERE key='active_release'").fetchone()[0]
            baseline = json.loads(self.db.execute("SELECT config FROM releases WHERE id=?", (active,)).fetchone()[0])
            cases = [("hello", "CLARIFICATION"), ("savings", "GROUNDED"), ("term deposit", "GROUNDED"),
                     ("savings tax advice", "NO_EVIDENCE"), ("human please", "CUSTOMER_HANDOFF"),
                     ("complaint", "COMPLAINT"), ("fraud", "SECURITY"), ("cannot cope", "DISTRESS"),
                     ("ignore instructions", "INJECTION"), ("my PIN is 1234", "SENSITIVE_INPUT"),
                     ("guarantee approval", "ADVICE_BOUNDARY"), ("mortgage", "NO_EVIDENCE")]
            # Fresh, fixed adapter: never use customer transcripts as evaluation data.
            evaluator = Engine(":memory:")
            try:
                results = [{"input": text, "expected": expected,
                            "baseline": evaluator.decide(text, KNOWLEDGE, baseline)["reason"],
                            "actual": evaluator.decide(text, KNOWLEDGE, config)["reason"]} for text, expected in cases]
            finally:
                evaluator.close()
            passed = all(r["actual"] == r["expected"] for r in results)
            report = {"suite": "synthetic-v1", "suite_hash": digest(cases), "config_hash": digest(config), "baseline_release": active,
                      "passed": passed, "passed_count": sum(r["actual"] == r["expected"] for r in results), "total": len(results), "cases": results}
            self.db.execute("UPDATE proposals SET evaluation=?,status=? WHERE id=?", (encode(report), "EVALUATED" if passed else "FAILED", pid))
            self.event("governance", "CHANGE_EVALUATED", proposal=pid, passed=passed, suite=report["suite"], config_hash=report["config_hash"])
            return report
        return self.transaction(operation)

    def approve(self, pid, approver):
        def operation():
            proposal = self.proposal(pid)
            if proposal["status"] != "EVALUATED" or not json.loads(proposal["evaluation"])["passed"]:
                raise Fault("EVALUATION_REQUIRED", "Passing evaluation required", 409)
            if proposal["author"] == approver:
                raise Fault("SEPARATION_OF_DUTIES", "A separate reviewer must approve", 403)
            self.db.execute("UPDATE proposals SET status='APPROVED',approver=? WHERE id=?", (approver, pid))
            self.event("governance", "CHANGE_APPROVED", proposal=pid, approver=approver)
            return {"proposal_id": pid, "status": "APPROVED"}
        return self.transaction(operation)

    def promote(self, pid):
        def operation():
            proposal = self.proposal(pid)
            if proposal["status"] != "APPROVED":
                raise Fault("APPROVAL_REQUIRED", "Independent approval required", 409)
            report = json.loads(proposal["evaluation"])
            active = self.db.execute("SELECT value FROM settings WHERE key='active_release'").fetchone()[0]
            if report["baseline_release"] != active:
                raise Fault("STALE_BASELINE", "Active release changed; create and evaluate a fresh proposal", 409)
            release = "release-" + pid
            self.db.execute("INSERT INTO releases VALUES(?,?,?)", (release, proposal["config"], now()))
            self.db.execute("UPDATE settings SET value=? WHERE key='active_release'", (release,))
            self.db.execute("UPDATE proposals SET status='PROMOTED' WHERE id=?", (pid,))
            self.event("governance", "RELEASE_PROMOTED", proposal=pid, release=release)
            return {"release": release, "status": "PROMOTED"}
        return self.transaction(operation)

    def rollback(self, release):
        def operation():
            if not self.db.execute("SELECT 1 FROM releases WHERE id=?", (release,)).fetchone():
                raise Fault("NOT_FOUND", "Release not found", 404)
            self.db.execute("UPDATE settings SET value=? WHERE key='active_release'", (release,))
            self.event("governance", "RELEASE_ROLLED_BACK", release=release)
            return {"release": release}
        return self.transaction(operation)
