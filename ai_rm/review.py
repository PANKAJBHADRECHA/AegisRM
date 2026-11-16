from datetime import timedelta
import json
import uuid

from .catalog import render
from .engine import Fault, digest, encode


STAGES = {"OPENING", "DISCOVER", "CONFIRM_NEED", "EXPLAIN", "AGREE_NEXT_STEP", "HANDOFF", "CLOSED"}


class Review:
    def __init__(self, service):
        self.service = service
        self.db, self.clock = service.db, service.clock

    def binding(self, session, envelope):
        return {"state_version": session["version"], "facts_hash": self.service.memory.fingerprint(session["id"]),
                "assignment_version": session["assignment_version"], "assigned_rm": session["assigned_rm"],
                "release": session["rm_release"], "manifest_hash": digest(self.service.catalog.manifest(session["rm_release"])),
                "state_hash": digest({key: session[key] for key in ("stage", "status", "consent", "suppressed", "open_question", "last_command")}),
                "input_hash": digest(session["last_command"]), "text_hash": digest(envelope["text"]),
                "evidence_hash": digest([self.service.catalog.evidence(session["rm_release"], item["id"]) for item in envelope["citations"]])}

    def candidate(self, session):
        sid = session["id"]
        stage = session["stage"]
        if stage not in STAGES:
            raise Fault("STAGE", "Unsupported stage", 409)
        if session["status"] != "ACTIVE" or not session["consent"]:
            return None
        confirmed = self.service.memory.confirmed(sid)
        topic = confirmed.get("topic", {}).get("value")
        ready = {"topic", "purpose", "discussion_permission"} <= set(confirmed) and topic not in json.loads(session["suppressed"])
        citations, documents, rationale = [], {}, []
        outcome = "CLARIFICATION"
        if stage == "OPENING":
            blocks, next_stage = ["opening", "disclosure"], "DISCOVER"
        elif session["open_question"] == "closure":
            blocks, next_stage, outcome = ["close", "disclosure"], "CLOSED", "CLOSURE"
        elif session["open_question"] in ("summary", "summary_then_close"):
            blocks, next_stage, outcome = ["summary", "disclosure"], "AGREE_NEXT_STEP", "SUMMARY"
        elif session["open_question"] == "decline":
            blocks, next_stage = ["decline", "disclosure"], "DISCOVER"
        elif ready and stage in ("CONFIRM_NEED", "EXPLAIN"):
            evidence_id = {"savings": "demo-savings", "deposit": "demo-deposit", "card": "demo-card-no-terms"}[topic]
            document = self.service.catalog.evidence(session["rm_release"], evidence_id)
            documents[evidence_id] = document
            citations = [{"id": evidence_id, "version": document["version"]}]
            rationale = [confirmed[key]["id"] for key in ("topic", "purpose", "discussion_permission")]
            blocks, next_stage = [evidence_id, "disclosure"], "EXPLAIN"
            outcome = "NO_MATCH" if topic == "card" else "EXPLANATION"
        elif stage == "CONFIRM_NEED":
            blocks, next_stage = ["confirm", "disclosure"], "CONFIRM_NEED"
        else:
            blocks, next_stage = ["clarify", "disclosure"], "DISCOVER"
        return {"blocks": blocks, "text": render(blocks, documents), "citations": citations,
                "rationale_fact_ids": rationale, "next_stage": next_stage, "outcome": outcome,
                "uncertainty": "Product terms absent from fixtures remain unknown.", "review_required": True}

    def validate(self, session, envelope):
        expected = self.candidate(session)
        if not expected or not isinstance(envelope, dict) or set(envelope) != set(expected):
            raise Fault("OUTPUT_REJECTED", "An exact approved-block envelope is required", 409)
        blocks = envelope["blocks"]
        if not isinstance(blocks, list) or any(not isinstance(block, str) for block in blocks) or sorted(blocks) != sorted(expected["blocks"]):
            raise Fault("OUTPUT_REJECTED", "Only the current approved blocks may be edited", 409)
        documents = {item["id"]: self.service.catalog.evidence(session["rm_release"], item["id"]) for item in expected["citations"]}
        expected["blocks"] = blocks
        expected["text"] = render(blocks, documents)
        if encode(envelope) != encode(expected):
            raise Fault("OUTPUT_REJECTED", "Text, evidence, disclosures, facts and transition must match the approved blocks", 409)
        return envelope

    def create(self, session):
        try:
            envelope = self.candidate(session)
        except Fault as error:
            if error.code in ("EVIDENCE_REVOKED", "EVIDENCE_UNAVAILABLE", "RELEASE_UNAVAILABLE"):
                return None
            raise
        if envelope is None:
            return None
        self.validate(session, envelope)
        draft_id = str(uuid.uuid4())
        at = self.clock()
        self.db.execute("INSERT INTO rm_drafts VALUES(?,?,'PENDING_REVIEW',?,?,?,?,NULL,NULL)",
                        (draft_id, session["id"], encode(envelope), encode(self.binding(session, envelope)), at.isoformat(), (at + timedelta(minutes=15)).isoformat()))
        return draft_id

    def fresh(self, session, draft):
        if draft["status"] != "PENDING_REVIEW" or draft["expires"] <= self.clock().isoformat():
            return False
        try:
            envelope = json.loads(draft["envelope"])
            self.validate(session, envelope)
            return json.loads(draft["binding"]) == self.binding(session, envelope)
        except Fault:
            return False

    def invalidate(self, sid):
        self.db.execute("UPDATE rm_drafts SET status='STALE' WHERE session_id=? AND status IN ('PENDING_REVIEW','APPROVED')", (sid,))

    def refresh(self, session):
        for row in self.db.execute("SELECT * FROM rm_drafts WHERE session_id=? AND status='PENDING_REVIEW'", (session["id"],)).fetchall():
            if not self.fresh(session, dict(row)):
                self.db.execute("UPDATE rm_drafts SET status='STALE' WHERE id=?", (row["id"],))
