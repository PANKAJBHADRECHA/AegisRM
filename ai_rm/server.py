"""Loopback development API. Production ingress/identity are separate adapters."""
import argparse
import hmac
import json
import os
import re
import secrets
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from collections import defaultdict, deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .engine import Engine, Fault
from .collections import Collections
from .conversation import Conversation, SCENARIOS
from .providers import reject_live_activation


MAX_AUDIO_BYTES = 4 * 1024 * 1024
AUDIO_TYPES = {
    "audio/webm": ("recording.webm", "audio/webm"),
    "audio/mp4": ("recording.mp4", "audio/mp4"),
    "audio/wav": ("recording.wav", "audio/wav"),
    "audio/mpeg": ("recording.mp3", "audio/mpeg"),
    "audio/ogg": ("recording.ogg", "audio/ogg"),
}
OPENAI_API = "https://api.openai.com/v1"


def openai_transcribe(audio, content_type, api_key):
    reject_live_activation(api_key)
    filename, mime = AUDIO_TYPES[content_type]
    boundary = "AegisRM" + secrets.token_hex(18)
    body = (
        f"--{boundary}\r\nContent-Disposition: form-data; name=\"model\"\r\n\r\ngpt-transcribe\r\n"
        f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"{filename}\"\r\n"
        f"Content-Type: {mime}\r\n\r\n"
    ).encode() + audio + f"\r\n--{boundary}--\r\n".encode()
    request = urllib.request.Request(
        OPENAI_API + "/audio/transcriptions", data=body,
        headers={"Authorization": "Bearer " + api_key, "Content-Type": f"multipart/form-data; boundary={boundary}"},
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            payload = json.loads(response.read(256 * 1024 + 1))
        text = payload.get("text") if isinstance(payload, dict) else None
        if not isinstance(text, str) or not text.strip() or len(text) > 4000:
            raise ValueError("Invalid transcript")
        return text.strip()
    except (urllib.error.URLError, TimeoutError, OSError, ValueError, json.JSONDecodeError):
        raise Fault("VOICE_PROVIDER", "Transcription service unavailable. Try again or use text chat.", 502)


def openai_speech(text, api_key):
    reject_live_activation(api_key)
    body = json.dumps({"model": "gpt-4o-mini-tts", "voice": "coral", "input": text, "response_format": "mp3"}).encode()
    request = urllib.request.Request(
        OPENAI_API + "/audio/speech", data=body,
        headers={"Authorization": "Bearer " + api_key, "Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            audio = response.read(10 * 1024 * 1024 + 1)
        if not audio or len(audio) > 10 * 1024 * 1024:
            raise ValueError("Invalid speech response")
        return audio
    except (urllib.error.URLError, TimeoutError, OSError, ValueError):
        raise Fault("VOICE_PROVIDER", "Speech service unavailable. The text reply is still available.", 502)


class Server(ThreadingHTTPServer):
    def __init__(self, address, database, identities, capabilities=None):
        super().__init__(address, Handler)
        self.database, self.identities = database, identities
        self.rate_lock = threading.Lock()
        self.requests = defaultdict(deque)
        self.capabilities = {name: os.environ.get(variable) == "1" for name, variable in
                             (("rm", "RM_ENABLE_LAB"), ("audio", "RM_ENABLE_AUDIO"), ("text", "RM_ENABLE_TEXT"))}
        if capabilities is not None:
            self.capabilities.update(capabilities)
        # Opt-in convenience for local/cloud sandbox previews only. Default off; author,
        # reviewer and release tokens are never exposed through this map.
        self.preview_connect = os.environ.get("RM_ENABLE_PREVIEW_CONNECT") == "1"
        roles = {}
        for token, identity in identities.items():
            role = identity[1]
            if role in ("customer", "rm", "operator") and role not in roles:
                roles[role] = token
        self.preview_identities = {role: roles.get(role) for role in ("customer", "rm", "operator")}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass  # Do not copy request URLs or bodies into access logs.

    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        assets = {"/": ("ui.html", "text/html"), "/app": ("ui.html", "text/html"),
                  "/rm": ("rm.html", "text/html"), "/rm-client.js": ("rm-client.js", "text/javascript"),
                  "/rm.js": ("rm.js", "text/javascript"), "/rm.css": ("rm.css", "text/css")}
        if self.path in assets:
            filename, content_type = assets[self.path]
            page = Path(__file__).with_name(filename).read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", content_type + "; charset=utf-8")
            self.send_header("Content-Length", str(len(page)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy", "default-src 'self'; connect-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; script-src 'self' 'unsafe-inline'; base-uri 'none'; frame-ancestors 'self' https://app.neander.ai")
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(page)
            return
        self.handle_api("GET")

    def do_POST(self):
        self.handle_api("POST")

    def preview_identities(self):
        if not getattr(self.server, "preview_connect", False):
            return self.send_json(404, {"error": {"code": "NOT_FOUND", "message": "Preview connect is not enabled"}})
        return self.send_json(200, {
            "preview": True,
            "notice": "Local preview mode. Fictional local identities are pre-filled; synthetic data only.",
            "identities": dict(getattr(self.server, "preview_identities", {})),
        })

    def send_json(self, status, body):
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def send_audio(self, data):
        self.send_response(200)
        self.send_header("Content-Type", "audio/mpeg")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Disposition", 'inline; filename="aegisrm-response.mp3"')
        self.end_headers()
        self.wfile.write(data)

    def handle_api(self, method):
        engine = None
        self.connection.settimeout(10)
        try:
            if self.path == "/health" and method == "GET":
                return self.send_json(200, {"status": "ok", "mode": "synthetic-only", "adapter": "extractive",
                                            "voice_enabled": False,
                                            "rm_enabled": self.server.capabilities["rm"], "text_enabled": False})
            if self.path == "/v1/preview/identities" and method == "GET":
                return self.preview_identities()
            header = self.headers.get("Authorization", "")
            token = header.removeprefix("Bearer ") if header.startswith("Bearer ") else ""
            identity = next((value for key, value in self.server.identities.items() if hmac.compare_digest(key, token)), None)
            if not identity:
                raise Fault("UNAUTHENTICATED", "Valid bearer token required", 401)
            actor, role = identity
            safety_route = re.fullmatch(r"/v1/rm/sessions/[a-zA-Z0-9-]+/(stop|withdraw)", self.path) is not None and method == "POST" and role == "customer"
            with self.server.rate_lock:
                bucket = self.server.requests[(actor, "safety") if safety_route else actor]
                cutoff = time.monotonic() - 60
                while bucket and bucket[0] < cutoff:
                    bucket.popleft()
                if len(bucket) >= (10 if safety_route else 60):
                    raise Fault("RATE_LIMIT", "Limit is 60 requests per minute per identity", 429)
                bucket.append(time.monotonic())
            body = {}
            audio = None
            audio_type = None
            if method == "POST":
                if self.headers.get("Transfer-Encoding"):
                    raise Fault("BODY", "Transfer encoding is unsupported")
                length = int(self.headers.get("Content-Length", "0"))
                upload = re.fullmatch(r"/v1/rm/sessions/([a-zA-Z0-9-]+)/recordings/([a-zA-Z0-9-]+)/upload", self.path)
                if upload:
                    if not self.server.capabilities["rm"]:
                        raise Fault("RM_DISABLED", "Synthetic RM lab is disabled", 404)
                    self.require(role, "customer")
                    engine = Engine(self.server.database)
                    service = Conversation(engine)
                    from .operations import Operations
                    operations = Operations(service)
                    operations.audio.check_recording(upload[1], upload[2], actor, role)
                    if self.headers.get("Content-Type") != "audio/wav":
                        raise Fault("AUDIO_FORMAT", "Only validated PCM WAV is supported", 415)
                    if not 0 < length <= MAX_AUDIO_BYTES:
                        raise Fault("AUDIO_SIZE", "Audio must be between 1 byte and 4 MiB", 413)
                    data = self.rfile.read(length)
                    if len(data) != length:
                        raise Fault("AUDIO_SIZE", "Audio upload was incomplete")
                    result = operations.audio.upload(upload[1], upload[2], actor, role, self.headers.get("X-RM-Command-ID"),
                                                     int(self.headers.get("X-RM-Expected-Version", "-1")), data)
                    return self.send_json(202, result)
                is_transcription = re.fullmatch(r"/v1/sessions/[a-zA-Z0-9-]+/transcribe", self.path) is not None
                if is_transcription:
                    self.require(role, "customer")
                    if self.headers.get("X-Aegis-Recording-Consent") != "true":
                        raise Fault("RECORDING_CONSENT", "Explicit recording consent is required", 403)
                    audio_type = self.headers.get("Content-Type", "").split(";", 1)[0].strip().lower()
                    if audio_type not in AUDIO_TYPES:
                        raise Fault("AUDIO_TYPE", "Use WebM, MP4, WAV, MPEG or OGG audio", 415)
                    if not 0 < length <= MAX_AUDIO_BYTES:
                        raise Fault("AUDIO_SIZE", "Audio must be between 1 byte and 4 MiB", 413)
                    audio = self.rfile.read(length)
                    if len(audio) != length:
                        raise Fault("AUDIO_SIZE", "Audio upload was incomplete", 400)
                else:
                    if self.headers.get("Content-Type", "").split(";")[0] != "application/json":
                        raise Fault("CONTENT_TYPE", "Use application/json", 415)
                    if not 0 < length <= 16384:
                        raise Fault("BODY_SIZE", "JSON body must be 1–16384 bytes", 413)
                    body = json.loads(self.rfile.read(length))
                    if not isinstance(body, dict):
                        raise Fault("SCHEMA", "JSON object required")
            engine = Engine(self.server.database)
            if self.path.startswith("/v1/rm"):
                if not self.server.capabilities["rm"]:
                    raise Fault("RM_DISABLED", "Synthetic RM lab is disabled", 404)
                service = Conversation(engine, [identity[0] for identity in self.server.identities.values() if identity[1] == "rm"],
                                       os.environ.get("RM_DEFAULT_ASSIGNEE"))
                return self.handle_rm(method, actor, role, body, service)
            if self.path.startswith("/v1/collections"):
                self.require(role, "operator")
                service = Collections(engine)
                if self.path == "/v1/collections/cases" and method == "POST":
                    return self.send_json(201, service.create(actor, body))
                if self.path == "/v1/collections/cases" and method == "GET":
                    return self.send_json(200, {"cases": service.list_cases(actor)})
                if self.path == "/v1/collections/report" and method == "GET":
                    return self.send_json(200, service.report(actor))
                match = re.fullmatch(r"/v1/collections/cases/([a-zA-Z0-9-]+)(?:/(events))?", self.path)
                if match:
                    cid, action = match.groups()
                    if method == "GET" and action is None:
                        return self.send_json(200, service.get(cid, actor))
                    if method == "GET" and action == "events":
                        return self.send_json(200, {"events": service.events(cid, actor)})
                    if method == "POST" and action == "events":
                        return self.send_json(200, service.ingest(cid, actor, body))
            if self.path.startswith("/v1/sessions"):
                self.require(role, "customer")
                if self.path == "/v1/sessions" and method == "POST":
                    self.fields(body, {"synthetic", "channel"})
                    if body["synthetic"] is not True:
                        raise Fault("SYNTHETIC_ONLY", "This build accepts synthetic sessions only")
                    return self.send_json(201, engine.create_session(actor, body["channel"]))
                match = re.fullmatch(r"/v1/sessions/([a-zA-Z0-9-]+)(?:/(consent|turns|audit|transcribe|speech))?", self.path)
                if match:
                    sid, action = match.groups()
                    if method == "GET" and action is None:
                        session = engine.session(sid, actor)
                        return self.send_json(200, {"session_id": sid, "status": session["status"], "state_version": session["version"], "release": session["release_id"], "channel": session["channel"]})
                    if method == "GET" and action == "audit":
                        return self.send_json(200, {"events": engine.audit(sid, actor)})
                    if method == "POST" and action == "consent":
                        self.fields(body, {"granted", "expected_version"})
                        return self.send_json(200, engine.consent(sid, actor, **body))
                    if method == "POST" and action == "turns":
                        return self.send_json(200, engine.turn(sid, actor, body))
                    if method == "POST" and action == "transcribe":
                        session = engine.session(sid, actor)
                        engine.require_legacy(sid)
                        if session["channel"] != "voice" or not session["consent"] or session["status"] != "ACTIVE":
                            raise Fault("SESSION_GATED", "An active, consented voice session is required", 409)
                        api_key = os.environ.get("OPENAI_API_KEY")
                        if not api_key or not self.server.capabilities["audio"]:
                            raise Fault("VOICE_UNAVAILABLE", "Voice AI is not configured; text chat remains available", 503)
                        engine.transaction(lambda: engine.event(sid, "VOICE_RECORDING_CONSENT", provider="openai",
                                                                media_type=audio_type, audio_bytes=len(audio), synthetic=True))
                        transcript = openai_transcribe(audio, audio_type, api_key)
                        audio = None
                        return self.send_json(200, {"text": transcript, "review_required": True, "synthetic": True})
                    if method == "POST" and action == "speech":
                        self.fields(body, {"turn_id"})
                        session = engine.session(sid, actor)
                        engine.require_legacy(sid)
                        if not session["consent"] or session["status"] != "ACTIVE":
                            raise Fault("SESSION_GATED", "An active, consented session is required", 409)
                        api_key = os.environ.get("OPENAI_API_KEY")
                        if not api_key or not self.server.capabilities["audio"]:
                            raise Fault("VOICE_UNAVAILABLE", "Voice AI is not configured; text chat remains available", 503)
                        text = engine.grounded_turn_text(sid, actor, body["turn_id"])
                        return self.send_audio(openai_speech(text, api_key))
            if self.path == "/v1/proposals" and method == "POST":
                self.require(role, "author")
                self.fields(body, {"config"})
                return self.send_json(201, engine.propose(body["config"], actor))
            match = re.fullmatch(r"/v1/proposals/([a-zA-Z0-9-]+)(?:/(evaluate|approve|promote))?", self.path)
            if match:
                pid, action = match.groups()
                if method == "GET" and action is None:
                    if role not in ("author", "reviewer", "release"):
                        raise Fault("FORBIDDEN", "Governance role required", 403)
                    return self.send_json(200, engine.proposal(pid))
                if method == "POST" and action:
                    self.fields(body, set())
                    self.require(role, {"evaluate": "author", "approve": "reviewer", "promote": "release"}[action])
                    result = engine.evaluate(pid) if action == "evaluate" else engine.approve(pid, actor) if action == "approve" else engine.promote(pid)
                    return self.send_json(200, result)
            if self.path == "/v1/releases/rollback" and method == "POST":
                self.require(role, "release")
                self.fields(body, {"release"})
                if not isinstance(body["release"], str):
                    raise Fault("SCHEMA", "release must be a string")
                return self.send_json(200, engine.rollback(body["release"]))
            raise Fault("NOT_FOUND", "Endpoint not found", 404)
        except Fault as error:
            self.send_json(error.status, {"error": {"code": error.code, "message": error.message}})
        except (ValueError, TypeError, UnicodeError):
            self.send_json(400, {"error": {"code": "SCHEMA", "message": "Invalid request"}})
        except Exception:
            self.send_json(503, {"error": {"code": "UNAVAILABLE", "message": "Service unavailable; retry with the same turn ID"}})
        finally:
            if engine:
                engine.close()

    @staticmethod
    def fields(body, fields):
        if set(body) != fields:
            raise Fault("SCHEMA", "Expected fields: " + ", ".join(sorted(fields)))

    def handle_rm(self, method, actor, role, body, service):
        from .operations import Operations
        operations = Operations(service)
        stop = re.fullmatch(r"/v1/rm/sessions/([a-zA-Z0-9-]+)/(stop|withdraw)", self.path)
        if stop and method == "POST":
            service.fields(body, set())
            if stop[2] == "withdraw":
                return self.send_json(200, service.consent(stop[1], actor, role, {**body, "granted": False, "notice_version": service.raw(stop[1])["notice_version"]}))
            return self.send_json(200, service.turn(stop[1], actor, role, {**body, "text": "stop"}))
        events = re.fullmatch(r"/v1/rm/sessions/([a-zA-Z0-9-]+)/playbacks/([a-zA-Z0-9-]+)/events", self.path)
        if events and method == "GET":
            state = operations.audio.playback(events[1], events[2], actor, role)
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            until = time.monotonic() + 30
            while True:
                self.wfile.write(("event: playback\ndata: " + json.dumps(state) + "\n\n").encode())
                self.wfile.flush()
                if state["status"] not in ("AUTHORIZED", "STARTED") or time.monotonic() >= until:
                    break
                time.sleep(0.25)
                state = operations.audio.playback(events[1], events[2], actor, role)
            return
        operation = operations.route(method, self.path, actor, role, body)
        if operation is not None:
            return self.send_json(*operation)
        if self.path == "/v1/rm/scenarios" and method == "GET":
            if role not in ("customer", "rm"):
                raise Fault("FORBIDDEN", "Customer or RM role required", 403)
            return self.send_json(200, {"scenarios": SCENARIOS})
        if self.path == "/v1/rm/sessions":
            if method == "POST":
                return self.send_json(201, service.create(actor, role, body))
            if method == "GET":
                return self.send_json(200, {"sessions": service.list_sessions(actor, role)})
        match = re.fullmatch(r"/v1/rm/sessions/([a-zA-Z0-9-]+)(?:/(consent|turns|reassign))?", self.path)
        if match:
            sid, action = match.groups()
            if method == "GET" and action is None:
                return self.send_json(200, service.projection(sid, actor, role))
            if method == "POST" and action:
                operation = {"consent": service.consent, "turns": service.turn, "reassign": service.reassign}[action]
                return self.send_json(200, operation(sid, actor, role, body))
        match = re.fullmatch(r"/v1/rm/sessions/([a-zA-Z0-9-]+)/(facts|drafts)/([a-zA-Z0-9-]+)/(confirm|correct|edit|validate|approve|reject)", self.path)
        if match and method == "POST":
            sid, kind, item_id, action = match.groups()
            operation = service.fact if kind == "facts" else service.disposition
            return self.send_json(200, operation(sid, item_id, actor, role, action, body))
        if self.path == "/v1/rm/releases" and method == "POST":
            return self.send_json(201, service.governance(actor, role, "propose", "", body))
        match = re.fullmatch(r"/v1/rm/releases/([a-zA-Z0-9-]+)/(evaluate|approve|promote|rollback)", self.path)
        if match and method == "POST":
            target, action = match.groups()
            return self.send_json(200, service.governance(actor, role, action, target, body))
        match = re.fullmatch(r"/v1/rm/evidence/([a-zA-Z0-9-]+)/revoke", self.path)
        if match and method == "POST":
            return self.send_json(200, service.governance(actor, role, "revoke", match.group(1), body))
        raise Fault("NOT_FOUND", "RM endpoint not found", 404)

    @staticmethod
    def require(actual, expected):
        if actual != expected:
            raise Fault("FORBIDDEN", "Required role: " + expected, 403)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--database", default="work/rm.sqlite3")
    parser.add_argument("--port", type=int, default=8080)
    args = parser.parse_args()
    identities = {}
    for role in ("customer", "author", "reviewer", "release"):
        token = os.environ.get("RM_" + role.upper() + "_TOKEN", "")
        if len(token) < 24 or token in identities or not token.isascii():
            parser.error("Set four distinct ASCII RM_{CUSTOMER,AUTHOR,REVIEWER,RELEASE}_TOKEN values of at least 24 characters")
        identities[token] = ("local-" + role, role)
    for role in ("operator", "rm"):
        role_token = os.environ.get("RM_" + role.upper() + "_TOKEN")
        if role_token is not None:
            if len(role_token) < 24 or role_token in identities or not role_token.isascii():
                parser.error("RM_" + role.upper() + "_TOKEN must be distinct ASCII with at least 24 characters")
            identities[role_token] = ("local-" + role, role)
    os.makedirs(os.path.dirname(os.path.abspath(args.database)), exist_ok=True)
    engine = Engine(args.database)
    engine.close()
    with Server(("127.0.0.1", args.port), args.database, identities) as server:
        print(f"AegisRM synthetic-only development API: http://127.0.0.1:{args.port}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
