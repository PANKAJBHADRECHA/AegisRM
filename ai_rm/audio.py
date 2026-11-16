import base64
import hashlib
import io
import json
import struct
import uuid
import wave

from .delivery import publication_binding
from .engine import Fault, SENSITIVE, digest, encode
from .jobs import cancel_session
from .workflow import invalidate_media, require_event


def wav_duration(data):
    if not isinstance(data, bytes) or not 44 <= len(data) <= 4 * 1024 * 1024:
        raise Fault("AUDIO_SIZE", "PCM WAV must be between 44 bytes and 4 MiB", 413)
    if data[:4] != b"RIFF" or data[8:12] != b"WAVE" or struct.unpack_from("<I", data, 4)[0] + 8 != len(data):
        raise Fault("AUDIO_FORMAT", "Only complete uncompressed PCM WAV containers are supported", 415)
    offset, chunks = 12, {}
    while offset < len(data):
        if offset + 8 > len(data):
            raise Fault("AUDIO_FORMAT", "Truncated WAV chunk", 415)
        name, length = data[offset:offset + 4], struct.unpack_from("<I", data, offset + 4)[0]
        end = offset + 8 + length
        if name not in (b"fmt ", b"data") or name in chunks or end + length % 2 > len(data):
            raise Fault("AUDIO_FORMAT", "Unsupported, duplicate or truncated WAV chunk", 415)
        chunks[name] = data[offset + 8:end]
        offset = end + length % 2
    if set(chunks) != {b"fmt ", b"data"} or len(chunks[b"fmt "]) != 16:
        raise Fault("AUDIO_FORMAT", "A canonical PCM WAV format and data chunk are required", 415)
    codec, channels, rate, byte_rate, align, bits = struct.unpack("<HHIIHH", chunks[b"fmt "])
    if codec != 1 or channels not in (1, 2) or rate not in (8000, 16000, 24000, 48000) or bits != 16 or align != channels * 2 or byte_rate != rate * align:
        raise Fault("AUDIO_FORMAT", "Use 16-bit PCM, one/two channels, and 8/16/24/48 kHz", 415)
    size = len(chunks[b"data"])
    if size == 0 or size % align or size > 30 * byte_rate:
        raise Fault("AUDIO_DURATION", "Decoded PCM duration must be greater than zero and at most 30 seconds", 413)
    return (size * 1000 + byte_rate - 1) // byte_rate


def fake_audio():
    output = io.BytesIO()
    with wave.open(output, "wb") as stream:
        stream.setnchannels(1)
        stream.setsampwidth(2)
        stream.setframerate(16000)
        stream.writeframes(b"\0" * 3200)
    return output.getvalue()


