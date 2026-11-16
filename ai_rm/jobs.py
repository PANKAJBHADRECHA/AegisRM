from datetime import timedelta, timezone
import json
import re
import uuid

from .budgets import Budgets, units
from .engine import Fault, digest, encode
from .providers import DisabledAdapter, FakeProvider, offline_enabled


def cancel_session(db, sid):
    db.execute("UPDATE rm_reservations SET held=0 WHERE job_id IN (SELECT id FROM rm_jobs WHERE session_id=? AND status='QUEUED')", (sid,))
    db.execute("""UPDATE rm_jobs SET cancelled=1,result=NULL,
      status=CASE WHEN status IN ('DISPATCHING','UNCERTAIN') THEN 'UNCERTAIN' ELSE 'CANCELLED' END
      WHERE session_id=? AND status IN ('QUEUED','DISPATCHING','UNCERTAIN','SUCCEEDED')""", (sid,))


class Jobs:
    def __init__(self, service, adapter=None):
        self.service, self.engine, self.db = service, service.engine, service.db
        self.clock = service.clock
        self.budgets = Budgets(self.engine, self.clock)
        self.adapter = adapter or DisabledAdapter()

    def get(self, job_id):
        row = self.db.execute("SELECT * FROM rm_jobs WHERE id=?", (job_id,)).fetchone()
        if row is None:
            raise Fault("NOT_FOUND", "Offline job not found", 404)
        job = dict(row)
        if job["status"] == "SUCCEEDED" and not self.current(job):
            job["result"] = None
            job["status"] = "DISCARDED"
        return job

    def gate(self):
        offline_enabled()
        if not isinstance(self.adapter, FakeProvider):
            raise Fault("PROVIDER_DISABLED", "Only explicitly injected offline fake adapters are supported", 503)
        control = self.db.execute("SELECT * FROM rm_provider_controls WHERE id=1").fetchone()
        if control["killed"] or control["blocked_until"] > self.clock().timestamp():
            raise Fault("PROVIDER_DISABLED", "Persistent kill switch or circuit breaker is active", 503)

    def set_kill(self, enabled):
        if type(enabled) is not bool:
            raise Fault("SCHEMA", "Kill switch requires a boolean")
        if not enabled:
            offline_enabled()
        def execute():
            self.db.execute("UPDATE rm_provider_controls SET killed=? WHERE id=1", (int(enabled),))
            if enabled:
                for row in self.db.execute("SELECT DISTINCT session_id FROM rm_jobs").fetchall():
                    cancel_session(self.db, row[0])
        return execute() if self.db.in_transaction else self.engine.transaction(execute)

    def binding(self, sid, context):
        session = self.service.raw(sid)
        if session["status"] != "ACTIVE" or not session["consent"]:
            raise Fault("SESSION_GATED", "Active consented RM session required", 409)
        if context["kind"] == "tts":
            from .delivery import publication_binding
            return publication_binding(self.service, sid, context["publication_id"])
        envelope = context["envelope"]
        self.service.review.validate(session, envelope)
        binding = self.service.review.binding(session, envelope)
        binding["runtime"] = dict(self.db.execute("SELECT * FROM rm_runtime WHERE session_id=?", (sid,)).fetchone())
        return binding

    def submit(self, sid, actor, role, request_id, kind, maximum, expected_version,
               publication_id=None, duration_ms=None, recording_consent=False, mediator=None):
        if kind not in ("text", "asr", "tts") or not isinstance(request_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", request_id):
            raise Fault("SCHEMA", "Use a supported kind and stable request ID")
        units(maximum)
        if type(expected_version) is not int or expected_version < 0:
            raise Fault("SCHEMA", "A nonnegative integer version is required")
        if kind == "asr" and (recording_consent is not True or type(duration_ms) is not int or not 0 < duration_ms <= 30000):
            raise Fault("AUDIO_BOUNDS", "Offline ASR requires explicit recording consent and 1–30000 ms synthetic duration")
        if kind != "asr" and (duration_ms is not None or recording_consent is not False):
            raise Fault("SCHEMA", "Recording metadata is only allowed for ASR")
        if (kind == "tts" and not isinstance(publication_id, str)) or (kind != "tts" and publication_id is not None):
            raise Fault("SCHEMA", "Only TTS takes a publication ID")
        fingerprint = digest({"sid": sid, "role": role, "kind": kind, "maximum": maximum, "version": expected_version,
                              "publication_id": publication_id, "duration_ms": duration_ms, "recording_consent": recording_consent, "mediator": mediator})
        def execute():
            self.service.role(role, "customer" if kind == "asr" or (kind == "tts" and role == "customer") else "rm")
            session = self.service.raw(sid)
            self.service.authorize(session, actor, role)
            previous = self.db.execute("SELECT * FROM rm_jobs WHERE actor=? AND request_id=?", (actor, request_id)).fetchone()
            if previous:
                if previous["fingerprint"] != fingerprint:
                    raise Fault("IDEMPOTENCY_CONFLICT", "Job request ID was already used differently", 409)
                return self.get(previous["id"])
            self.gate()
            self.engine.check_version(session, expected_version)
            self.recover_in_transaction()
            if self.db.execute("SELECT 1 FROM rm_jobs WHERE session_id=? AND status IN ('QUEUED','DISPATCHING','UNCERTAIN')", (sid,)).fetchone():
                raise Fault("JOB_BUSY", "Session has an outstanding job or uncertain bill", 409)
            count = self.db.execute("SELECT COUNT(*) FROM rm_jobs WHERE session_id=? AND kind=?", (sid, kind)).fetchone()[0]
            start = self.clock().astimezone(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
            daily = self.db.execute("SELECT COUNT(*) FROM rm_jobs WHERE created>=?", (start,)).fetchone()[0]
            actor_daily = self.db.execute("SELECT COUNT(*) FROM rm_jobs WHERE actor=? AND created>=?", (actor, start)).fetchone()[0]
            if count >= 4 or daily >= 50 or actor_daily >= 20:
                raise Fault("JOB_LIMIT", "Offline session, shared day or identity attempt limit reached", 409)
            envelope = self.service.review.candidate(session)
            if envelope is None:
                raise Fault("SESSION_GATED", "Active consented RM session required", 409)
            facts = self.service.memory.confirmed(sid)
            context = {"kind": kind, "envelope": envelope, "facts": {key: fact["value"] for key, fact in facts.items()},
                       "publication_id": publication_id, "duration_ms": duration_ms}
            if kind == "text":
                context["expected"] = envelope
                if mediator is not None:
                    from .drafting import proposal
                    context["mediator"] = mediator
                    context["expected"] = proposal(mediator)
            elif kind == "asr":
                context["expected"] = {"text": "I'd like to understand savings, not apply.", "confidence": None, "review_required": True}
            else:
                context["expected"] = {"simulated_audio": True, "publication_id": publication_id}
                publication = self.db.execute("SELECT text FROM rm_publications WHERE id=? AND session_id=?", (publication_id, sid)).fetchone()
                if publication is None or len(publication["text"]) > 1000:
                    raise Fault("AUDIO_BOUNDS", "Speech simulation requires approved text of at most 1000 characters")
                context["approved_text"] = publication["text"]
            if len(facts) > 8 or len(envelope["citations"]) > 3 or len(encode(context)) > 8000:
                raise Fault("CONTEXT_LIMIT", "Offline context exceeds the minimized input limits")
            binding = self.binding(sid, context)
            job_id = str(uuid.uuid4())
            at = self.clock()
            self.db.execute("""INSERT INTO rm_jobs(id,session_id,actor,request_id,fingerprint,kind,status,binding,context,created,deadline)
              VALUES(?,?,?,?,?,?,'QUEUED',?,?,?,?)""", (job_id, sid, actor, request_id, fingerprint, kind, encode(binding), encode(context),
                                                        at.timestamp(), (at + timedelta(seconds=20 if kind == "text" else 30)).timestamp()))
            self.budgets.reserve(job_id, sid, maximum)
            self.engine.event(sid, "RM_JOB_RESERVED", job_id=job_id, provider="fake", operation=kind)
            return self.get(job_id)
        return execute() if self.db.in_transaction else self.engine.transaction(execute)

    def current(self, job):
        try:
            self.gate()
            return not job["cancelled"] and self.clock().timestamp() < job["deadline"] and encode(self.binding(job["session_id"], json.loads(job["context"]))) == job["binding"]
        except Fault:
            return False

    def run(self, job_id):
        def claim():
            job = self.get(job_id)
            if job["status"] != "QUEUED":
                return False
            if not self.current(job):
                cancel_session(self.db, job["session_id"])
                return False
            active = self.db.execute("SELECT COUNT(*) FROM rm_jobs WHERE status IN ('DISPATCHING','UNCERTAIN')").fetchone()[0]
            if active >= 2:
                raise Fault("JOB_BUSY", "Shared offline concurrency limit reached", 409)
            self.db.execute("UPDATE rm_jobs SET status='DISPATCHING',dispatched=? WHERE id=?", (self.clock().timestamp(), job_id))
            self.engine.event(job["session_id"], "RM_JOB_DISPATCHED", job_id=job_id, provider="fake")
            return True
        if not self.engine.transaction(claim):
            return self.get(job_id)
        job = self.get(job_id)
        try:
            response = self.adapter.generate(json.loads(job["context"]), job["deadline"])
            if not isinstance(response, dict) or set(response) != {"result", "actual_units"}:
                raise ValueError("Unknown usage")
            units(response["actual_units"])
        except Exception:
            self.engine.transaction(lambda: self.uncertain(job_id))
            return self.get(job_id)
        def finish():
            current = self.get(job_id)
            if current["status"] not in ("DISPATCHING", "UNCERTAIN"):
                return current
            self.budgets.settle(job_id, response["actual_units"], "fake:" + job_id)
            valid = self.current(current)
            context = json.loads(current["context"])
            try:
                result = encode(response["result"])
                if "mediator" in context:
                    from .drafting import validate
                    validate(result, context["mediator"])
                else:
                    valid = valid and len(result) <= 4000 and result == encode(context["expected"])
                if current["kind"] == "text" and "mediator" not in context:
                    valid = valid and len(response["result"]["text"]) <= 2000
            except (TypeError, ValueError, KeyError, Fault, RecursionError):
                valid, result = False, None
            self.db.execute("UPDATE rm_jobs SET status=?,result=? WHERE id=?", ("SUCCEEDED" if valid else "DISCARDED", result if valid else None, job_id))
            self.engine.event(job["session_id"], "RM_JOB_FINISHED", job_id=job_id, accepted=valid, shadow_only=True)
            return self.get(job_id)
        return self.engine.transaction(finish)

    def uncertain(self, job_id):
        job = self.get(job_id)
        if job["status"] not in ("DISPATCHING", "UNCERTAIN"):
            return
        at = self.clock().timestamp()
        self.db.execute("UPDATE rm_jobs SET status='UNCERTAIN',result=NULL,error_at=? WHERE id=?", (at, job_id))
        errors = self.db.execute("SELECT COUNT(*) FROM rm_jobs WHERE error_at>=?", (at - 60,)).fetchone()[0]
        if errors >= 3:
            self.db.execute("UPDATE rm_provider_controls SET blocked_until=? WHERE id=1", (at + 300,))
        self.engine.event(job["session_id"], "RM_JOB_UNCERTAIN", job_id=job_id)

    def recover_in_transaction(self):
        for row in self.db.execute("SELECT * FROM rm_jobs WHERE deadline<=? AND status IN ('QUEUED','DISPATCHING')", (self.clock().timestamp(),)).fetchall():
            if row["status"] == "QUEUED":
                cancel_session(self.db, row["session_id"])
            else:
                self.uncertain(row["id"])

    def recover(self):
        self.engine.transaction(self.recover_in_transaction)

    def cancel(self, job_id, actor, role):
        def execute():
            job = self.get(job_id)
            self.service.authorize(self.service.raw(job["session_id"]), actor, role)
            cancel_session(self.db, job["session_id"])
            self.engine.event(job["session_id"], "RM_JOB_CANCELLED", job_id=job_id)
            return self.get(job_id)
        return self.engine.transaction(execute)

    def reconcile(self, job_id, actual, receipt):
        def execute():
            job = self.get(job_id)
            if job["status"] not in ("UNCERTAIN", "RECONCILED"):
                raise Fault("RECONCILIATION_STATE", "Only uncertain jobs may be manually reconciled", 409)
            self.budgets.settle(job_id, actual, receipt)
            if job["status"] == "RECONCILED":
                return job
            self.db.execute("UPDATE rm_jobs SET status='RECONCILED',result=NULL WHERE id=?", (job_id,))
            self.engine.event(job["session_id"], "RM_JOB_RECONCILED", job_id=job_id)
            return self.get(job_id)
        return execute() if self.db.in_transaction else self.engine.transaction(execute)
