from .engine import Fault


ACTIVE_STAGES = {"DISCOVER", "CONFIRM_NEED", "EXPLAIN", "AGREE_NEXT_STEP"}
# Stages that permit an explicit product transition (need, decline, correction,
# summary/closure). OPENING is deliberately excluded so the disclosure cannot be
# silently skipped; ambiguous or unsafe input still holds without advancing.
PRODUCT_STAGES = ACTIVE_STAGES


def allowed_events(session, role):
    if role == "customer":
        events = ["stop", "withdraw"]
        if session["status"] == "NEW":
            return events + ["consent"]
        if session["status"] != "ACTIVE" or not session["consent"]:
            return events
        events += ["safety", "turn"]
        if session["stage"] in ACTIVE_STAGES:
            events += ["correct", "recording_consent", "transcript_submit"]
        if session["stage"] == "CONFIRM_NEED":
            events += ["confirm"]
        return events
    if role == "rm" and session["status"] == "ACTIVE" and session["consent"]:
        return ["approve", "edit", "validate", "reject", "shadow", "speech"]
    return []


def require_event(session, role, event):
    if event not in allowed_events(session, role):
        raise Fault("STAGE_EVENT", "This event is not allowed at the current conversation stage", 409)


def require_product_stage(session):
    # An explicit product transition may only move an established conversation;
    # before the opening disclosure is approved it is rejected, never skipped.
    if session["stage"] not in PRODUCT_STAGES:
        raise Fault("STAGE_EVENT", "This event is not allowed at the current conversation stage", 409)


def invalidate_media(db, sid):
    db.execute("UPDATE rm_recordings SET status='CANCELLED' WHERE session_id=? AND status IN ('CONSENTED','UPLOADED')", (sid,))
    db.execute("UPDATE rm_transcripts SET status='STALE',text=NULL WHERE session_id=? AND status='PENDING_REVIEW'", (sid,))
    db.execute("UPDATE rm_playbacks SET status='CANCELLED' WHERE session_id=? AND status IN ('AUTHORIZED','STARTED')", (sid,))