class Audio:
    def __init__(self, service, jobs):
        self.service, self.jobs, self.db = service, jobs, service.db
        self.clock = service.clock

    def snapshot(self, sid):
        session = self.service.raw(sid)
        runtime = dict(self.db.execute("SELECT * FROM rm_runtime WHERE session_id=?", (sid,)).fetchone())
        return {"version": session["version"], "runtime": runtime}

    def sweep(self):
        at = self.clock().timestamp()
        self.db.execute("UPDATE rm_transcripts SET text=NULL,status='EXPIRED' WHERE status='PENDING_REVIEW' AND expires<=?", (at,))
        self.db.execute("UPDATE rm_recordings SET status='EXPIRED' WHERE status='CONSENTED' AND expires<=?", (at,))

    def operation(self, sid, actor, role, action, body, extras, operation):
        self.service.fields(body, extras)
        self.service.role(role, "customer")
        def execute():
            session = self.service.raw(sid)
            self.service.authorize(session, actor, role)
            fingerprint, cached = self.service.cached(actor, sid + "/audio/" + action, body)
            if cached is not None:
                return {**cached, "replayed": True}
            self.service.engine.check_version(session, body["expected_version"])
            if session["status"] != "ACTIVE" or not session["consent"]:
                raise Fault("SESSION_GATED", "Active simulation consent is required", 409)
            self.sweep()
            result = operation(session)
            self.service.engine.event(sid, "RM_AUDIO_COMMAND", action=action, command_id=body["command_id"])
            return self.service.receipt(actor, body, fingerprint, {"command_id": body["command_id"], "session_id": sid, **result})
        return self.service.engine.transaction(execute)

    def recording(self, sid, actor, role, body):
        def execute(session):
            require_event(session, role, "recording_consent")
            if body["granted"] is not True:
                raise Fault("RECORDING_CONSENT", "Explicit consent for this synthetic clip is required", 403)
            self.jobs.gate()
            cancel_session(self.db, sid)
            invalidate_media(self.db, sid)
            self.db.execute("UPDATE rm_runtime SET interaction_generation=interaction_generation+1 WHERE session_id=?", (sid,))
            runtime = self.snapshot(sid)["runtime"]
            if runtime["consent_generation"] == 0:
                raise Fault("RECORDING_CONSENT", "Create a new session; historical consent cannot authorize recording", 409)
            identifier = str(uuid.uuid4())
            at = self.clock().timestamp()
            self.db.execute("INSERT INTO rm_recordings VALUES(?,?,?,?,?,'CONSENTED',NULL,NULL,NULL,?,?)",
                            (identifier, sid, runtime["consent_generation"], runtime["interaction_generation"], session["version"], at, at + 600))
            return {"recording_id": identifier, "expires": at + 600, "synthetic_only": True}
        return self.operation(sid, actor, role, "recording", body, {"granted"}, execute)

    def check_recording(self, sid, recording_id, actor, role):
        self.service.role(role, "customer")
        session = self.service.raw(sid)
        self.service.authorize(session, actor, role)
        row = self.db.execute("SELECT * FROM rm_recordings WHERE id=? AND session_id=?", (recording_id, sid)).fetchone()
        if row is None:
            raise Fault("NOT_FOUND", "Recording consent not found", 404)
        runtime = self.snapshot(sid)["runtime"]
        if session["status"] != "ACTIVE" or not session["consent"] or row["expires"] <= self.clock().timestamp() or row["status"] not in ("CONSENTED", "UPLOADED") or row["version"] != session["version"] or any(row[key] != runtime[key] for key in ("consent_generation", "interaction_generation")):
            raise Fault("STALE_RECORDING", "Recording consent is expired or no longer current", 409)
        return dict(row)

    def upload(self, sid, recording_id, actor, role, command_id, version, data):
        self.check_recording(sid, recording_id, actor, role)
        duration = wav_duration(data)
        audio_hash = hashlib.sha256(data).hexdigest()
        body = {"command_id": command_id, "expected_version": version, "audio_hash": audio_hash}
        def execute(session):
            recording = self.check_recording(sid, recording_id, actor, role)
            if recording["status"] != "CONSENTED":
                raise Fault("RECORDING_USED", "Recording consent is single-clip", 409)
            total = self.db.execute("SELECT COALESCE(SUM(duration_ms),0) FROM rm_recordings WHERE session_id=?", (sid,)).fetchone()[0]
            if total + duration > 120000:
                raise Fault("AUDIO_DURATION", "Session decoded audio allowance is 120 seconds", 413)
            job = self.jobs.submit(sid, actor, role, "asr-" + recording_id, "asr", 10, session["version"], duration_ms=duration, recording_consent=True)
            self.db.execute("UPDATE rm_recordings SET status='UPLOADED',duration_ms=?,audio_hash=?,job_id=? WHERE id=?", (duration, audio_hash, job["id"], recording_id))
            return {"recording_id": recording_id, "job_id": job["id"], "duration_ms": duration, "audio_retained": False}
        return self.operation(sid, actor, role, recording_id + "/upload", body, {"audio_hash"}, execute)

    def harvest(self):
        def execute():
            self.sweep()
            for row in self.db.execute("SELECT * FROM rm_recordings WHERE status='UPLOADED'").fetchall():
                if self.db.execute("SELECT 1 FROM rm_transcripts WHERE recording_id=?", (row["id"],)).fetchone():
                    continue
                job = self.jobs.get(row["job_id"])
                if job["status"] != "SUCCEEDED" or job["kind"] != "asr":
                    continue
                result = json.loads(job["result"])
                if result.get("confidence") is not None or row["expires"] <= self.clock().timestamp():
                    continue
                self.db.execute("INSERT INTO rm_transcripts VALUES(?,?,?,?,1,?,?,'PENDING_REVIEW',?,?,NULL)",
                    (str(uuid.uuid4()), row["session_id"], row["id"], job["id"], result["text"], digest(result["text"]),
                     encode(self.snapshot(row["session_id"])), row["expires"]))
        self.service.engine.transaction(execute)

    def transcript(self, sid, transcript_id, actor, role):
        self.service.role(role, "customer")
        self.service.authorize(self.service.raw(sid), actor, role)
        row = self.db.execute("SELECT * FROM rm_transcripts WHERE id=? AND session_id=?", (transcript_id, sid)).fetchone()
        if row is None:
            raise Fault("NOT_FOUND", "Transcript not found", 404)
        result = dict(row)
        if row["expires"] <= self.clock().timestamp() or row["binding"] != encode(self.snapshot(sid)) or self.service.raw(sid)["status"] != "ACTIVE":
            result["text"], result["status"] = None, "STALE"
        result.update(confidence=None, source="offline_fixture_not_actual_recognition", review_required=True)
        return result

    def revise(self, sid, transcript_id, actor, role, body, submit=False):
        extras = {"revision", "text_hash"} if submit else {"revision", "text"}
        def execute(session):
            require_event(session, role, "transcript_submit")
            transcript = self.transcript(sid, transcript_id, actor, role)
            if type(body["revision"]) is not int or body["revision"] != transcript["revision"] or transcript["status"] != "PENDING_REVIEW":
                raise Fault("TRANSCRIPT_CONFLICT", "Review the current transcript revision", 409)
            if not submit:
                text = body["text"]
                if not isinstance(text, str) or not 1 <= len(text.strip()) <= 4000 or SENSITIVE.search(text):
                    raise Fault("TRANSCRIPT_TEXT", "Use bounded synthetic text without sensitive information")
                self.db.execute("UPDATE rm_transcripts SET text=?,text_hash=?,revision=revision+1 WHERE id=?", (text, digest(text), transcript_id))
                return {"transcript_id": transcript_id, "revision": body["revision"] + 1, "text_hash": digest(text)}
            if body["text_hash"] != transcript["text_hash"]:
                raise Fault("TRANSCRIPT_CONFLICT", "Confirm the exact reviewed text hash", 409)
            input_id = "transcript-" + digest({"actor": actor, "command_id": body["command_id"]})[:48]
            self.db.execute("UPDATE rm_transcripts SET status='SUBMITTED',text=NULL,submitted_input_id=? WHERE id=?", (input_id, transcript_id))
            result = self.service.turn(sid, actor, role, {"command_id": input_id, "expected_version": session["version"], "text": transcript["text"]})
            return {"transcript_id": transcript_id, "input_id": input_id, "state_version": result["state_version"], "status": result["status"]}
        return self.operation(sid, actor, role, transcript_id + ("/submit" if submit else "/revise"), body, extras, execute)

    def cancel(self, sid, actor, role, body):
        def execute(session):
            cancel_session(self.db, sid)
            invalidate_media(self.db, sid)
            self.db.execute("UPDATE rm_runtime SET interaction_generation=interaction_generation+1 WHERE session_id=?", (sid,))
            return {"cancelled": True}
        return self.operation(sid, actor, role, "cancel", body, set(), execute)

    def authorize_playback(self, sid, actor, role, body):
        def execute(session):
            job = self.jobs.get(body["job_id"])
            if job["session_id"] != sid:
                raise Fault("NOT_FOUND", "Job not found", 404)
            if job["kind"] != "tts" or job["status"] != "SUCCEEDED":
                raise Fault("PLAYBACK_GATED", "A fresh completed synthetic TTS job is required", 409)
            publication_id = json.loads(job["context"])["publication_id"]
            binding = publication_binding(self.service, sid, publication_id)
            identifier, expires = str(uuid.uuid4()), self.clock().timestamp() + 5
            self.db.execute("UPDATE rm_playbacks SET status='CANCELLED' WHERE session_id=? AND status IN ('AUTHORIZED','STARTED')", (sid,))
            self.db.execute("INSERT INTO rm_playbacks VALUES(?,?,?,?,'AUTHORIZED',?,?,?)", (identifier, sid, publication_id, job["id"], encode(binding), hashlib.sha256(fake_audio()).hexdigest(), expires))
            return {"playback_id": identifier, "expires": expires, "synthetic_audio": True}
        return self.operation(sid, actor, role, "authorize", body, {"job_id"}, execute)

    def playback(self, sid, playback_id, actor, role, start=False):
        def execute():
            self.service.role(role, "customer")
            self.service.authorize(self.service.raw(sid), actor, role)
            row = self.db.execute("SELECT * FROM rm_playbacks WHERE id=? AND session_id=?", (playback_id, sid)).fetchone()
            if row is None:
                raise Fault("NOT_FOUND", "Playback not found", 404)
            status = row["status"]
            if status in ("AUTHORIZED", "STARTED"):
                try:
                    self.jobs.gate()
                    if row["expires"] <= self.clock().timestamp() or encode(publication_binding(self.service, sid, row["publication_id"])) != row["binding"]:
                        status = "STALE"
                except Fault:
                    status = "STALE"
            data = None
            if start and status == "AUTHORIZED":
                status = "STARTED"
                data = base64.b64encode(fake_audio()).decode()
                self.db.execute("UPDATE rm_playbacks SET expires=? WHERE id=?", (self.clock().timestamp() + 30, playback_id))
            self.db.execute("UPDATE rm_playbacks SET status=? WHERE id=?", (status, playback_id))
            result = {"playback_id": playback_id, "status": status, "audio_hash": row["audio_hash"], "synthetic_audio": True}
            if data is not None:
                result["audio_base64"] = data
                result["content_type"] = "audio/wav"
            return result
        return self.service.engine.transaction(execute)
