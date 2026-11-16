import json
import re

from .audio import Audio
from .drafting import context
from .engine import Fault
from .jobs import Jobs
from .providers import FakeProvider
from .worker import run_once


class Operations:
    def __init__(self, service):
        self.service, self.db = service, service.db
        self.jobs = Jobs(service, FakeProvider())
        self.audio = Audio(service, self.jobs)

    def job_view(self, job_id, actor, role, sid):
        self.service.authorize(self.service.raw(sid), actor, role)
        job = self.jobs.get(job_id)
        if job["session_id"] != sid:
            raise Fault("NOT_FOUND", "Scoped job not found", 404)
        result = {key: job[key] for key in ("id", "kind", "status", "created", "deadline", "cancelled")}
        reservation = self.db.execute("SELECT held,spent,unit,pricing_version FROM rm_reservations WHERE job_id=?", (job_id,)).fetchone()
        result["accounting"] = dict(reservation)
        result["live_ready"] = False
        if role == "rm" and job["kind"] == "text" and job["result"]:
            result["shadow_proposal"] = json.loads(job["result"])
        transcript = self.db.execute("SELECT id FROM rm_transcripts WHERE job_id=?", (job_id,)).fetchone()
        if transcript:
            result["transcript_id"] = transcript["id"]
        return result

    def receipt(self, sid, actor, command_id):
        row = self.db.execute("SELECT response FROM rm_commands WHERE actor=? AND command_id=?", (actor, command_id)).fetchone()
        if row is None:
            return {"command_id": command_id, "status": "NOT_OBSERVED", "safe_to_recreate": False}
        result = json.loads(row["response"])
        if result.get("session_id") != sid:
            raise Fault("NOT_FOUND", "Command receipt not found", 404)
        keys = ("command_id", "session_id", "state_version", "job_id", "recording_id", "transcript_id", "playback_id", "input_id", "revision", "status", "audit_id")
        return {"receipt": {key: result[key] for key in keys if key in result}, "historical": True, "safe_to_recreate": False}

    def control(self, action, actor, role, body):
        self.service.role(role, "operator")
        extra = {"configure": {"call_limit", "session_limit", "day_limit", "pricing_version"},
                 "kill": {"enabled"}, "reconcile": {"job_id", "actual", "receipt"}, "run": set()}[action]
        self.service.fields(body, extra)
        if body["expected_version"] != 0:
            raise Fault("SCHEMA", "Operator commands use expected_version zero and a unique command ID")
        def execute():
            fingerprint, cached = self.service.cached(actor, "provider-controls/" + action, body)
            if cached is not None:
                return cached
            if action == "configure":
                self.jobs.budgets.configure(*(body[key] for key in ("call_limit", "session_limit", "day_limit", "pricing_version")))
            elif action == "kill":
                self.jobs.set_kill(body["enabled"])
                if body["enabled"]:
                    from .workflow import invalidate_media
                    for row in self.db.execute("SELECT session_id FROM rm_sessions").fetchall():
                        invalidate_media(self.db, row["session_id"])
            elif action == "reconcile":
                self.jobs.reconcile(body["job_id"], body["actual"], body["receipt"])
            audit = self.service.engine.event("provider-controls", "RM_OPERATOR_CONTROL", actor=actor, action=action, command_id=body["command_id"])
            return self.service.receipt(actor, body, fingerprint, {"command_id": body["command_id"], "audit_id": audit, "offline_only": True})
        if action == "run":
            fingerprint, cached = self.service.cached(actor, "provider-controls/run", body)
            if cached is not None:
                return cached
            run_once(self.service)
        return self.service.engine.transaction(execute)

    def route(self, method, path, actor, role, body):
        if path == "/v1/rm/provider-controls" and method == "GET":
            self.service.role(role, "operator")
            control = dict(self.db.execute("SELECT * FROM rm_provider_controls WHERE id=1").fetchone())
            return 200, {"controls": control, "budget": self.jobs.budgets.snapshot(), "paid_activation": "BLOCKED"}
        match = re.fullmatch(r"/v1/rm/provider-controls/(configure|kill|reconcile|run)", path)
        if match and method == "POST":
            return 200, self.control(match[1], actor, role, body)
        match = re.fullmatch(r"/v1/rm/sessions/([a-zA-Z0-9-]+)/(jobs|budget|recordings|audio/cancel|playbacks/authorize|commands/([A-Za-z0-9_-]+)|jobs/([a-zA-Z0-9-]+)(/cancel)?|transcripts/([a-zA-Z0-9-]+)(/(revise|submit))?|playbacks/([a-zA-Z0-9-]+)(/start)?)", path)
        if match is None:
            return None
        sid, action = match[1], match[2]
        session = self.service.raw(sid)
        self.service.authorize(session, actor, role)
        if action == "budget" and method == "GET":
            row = self.db.execute("SELECT COALESCE(SUM(held),0) AS held,COALESCE(SUM(spent),0) AS reported FROM rm_reservations WHERE session_id=?", (sid,)).fetchone()
            return 200, {**dict(row), "unit": "fake_microcredits", "live_ready": False}
        if action.startswith("commands/") and method == "GET":
            return 200, self.receipt(sid, actor, match[3])
        if action == "jobs":
            if method == "GET":
                return 200, {"jobs": [self.job_view(row[0], actor, role, sid) for row in self.db.execute("SELECT id FROM rm_jobs WHERE session_id=? ORDER BY created,id", (sid,))]}
            if method == "POST":
                kind = body.get("kind")
                extras = {"kind", "input_id", "text"} if kind == "text" else {"kind", "publication_id"}
                self.service.fields(body, extras)
                if kind not in ("text", "tts"):
                    raise Fault("SCHEMA", "Submit text/tts jobs here; ASR requires validated recording upload")
                def execute():
                    fingerprint, cached = self.service.cached(actor, sid + "/jobs", body)
                    if cached is not None:
                        return cached
                    mediator = context(self.service, sid, body["input_id"], body["text"]) if kind == "text" else None
                    job = self.jobs.submit(sid, actor, role, body["command_id"], kind, 10, body["expected_version"],
                                           publication_id=body.get("publication_id"), mediator=mediator)
                    return self.service.receipt(actor, body, fingerprint, {"command_id": body["command_id"], "session_id": sid, "job_id": job["id"], "state_version": session["version"]})
                return 202, self.service.engine.transaction(execute)
        if action.startswith("jobs/"):
            job_id = match[4]
            result = self.job_view(job_id, actor, role, sid)
            if method == "GET" and not match[5]:
                return 200, result
            if method == "POST" and match[5]:
                self.service.fields(body, set())
                if body["expected_version"] > session["version"]:
                    self.service.engine.check_version(session, body["expected_version"])
                self.jobs.cancel(job_id, actor, role)
                return 200, self.job_view(job_id, actor, role, sid)
        if action == "recordings" and method == "POST":
            return 201, self.audio.recording(sid, actor, role, body)
        if action == "audio/cancel" and method == "POST":
            return 200, self.audio.cancel(sid, actor, role, body)
        if action.startswith("transcripts/"):
            if method == "GET" and not match[7]:
                return 200, self.audio.transcript(sid, match[6], actor, role)
            if method == "POST" and match[8]:
                return 200, self.audio.revise(sid, match[6], actor, role, body, submit=match[8] == "submit")
        if action == "playbacks/authorize" and method == "POST":
            return 201, self.audio.authorize_playback(sid, actor, role, body)
        if action.startswith("playbacks/") and match[9]:
            if method == "GET" and not match[10]:
                return 200, self.audio.playback(sid, match[9], actor, role)
            if method == "POST" and match[10]:
                self.service.fields(body, set())
                self.service.engine.check_version(session, body["expected_version"])
                return 200, self.audio.playback(sid, match[9], actor, role, start=True)
        raise Fault("NOT_FOUND", "Offline operation not found", 404)
