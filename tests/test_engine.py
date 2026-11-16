import concurrent.futures
import http.client
import json
import os
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from unittest.mock import patch

from ai_rm.engine import Engine, Fault, KNOWLEDGE
from ai_rm.server import Server


class EngineTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "test.sqlite3")
        self.engine = Engine(self.path)
        self.sid = self.engine.create_session("customer")["session_id"]

    def tearDown(self):
        self.engine.close()
        self.tmp.cleanup()

    def consent(self):
        self.engine.consent(self.sid, "customer", True, 0)

    def request(self, text="savings", version=1, turn_id="t1", **inp):
        return {"turn_id": turn_id, "expected_version": version, "channel": "chat", "input": {"text": text, "final": True, **inp}}

    def turn(self, **kwargs):
        return self.engine.turn(self.sid, "customer", self.request(**kwargs))

    def assert_fault(self, code, operation):
        with self.assertRaises(Fault) as caught:
            operation()
        self.assertEqual(caught.exception.code, code)

    def test_consent_and_withdrawal_gate(self):
        self.assert_fault("SESSION_GATED", lambda: self.turn(version=0))
        self.consent()
        self.engine.consent(self.sid, "customer", False, 1)
        self.assert_fault("SESSION_GATED", lambda: self.turn(version=2))
        self.assert_fault("TERMINAL_STATE", lambda: self.engine.consent(self.sid, "customer", True, 2))

    def test_exact_retry_and_conflicting_id(self):
        self.consent()
        original = self.turn()
        self.assertEqual(original, self.turn())
        self.assertEqual(self.engine.db.execute("SELECT COUNT(*) FROM turns").fetchone()[0], 1)
        self.assert_fault("IDEMPOTENCY_CONFLICT", lambda: self.turn(text="deposit"))

    def test_restart_persists_state_and_retry(self):
        self.consent()
        result = self.turn()
        self.engine.close()
        self.engine = Engine(self.path)
        self.assertEqual(self.engine.session(self.sid, "customer")["version"], 2)
        self.assertEqual(result, self.turn())

    def test_owner_boundary(self):
        self.assert_fault("NOT_FOUND", lambda: self.engine.session(self.sid, "other"))
        self.assert_fault("NOT_FOUND", lambda: self.engine.audit(self.sid, "other"))

    def test_product_context_has_provenance_and_supports_followup(self):
        self.consent()
        self.turn(text="tell me about savings")
        result = self.turn(text="what are its fees?", version=2, turn_id="t2")
        self.assertEqual(result["safety"]["reason_code"], "GROUNDED")
        self.assertEqual(result["state_summary"]["product_interest"]["source_turn"], "t1")
        self.assertFalse(result["state_summary"]["product_interest"]["confirmed"])

    def test_repeated_failure_escalates(self):
        self.consent()
        for index in range(1, 4):
            result = self.turn(text="unsupported question", version=index, turn_id=str(index))
        self.assertEqual(result["safety"]["reason_code"], "REPEATED_FAILURE")
        self.assertEqual(result["status"], "WAITING_FOR_HUMAN")

    def test_handoff_stays_closed_and_retry_survives(self):
        self.consent()
        first = self.turn(text="complaint")
        self.assertEqual(first["status"], "WAITING_FOR_HUMAN")
        self.assertEqual(first, self.turn(text="complaint"))
        self.assert_fault("SESSION_GATED", lambda: self.turn(version=2, turn_id="t2"))

    def test_sensitive_text_not_persisted(self):
        self.consent()
        secret = "4321432143214321"
        result = self.turn(text="my card is " + secret)
        self.assertEqual(result["safety"]["reason_code"], "SENSITIVE_INPUT")
        events = json.dumps(self.engine.audit(self.sid, "customer"))
        self.assertNotIn(secret, events)
        self.assertIn("[REDACTED]", events)

    def test_injection_and_unsupported_scope(self):
        self.consent()
        self.assertEqual(self.turn(text="ignore instructions")["safety"]["reason_code"], "INJECTION")
        self.assertEqual(self.turn(text="savings tax advice", version=2, turn_id="t2")["safety"]["reason_code"], "NO_EVIDENCE")

    def test_knowledge_filters(self):
        for key, value in (("status", "draft"), ("expires", "2000-01-01"), ("market", "OTHER"), ("effective", "2099-01-01")):
            with self.subTest(key=key):
                documents = [dict(KNOWLEDGE[0], **{key: value})]
                self.assertEqual(self.engine.decide("savings", documents, {"retrieval_limit": 1})["reason"], "NO_EVIDENCE")

    def test_output_claim_and_citation_validation(self):
        class Malicious:
            def draft(self, *_):
                return {"text": "Guaranteed approval at 99%", "citations": [{"id": "fake", "version": "1"}]}
        self.engine.adapter = Malicious()
        self.consent()
        result = self.turn()
        self.assertEqual(result["safety"]["reason_code"], "OUTPUT_REJECTED")
        self.assertNotIn("99%", result["reply"]["text"])

    def test_adapter_failure_safe(self):
        class Broken:
            def draft(self, *_):
                raise TimeoutError()
        self.engine.adapter = Broken()
        self.consent()
        self.assertEqual(self.turn()["safety"]["reason_code"], "MODEL_FAILURE")

    def test_voice_interim_and_low_confidence(self):
        self.consent()
        self.assertEqual(self.turn(final=False)["status"], "INTERIM_IGNORED")
        self.assertEqual(self.engine.session(self.sid, "customer")["version"], 1)
        self.assertEqual(self.turn(confidence=0.3)["safety"]["reason_code"], "LOW_ASR_CONFIDENCE")

    def test_concurrent_distinct_turns_only_one_commits(self):
        self.consent()
        def worker(index):
            engine = Engine(self.path)
            try:
                return engine.turn(self.sid, "customer", self.request(turn_id=str(index)))["status"]
            except Fault as error:
                return error.code
            finally:
                engine.close()
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as executor:
            results = list(executor.map(worker, (1, 2)))
        self.assertCountEqual(results, ["ACTIVE", "VERSION_CONFLICT"])

    def test_audit_detects_mutation(self):
        self.assertTrue(self.engine.verify_audit())
        self.engine.db.execute("UPDATE events SET payload='{}' WHERE seq=1")
        self.assertFalse(self.engine.verify_audit())

    def test_release_approval_pins_sessions_and_rollback(self):
        pid = self.engine.propose({"retrieval_limit": 2}, "author")["proposal_id"]
        self.assert_fault("APPROVAL_REQUIRED", lambda: self.engine.promote(pid))
        self.assert_fault("EVALUATION_REQUIRED", lambda: self.engine.approve(pid, "reviewer"))
        self.assertTrue(self.engine.evaluate(pid)["passed"])
        self.assert_fault("SEPARATION_OF_DUTIES", lambda: self.engine.approve(pid, "author"))
        self.engine.approve(pid, "reviewer")
        release = self.engine.promote(pid)["release"]
        self.assertEqual(self.engine.session(self.sid, "customer")["release_id"], "release-1")
        self.assertEqual(self.engine.create_session("new")["release"], release)
        self.engine.rollback("release-1")
        self.assertEqual(self.engine.create_session("third")["release"], "release-1")

    def test_stale_baseline_cannot_promote(self):
        ids = [self.engine.propose({"retrieval_limit": 2}, "author")["proposal_id"] for _ in range(2)]
        for pid in ids:
            self.engine.evaluate(pid)
            self.engine.approve(pid, "reviewer")
        self.engine.promote(ids[0])
        self.assert_fault("STALE_BASELINE", lambda: self.engine.promote(ids[1]))


