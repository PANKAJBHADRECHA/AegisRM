import json

from .catalog import render
from .engine import Fault, digest, encode


def publication_binding(service, sid, publication_id):
    session = service.raw(sid)
    if session["status"] != "ACTIVE" or not session["consent"]:
        raise Fault("SESSION_GATED", "Active consent is required for playback", 409)
    row = service.db.execute("""SELECT p.*,d.status AS draft_status,d.binding,d.expires FROM rm_publications p
      JOIN rm_drafts d ON p.draft_id=d.id WHERE p.id=? AND p.session_id=?""", (publication_id, sid)).fetchone()
    if row is None or row["draft_status"] != "APPROVED" or row["reviewer"] != session["assigned_rm"] or row["expires"] <= service.clock().isoformat():
        raise Fault("APPROVAL_REQUIRED", "A current named RM publication is required", 409)
    envelope, original = json.loads(row["envelope"]), json.loads(row["binding"])
    manifest = service.catalog.manifest(session["rm_release"])
    if original["release"] != session["rm_release"] or original["manifest_hash"] != digest(manifest) or original["assignment_version"] != session["assignment_version"]:
        raise Fault("STALE_PUBLICATION", "Publication dependencies changed", 409)
    if original["facts_hash"] != service.memory.fingerprint(sid) or row["state_version"] != session["version"]:
        raise Fault("STALE_PUBLICATION", "Publication is historical, not a fresh playback permission", 409)
    documents = {citation["id"]: service.catalog.evidence(session["rm_release"], citation["id"]) for citation in envelope["citations"]}
    if original["text_hash"] != row["text_hash"] or original["evidence_hash"] != digest([documents[item["id"]] for item in envelope["citations"]]):
        raise Fault("STALE_PUBLICATION", "Publication no longer matches its approval binding", 409)
    if any(document["version"] != citation["version"] for citation in envelope["citations"] for document in [documents[citation["id"]]]):
        raise Fault("STALE_PUBLICATION", "Publication evidence version changed", 409)
    if render(envelope["blocks"], documents) != row["text"] or digest(row["text"]) != row["text_hash"] or row["text"] != envelope["text"] or len(row["text"]) > 1000:
        raise Fault("OUTPUT_REJECTED", "Only exact approved publication text can be spoken", 409)
    confirmed = service.memory.confirmed(sid)
    if any(fact_id not in {fact["id"] for fact in confirmed.values()} for fact_id in envelope["rationale_fact_ids"]):
        raise Fault("STALE_PUBLICATION", "Publication facts are no longer current", 409)
    if confirmed.get("topic", {}).get("value") in json.loads(session["suppressed"]):
        raise Fault("OFFER_SUPPRESSED", "Publication topic is suppressed", 409)
    runtime = dict(service.db.execute("SELECT * FROM rm_runtime WHERE session_id=?", (sid,)).fetchone())
    return {"publication_id": publication_id, "text_hash": row["text_hash"], "version": session["version"],
            "runtime": runtime, "envelope_hash": digest(envelope), "original_binding": digest(original)}
