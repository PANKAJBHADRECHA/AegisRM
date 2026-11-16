import json

from .engine import Fault, KNOWLEDGE, digest, encode, now


BLOCKS = {
    "opening": "What would you like help understanding?",
    "confirm": "Please confirm or correct the pending need, and give permission before we discuss general product information.",
    "clarify": "Please state one learning topic: savings, term deposits, or credit cards. You can decline or stop at any time.",
    "decline": "I will not offer that topic again in this session. You may request a different topic or ask to close.",
    "summary": "This was a fictional learning conversation, not advice, an application or an eligibility decision.",
    "close": "This synthetic conversation is closed. No application, payment or real handoff has occurred.",
    "disclosure": "Synthetic learning only. This is not a personalized recommendation or a promise of approval.",
}
EVIDENCE = {document["id"]: dict(document) for document in KNOWLEDGE}
EVIDENCE["demo-card-no-terms"] = {
    "id": "demo-card-no-terms", "version": "1", "market": "DEMO", "status": "approved",
    "effective": "2020-01-01", "expires": "2099-01-01", "topic": "card",
    "answer": "No suitable approved credit card can be identified from this training fixture. Card fees, APR, rewards and eligibility terms are unspecified, not zero or guaranteed. No card is recommended.",
}
MANIFEST = {"policy": "rm-policy-v1", "catalog": "rm-catalog-v1", "templates": "rm-templates-v1",
            "gate": "rm-blocks-v1", "adapter": "deterministic-v1", "prompt": None, "model": None,
            "pricing": None, "market": "DEMO", "evidence": EVIDENCE, "blocks": BLOCKS,
            "content_hash": digest({"evidence": EVIDENCE, "blocks": BLOCKS})}
BASE_RELEASE = "rm-fixtures-v1"


class Catalog:
    def __init__(self, engine, clock):
        self.engine, self.db, self.clock = engine, engine.db, clock

    def seed(self):
        self.db.execute("INSERT OR IGNORE INTO rm_releases VALUES(?,?,'PROMOTED',?,NULL,NULL,?)",
                        (BASE_RELEASE, encode(MANIFEST), "synthetic-fixture-baseline", now()))
        self.db.execute("INSERT OR IGNORE INTO settings VALUES('rm_active_release',?)", (BASE_RELEASE,))
        self.db.execute("INSERT OR IGNORE INTO settings VALUES('rm_release_generation','0')")

    def baseline(self):
        release = self.db.execute("SELECT value FROM settings WHERE key='rm_active_release'").fetchone()[0]
        generation = int(self.db.execute("SELECT value FROM settings WHERE key='rm_release_generation'").fetchone()[0])
        return {"release": release, "generation": generation, "manifest_hash": digest(self.manifest(release))}

    def validate_evaluation(self, release):
        evaluation = json.loads(release["evaluation"] or "{}")
        if evaluation.get("baseline") != self.baseline():
            raise Fault("STALE_BASELINE", "Active baseline changed or was not recorded; create and evaluate a fresh proposal", 409)
        if evaluation.get("passed") is not True or evaluation.get("manifest_hash") != digest(MANIFEST) or json.loads(release["manifest"]) != MANIFEST:
            raise Fault("EVALUATION_REQUIRED", "Validated fixture manifest required", 409)

    def activate(self, release):
        self.db.execute("UPDATE settings SET value=? WHERE key='rm_active_release'", (release,))
        self.db.execute("UPDATE settings SET value=CAST(value AS INTEGER)+1 WHERE key='rm_release_generation'")

    def manifest(self, release):
        row = self.db.execute("SELECT manifest FROM rm_releases WHERE id=? AND status='PROMOTED'", (release,)).fetchone()
        if row is None:
            raise Fault("RELEASE_UNAVAILABLE", "Approved synthetic release is unavailable", 409)
        manifest = json.loads(row[0])
        if manifest != MANIFEST:
            raise Fault("RELEASE_UNAVAILABLE", "Synthetic manifest does not match the validated fixture", 409)
        return manifest

    def evidence(self, release, evidence_id):
        document = self.manifest(release)["evidence"].get(evidence_id)
        today = self.clock().date().isoformat()
        if not document or document["status"] != "approved" or document["market"] != "DEMO" or not document["effective"] <= today < document["expires"]:
            raise Fault("EVIDENCE_UNAVAILABLE", "Approved effective evidence required", 409)
        if self.db.execute("SELECT 1 FROM rm_revocations WHERE evidence_id=? AND version=?", (evidence_id, document["version"])).fetchone():
            raise Fault("EVIDENCE_REVOKED", "Evidence has been revoked, including for pinned sessions", 409)
        return document

    def revoke(self, evidence_id, version, actor):
        if evidence_id not in EVIDENCE or version != EVIDENCE[evidence_id]["version"]:
            raise Fault("SCHEMA", "Unknown synthetic evidence/version")
        self.db.execute("INSERT OR IGNORE INTO rm_revocations VALUES(?,?,?,?)", (evidence_id, version, actor, self.clock().isoformat()))
        rows = self.db.execute("SELECT id,envelope FROM rm_drafts WHERE status IN ('PENDING_REVIEW','APPROVED')").fetchall()
        for row in rows:
            if any(item["id"] == evidence_id and item["version"] == version for item in json.loads(row["envelope"])["citations"]):
                self.db.execute("UPDATE rm_drafts SET status='STALE' WHERE id=?", (row["id"],))
        self.engine.event("rm-governance", "RM_EVIDENCE_REVOKED", evidence_id=evidence_id, version=version, actor=actor)


def render(block_ids, documents):
    return "\n\n".join(BLOCKS[block] if block in BLOCKS else documents[block]["answer"] for block in block_ids)