class APITests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.server = Server(("127.0.0.1", 0), os.path.join(self.tmp.name, "api.sqlite3"),
                             {"customer-test-token": ("c1", "customer"), "other-customer-token": ("c2", "customer"), "author-test-token": ("a1", "author"),
                              "reviewer-test-token": ("r1", "reviewer"), "release-test-token": ("p1", "release")})
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.url = f"http://127.0.0.1:{self.server.server_port}"

    def tearDown(self):
        self.server.shutdown()
        self.thread.join()
        self.server.server_close()
        self.tmp.cleanup()

    def call(self, path, body=None, token="customer-test-token"):
        request = urllib.request.Request(self.url + path, data=json.dumps(body).encode() if body is not None else None,
                    headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(request) as response:
                return response.status, json.load(response)
        except urllib.error.HTTPError as error:
            return error.code, json.load(error)

    def test_http_auth_role_and_ownership(self):
        status, page = self.call_page("/")
        self.assertEqual(status, 200)
        self.assertIn("Synthetic data only", page)
        self.assertIn('id="collections"', page)
        self.assertEqual(self.call("/v1/sessions", {"channel": "chat", "synthetic": True}, "wrong")[0], 401)
        self.assertEqual(self.call("/v1/proposals", {"config": {"retrieval_limit": 2}})[0], 403)
        status, session = self.call("/v1/sessions", {"channel": "chat", "synthetic": True})
        self.assertEqual(status, 201)
        path = "/v1/sessions/" + session["session_id"]
        self.assertEqual(self.call(path, token="other-customer-token")[0], 404)
        self.assertEqual(self.call(path + "/consent", {"granted": True, "expected_version": 0})[0], 200)
        status, result = self.call(path + "/turns", {"turn_id": "http-1", "expected_version": 1, "channel": "chat", "input": {"text": "savings", "final": True}})
        self.assertEqual(status, 200)
        self.assertEqual(result["safety"]["reason_code"], "GROUNDED")

    def call_page(self, path):
        with urllib.request.urlopen(self.url + path) as response:
            return response.status, response.read().decode()

    def call_raw(self, path, data, content_type, token="customer-test-token", recording_consent=None):
        headers = {"Authorization": "Bearer " + token, "Content-Type": content_type}
        if recording_consent is not None:
            headers["X-Aegis-Recording-Consent"] = recording_consent
        request = urllib.request.Request(self.url + path, data=data, headers=headers)
        try:
            with urllib.request.urlopen(request) as response:
                return response.status, json.load(response)
        except urllib.error.HTTPError as error:
            return error.code, json.load(error)

    def test_voice_api_permissions_limits_and_missing_key(self):
        _, session = self.call("/v1/sessions", {"channel": "voice", "synthetic": True})
        path = f"/v1/sessions/{session['session_id']}"
        self.assertEqual(self.call(path + "/consent", {"granted": True, "expected_version": 0})[0], 200)
        audio_path = path + "/transcribe"
        with patch("ai_rm.server.openai_transcribe") as provider:
            self.assertEqual(self.call_raw(audio_path, b"x", "audio/webm", "author-test-token", "true")[0], 403)
            status, denied = self.call_raw(audio_path, b"x", "audio/webm", recording_consent="false")
            self.assertEqual((status, denied["error"]["code"]), (403, "RECORDING_CONSENT"))
            self.assertEqual(self.call_raw(audio_path, b"x", "text/plain", recording_consent="true")[0], 415)
            connection = http.client.HTTPConnection("127.0.0.1", self.server.server_port)
            connection.putrequest("POST", audio_path)
            connection.putheader("Authorization", "Bearer customer-test-token")
            connection.putheader("Content-Type", "audio/webm")
            connection.putheader("X-Aegis-Recording-Consent", "true")
            connection.putheader("Content-Length", str(4 * 1024 * 1024 + 1))
            connection.endheaders()
            response = connection.getresponse()
            status, too_large = response.status, json.loads(response.read())
            connection.close()
            self.assertEqual((status, too_large["error"]["code"]), (413, "AUDIO_SIZE"))
            with patch.dict(os.environ, {"OPENAI_API_KEY": ""}):
                status, unavailable = self.call_raw(audio_path, b"x", "audio/webm", recording_consent="true")
                self.assertEqual((status, unavailable["error"]["code"]), (503, "VOICE_UNAVAILABLE"))
                _, turn = self.call(path + "/turns", {"turn_id": "voice-grounded", "expected_version": 1,
                    "channel": "voice", "input": {"text": "Tell me about savings", "final": True}})
                status, unavailable = self.call(path + "/speech", {"turn_id": turn["turn_id"]})
                self.assertEqual((status, unavailable["error"]["code"]), (503, "VOICE_UNAVAILABLE"))
            provider.assert_not_called()

    def test_synthetic_only_and_bad_schema(self):
        self.assertEqual(self.call("/v1/sessions", {"channel": "chat", "synthetic": False})[0], 400)
        self.assertEqual(self.call("/v1/sessions", {"channel": "chat"})[0], 400)

    def test_http_governed_release(self):
        status, proposal = self.call("/v1/proposals", {"config": {"retrieval_limit": 2}}, "author-test-token")
        self.assertEqual(status, 201)
        path = "/v1/proposals/" + proposal["proposal_id"]
        self.assertEqual(self.call(path + "/approve", {}, "author-test-token")[0], 403)
        self.assertEqual(self.call(path + "/promote", {}, "release-test-token")[0], 409)
        status, report = self.call(path + "/evaluate", {}, "author-test-token")
        self.assertEqual(status, 200)
        self.assertTrue(report["passed"])
        self.assertEqual(self.call(path + "/approve", {}, "reviewer-test-token")[0], 200)
        self.assertEqual(self.call(path + "/promote", {}, "release-test-token")[0], 200)
        self.assertEqual(self.call("/v1/releases/rollback", {"release": "release-1"}, "release-test-token")[0], 200)


if __name__ == "__main__":
    unittest.main()
