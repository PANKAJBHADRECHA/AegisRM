import os
import urllib.request
from unittest.mock import patch

from ai_rm.conversation import NOTICE
import test_engine as fixture


class RMApiTests(fixture.unittest.TestCase):
    call = fixture.APITests.call
    call_raw = fixture.APITests.call_raw
    tearDown = fixture.APITests.tearDown

    def setUp(self):
        fixture.APITests.setUp(self)
        self.server.capabilities.update(rm=True, audio=False, text=False)
        self.server.identities.update({"rm-test-token": ("rm-one", "rm"), "second-rm-token": ("rm-two", "rm"),
                                       "operator-token": ("operator", "operator")})
        self.sequence = 0

    def body(self, version=0, **extra):
        self.sequence += 1
        return {"command_id": "api-" + str(self.sequence), "expected_version": version, **extra}

    def create(self):
        status, result = self.call("/v1/rm/sessions", self.body(synthetic=True, scenario="syn-learning-01"))
        self.assertEqual(status, 201)
        return "/v1/rm/sessions/" + result["session_id"]

    def get(self, path, token="customer-test-token"):
        status, result = self.call(path, token=token)
        self.assertEqual(status, 200)
        return result

    def command(self, path, suffix, token="customer-test-token", **extra):
        state = self.get(path, token)
        status, result = self.call(path + suffix, self.body(state["state_version"], **extra), token)
        self.assertEqual(status, 200, result)
        return result

    def approve(self, path):
        state = self.get(path, "rm-test-token")
        draft = next(item for item in state["drafts"] if item["status"] == "PENDING_REVIEW")
        return self.command(path, "/drafts/" + draft["id"] + "/approve", "rm-test-token")

    def test_flag_off_authenticated_scenarios_and_keyless_default(self):
        self.assertEqual(self.call("/v1/rm/scenarios", token="bad")[0], 401)
        self.assertEqual(self.call("/v1/rm/scenarios", token="operator-token")[0], 403)
        self.assertEqual(self.get("/v1/rm/scenarios")["scenarios"][0]["id"], "syn-learning-01")
        self.server.capabilities["rm"] = False
        self.assertEqual(self.call("/v1/rm/scenarios")[0], 404)
        with patch.dict(os.environ, {"OPENAI_API_KEY": "synthetic-key"}), patch("ai_rm.server.openai_speech") as speech, patch("ai_rm.server.openai_transcribe") as transcribe:
            health = self.get("/health")
            self.assertFalse(health["voice_enabled"])
            _, session = self.call("/v1/sessions", {"synthetic": True, "channel": "voice"})
            legacy = "/v1/sessions/" + session["session_id"]
            self.call(legacy + "/consent", {"granted": True, "expected_version": 0})
            status, unavailable = self.call_raw(legacy + "/transcribe", b"x", "audio/webm", recording_consent="true")
            self.assertEqual((status, unavailable["error"]["code"]), (503, "VOICE_UNAVAILABLE"))
            self.assertEqual(self.call(legacy + "/speech", {"turn_id": "none"})[0], 503)
            speech.assert_not_called()
            transcribe.assert_not_called()

    def test_owner_assignment_and_role_isolation(self):
        path = self.create()
        for token in ("other-customer-token", "second-rm-token", "author-test-token", "operator-token"):
            self.assertEqual(self.call(path, token=token)[0], 404)
        self.assertEqual(len(self.get("/v1/rm/sessions", "rm-test-token")["sessions"]), 1)
        self.assertEqual(self.get("/v1/rm/sessions", "second-rm-token")["sessions"], [])
        self.assertEqual(self.call("/v1/rm/sessions", self.body(synthetic=True, scenario="syn-learning-01", assigned_rm="rm-two"))[0], 400)
        self.assertEqual(self.call("/v1/rm/sessions", self.body(synthetic=True, scenario="syn-learning-01"), "rm-test-token")[0], 403)
        self.assertEqual(self.call("/v1/collections/cases", token="rm-test-token")[0], 403)
        self.assertEqual(self.call(path + "/consent", self.body(granted=True, notice_version=NOTICE), "rm-test-token")[0], 403)

    def test_legacy_turn_consent_and_voice_cannot_bypass_review(self):
        path = self.create()
        self.command(path, "/consent", granted=True, notice_version=NOTICE)
        sid = path.rsplit("/", 1)[1]
        legacy = "/v1/sessions/" + sid
        with patch.dict(os.environ, {"OPENAI_API_KEY": "synthetic-key"}), patch("ai_rm.server.openai_speech") as speech, patch("ai_rm.server.openai_transcribe") as transcribe:
            self.server.capabilities["audio"] = True
            operations = [self.call(legacy + "/turns", {"turn_id": "bypass", "expected_version": 1, "channel": "chat", "input": {"text": "savings", "final": True}}),
                          self.call(legacy + "/consent", {"granted": True, "expected_version": 1}),
                          self.call(legacy + "/speech", {"turn_id": "bypass"}),
                          self.call_raw(legacy + "/transcribe", b"x", "audio/webm", recording_consent="true")]
            for status, result in operations:
                self.assertEqual((status, result["error"]["code"]), (409, "RM_ROUTE_REQUIRED"))
            speech.assert_not_called()
            transcribe.assert_not_called()
        self.assertEqual(self.get(path)["publications"], [])

    def test_alex_api_end_to_end_with_exact_retry_and_customer_visibility(self):
        path = self.create()
        self.command(path, "/consent", granted=True, notice_version=NOTICE)
        self.approve(path)
        self.command(path, "/turns", text="I'd like to understand a credit card, not apply.")
        for key in ("topic", "purpose"):
            fact = next(item for item in self.get(path)["facts"] if item["key"] == key and item["status"] == "PENDING")
            self.command(path, "/facts/" + fact["id"] + "/confirm", value=fact["value"], discussion_permission=True)
        self.assertEqual(len(self.get(path)["publications"]), 1)
        self.approve(path)
        self.assertEqual(self.get(path)["publications"][-1]["envelope"]["outcome"], "NO_MATCH")
        self.command(path, "/turns", text="Actually I meant savings. No card discussion.")
        fact = next(item for item in self.get(path)["facts"] if item["key"] == "topic" and item["status"] == "PENDING")
        self.command(path, "/facts/" + fact["id"] + "/confirm", value="savings", discussion_permission=True)
        self.approve(path)
        state = self.get(path)
        body = self.body(state["state_version"], text="summary then close")
        first = self.call(path + "/turns", body)
        self.assertEqual(self.call(path + "/turns", body), first)
        self.assertEqual(self.call(path + "/turns", {**body, "text": "stop"})[0], 409)
        self.approve(path)
        self.approve(path)
        self.assertEqual((self.get(path)["stage"], len(self.get(path)["publications"])), ("CLOSED", 5))
        self.assertEqual(self.call(path + "/turns", self.body(self.get(path)["state_version"], text="hello"))[0], 409)

    def test_strict_schema_and_no_arbitrary_assignment(self):
        for fields in ({"synthetic": False, "scenario": "syn-learning-01"}, {"synthetic": True, "scenario": "real-customer"}):
            self.assertEqual(self.call("/v1/rm/sessions", self.body(**fields))[0], 400)
        path = self.create()
        self.assertEqual(self.call(path + "/consent", self.body(granted="true", notice_version=NOTICE))[0], 400)
        self.assertEqual(self.call(path + "/turns", self.body(text="savings", facts={"income": 100}))[0], 400)
        self.assertEqual(self.call(path + "/reassign", self.body(assigned_rm="rm-two"))[0], 403)

    def test_governance_api_separates_response_and_release_roles(self):
        status, release = self.call("/v1/rm/releases", self.body(), "author-test-token")
        self.assertEqual(status, 201)
        path = "/v1/rm/releases/" + release["release"]
        self.assertEqual(self.call(path + "/evaluate", self.body(), "author-test-token")[0], 200)
        self.assertEqual(self.call(path + "/approve", self.body(1), "rm-test-token")[0], 403)
        self.assertEqual(self.call(path + "/approve", self.body(1), "reviewer-test-token")[0], 200)
        self.assertEqual(self.call(path + "/promote", self.body(2), "release-test-token")[0], 200)

    def test_workbench_assets_and_legacy_labs_are_available_without_provider(self):
        with patch("ai_rm.server.openai_speech") as speech, patch("ai_rm.server.openai_transcribe") as transcribe:
            for path, marker, content_type in (("/rm", "Approved customer messages", "text/html"),
                                               ("/rm.js", "renderDrafts", "text/javascript"),
                                               ("/rm-client.js", "class RMClient", "text/javascript"),
                                               ("/rm.css", "@media", "text/css"),
                                               ("/", 'id="collections"', "text/html")):
                with fixture.urllib.request.urlopen(self.url + path) as response:
                    self.assertIn(marker, response.read().decode())
                    self.assertIn(content_type, response.headers["Content-Type"])
                    self.assertEqual(response.headers["Cache-Control"], "no-store")
                    self.assertEqual(response.headers["X-Content-Type-Options"], "nosniff")
            speech.assert_not_called()
            transcribe.assert_not_called()

    def test_workbench_customer_projection_review_edit_and_exact_retry(self):
        path = self.create()
        self.command(path, "/consent", granted=True, notice_version=NOTICE)
        customer = self.get(path)
        self.assertEqual(customer["publications"], [])
        self.assertNotIn("envelope", customer["drafts"][0])
        state = self.get(path, "rm-test-token")
        draft = state["drafts"][0]
        envelope = draft["envelope"]
        envelope["blocks"].reverse()
        envelope["text"] = "\n\n".join(state["manifest"]["blocks"][block] for block in envelope["blocks"])
        self.command(path, "/drafts/" + draft["id"] + "/edit", "rm-test-token", envelope=envelope)
        self.command(path, "/drafts/" + draft["id"] + "/validate", "rm-test-token", envelope=envelope)
        state = self.get(path, "rm-test-token")
        body = self.body(state["state_version"])
        route = path + "/drafts/" + draft["id"] + "/approve"
        first = self.call(route, body, "rm-test-token")
        self.assertEqual(first[0], 200)
        self.assertEqual(self.call(route, body, "rm-test-token"), first)
        self.assertEqual(self.get(path)["publications"][0]["text"], envelope["text"])
        self.assertEqual(len(self.get(path)["publications"]), 1)
        self.assertEqual(self.call(path, token="second-rm-token")[0], 404)

    def test_offline_operations_routes_drive_workbench_controls(self):
        from ai_rm.audio import fake_audio
        with patch.dict(os.environ, {"RM_PROVIDER_MODE": "offline", "RM_PROVIDER_KILL_SWITCH": "0"}):
            path = self.create()
            self.command(path, "/consent", granted=True, notice_version=NOTICE)
            self.approve(path)
            sid = path.rsplit("/", 1)[1]
            status, controls = self.call("/v1/rm/provider-controls", token="operator-token")
            self.assertEqual((status, controls["paid_activation"], controls["budget"]["unit"]), (200, "BLOCKED", "fake_microcredits"))
            self.assertEqual(self.call("/v1/rm/provider-controls", token="rm-test-token")[0], 403)
            self.assertEqual(self.call("/v1/rm/provider-controls/configure", self.body(0, call_limit=10, session_limit=100, day_limit=100, pricing_version="fake-api"), "operator-token")[0], 200)
            self.assertEqual(self.call("/v1/rm/provider-controls/kill", self.body(0, enabled=False), "operator-token")[0], 200)
            state = self.get(path, "rm-test-token")
            self.assertIn("approve", state["allowed_events"])
            customer_state = self.get(path)
            self.assertIn("turn", customer_state["allowed_events"])
            self.assertNotIn("approve", customer_state["allowed_events"])
            self.assertEqual(self.get(path + "/jobs", "rm-test-token")["jobs"], [])
            self.assertEqual(self.get(path + "/budget")["unit"], "fake_microcredits")
            self.assertEqual(self.call(path + "/jobs", self.body(state["state_version"], kind="text", input_id="none", text="savings"), "rm-test-token")[0], 409)
            self.assertEqual(self.call(path + "/jobs", self.body(state["state_version"], kind="tts", publication_id=customer_state["publications"][0]["id"]), "rm-test-token")[0], 202)
            self.assertEqual(self.call("/v1/rm/provider-controls/run", self.body(0), "operator-token")[0], 200)
            jobs = self.get(path + "/jobs", "rm-test-token")["jobs"]
            self.assertEqual(jobs[-1]["kind"], "tts")
            self.assertEqual(jobs[-1]["accounting"]["unit"], "fake_microcredits")
            recording = self.call(path + "/recordings", self.body(customer_state["state_version"], granted=True))
            self.assertEqual(recording[0], 201)
            recording_id = recording[1]["recording_id"]
            upload = urllib.request.Request(self.url + path + "/recordings/" + recording_id + "/upload", data=fake_audio(),
                        headers={"Authorization": "Bearer customer-test-token", "Content-Type": "audio/wav",
                                 "X-RM-Command-ID": "api-upload-1", "X-RM-Expected-Version": str(self.get(path)["state_version"])})
            with urllib.request.urlopen(upload) as response:
                self.assertEqual(response.status, 202)
            self.call("/v1/rm/provider-controls/run", self.body(0), "operator-token")
            transcript_id = next(job["transcript_id"] for job in self.get(path + "/jobs")["jobs"] if job.get("transcript_id"))
            transcript = self.get(path + "/transcripts/" + transcript_id)
            self.assertEqual((transcript["status"], transcript["confidence"], transcript["review_required"]), ("PENDING_REVIEW", None, True))
