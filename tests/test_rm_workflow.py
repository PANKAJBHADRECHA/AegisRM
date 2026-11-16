import json
import os
from unittest.mock import patch

from ai_rm.audio import fake_audio
from ai_rm.conversation import NOTICE
from ai_rm.drafting import context, proposal, validate
from ai_rm.engine import Fault
from ai_rm.jobs import Jobs
from ai_rm.operations import Operations
from ai_rm.providers import FakeProvider, reject_live_activation
from ai_rm.worker import run_once
from test_rm_conversation import RMCase


class StrictReducerTests(RMCase):
    def test_product_transition_rejected_before_opening_approval(self):
        self.activate()
        before = self.view()
        for text in ("I want to learn about savings", "summary then close", "no savings discussion"):
            with self.subTest(text=text):
                self.fault("STAGE_EVENT", lambda text=text: self.turn(text))
                after = self.view()
                self.assertEqual((after["state_version"], after["facts"], after["stage"]),
                                 (before["state_version"], before["facts"], "OPENING"))

    def test_ambiguous_input_still_fails_closed_before_opening(self):
        self.activate()
        before = self.view()
        result = self.turn("I want savings maybe")
        self.assertEqual(result["reason"], "UNSUPPORTED_OR_AMBIGUOUS")
        after = self.view()
        self.assertEqual((after["facts"], after["publications"], after["state_version"]),
                         (before["facts"], before["publications"], before["state_version"] + 1))

    def test_first_closure_is_preserved_and_later_stale_stops_are_idempotent(self):
        self.activate()
        self.approve()
        closed = self.turn("stop")
        self.assertEqual((closed["stage"], closed["reason"]), ("CLOSED", "STOP"))
        version = self.view()["state_version"]
        repeated = self.service.turn(self.sid, "customer", "customer", self.body(0, text="stop"))
        self.assertTrue(repeated["already_closed"])
        self.assertEqual(repeated["state_version"], version)
        withdrawal = self.service.consent(self.sid, "customer", "customer", self.body(0, granted=False, notice_version=NOTICE))
        self.assertTrue(withdrawal["already_closed"])
        self.assertEqual(withdrawal["state_version"], version)
        self.assertEqual(self.view()["closure_reason"], "STOP")

    def test_projection_exposes_reducer_derived_allowed_events(self):
        self.assertCountEqual(self.view("customer", "customer")["allowed_events"], ["stop", "withdraw", "consent"])
        self.activate()
        self.assertIn("approve", self.view()["allowed_events"])
        self.approve()
        customer = self.view("customer", "customer")
        self.assertIn("turn", customer["allowed_events"])
        self.assertNotIn("approve", customer["allowed_events"])
        self.turn("stop")
        self.assertCountEqual(self.view("customer", "customer")["allowed_events"], ["stop", "withdraw"])


class MediatorShadowTests(RMCase):
    def setUp(self):
        super().setUp()
        self.environment = patch.dict(os.environ, {"RM_PROVIDER_MODE": "offline", "RM_PROVIDER_KILL_SWITCH": "0"})
        self.environment.start()
        self.addCleanup(self.environment.stop)
        self.activate()
        self.approve()
        result = self.turn("I want to learn about savings")
        self.input_id = result["command_id"]

    def test_proposal_is_a_suggestion_that_matches_the_server_candidate(self):
        captured = context(self.service, self.sid, self.input_id, "I want to learn about savings")
        suggestion = proposal(captured)
        self.assertEqual(suggestion["schema_version"], "rm-mediator-proposal-v1")
        self.assertIs(suggestion["review_required"], True)
        validate(json.dumps(suggestion), captured)
        for field, value in (("review_required", False), ("binding", {**suggestion["binding"], "state_version": 99})):
            with self.subTest(field=field):
                tampered = {**suggestion, field: value}
                with self.assertRaises(Fault) as caught:
                    validate(json.dumps(tampered), captured)
                self.assertEqual(caught.exception.code, "PROPOSAL_REJECTED")

    def test_shadow_job_run_never_mutates_conversation_or_creates_publication(self):
        captured = context(self.service, self.sid, self.input_id, "I want to learn about savings")
        before = self.view()
        jobs = Jobs(self.service, FakeProvider())
        jobs.budgets.configure(10, 100, 100, "fake-fixture-v1")
        jobs.set_kill(False)
        job = jobs.submit(self.sid, "rm-one", "rm", "mediator-1", "text", 10, self.view()["state_version"], mediator=captured)
        self.assertEqual(jobs.run(job["id"])["status"], "SUCCEEDED")
        self.assertEqual(json.loads(jobs.get(job["id"])["result"])["schema_version"], "rm-mediator-proposal-v1")
        after = self.view()
        for key in ("facts", "publications", "state_version", "stage"):
            self.assertEqual(before[key], after[key])


class AudioContractTests(RMCase):
    def setUp(self):
        super().setUp()
        self.environment = patch.dict(os.environ, {"RM_PROVIDER_MODE": "offline", "RM_PROVIDER_KILL_SWITCH": "0"})
        self.environment.start()
        self.addCleanup(self.environment.stop)
        self.activate()
        self.approve()
        self.operations = Operations(self.service)
        self.jobs = self.operations.jobs
        self.jobs.budgets.configure(10, 100, 100, "fake-fixture-v1")
        self.jobs.set_kill(False)
        self.turn("I want to learn about savings")
        for key in ("topic", "purpose"):
            self.confirm(key)

    def record(self):
        return self.operations.audio.recording(self.sid, "customer", "customer", self.body(granted=True))

    def test_transcript_requires_exact_correction_before_submit(self):
        recording = self.record()
        upload = self.operations.audio.upload(self.sid, recording["recording_id"], "customer", "customer",
                                              "upload-1", self.view()["state_version"], fake_audio())
        self.assertEqual(run_once(self.service)[0]["status"], "SUCCEEDED")
        transcript = self.operations.audio.transcript(self.sid, self.transcript_id(upload), "customer", "customer")
        self.assertEqual((transcript["status"], transcript["confidence"], transcript["review_required"]),
                         ("PENDING_REVIEW", None, True))
        self.fault("TRANSCRIPT_CONFLICT", lambda: self.operations.audio.revise(
            self.sid, transcript["id"], "customer", "customer",
            self.body(revision=transcript["revision"], text_hash="wrong"), submit=True))
        revised = self.operations.audio.revise(self.sid, transcript["id"], "customer", "customer",
                                               self.body(revision=transcript["revision"], text="I want to learn about deposit"), submit=False)
        self.assertEqual(revised["revision"], transcript["revision"] + 1)
        submitted = self.operations.audio.revise(self.sid, transcript["id"], "customer", "customer",
                                                 self.body(revision=revised["revision"], text_hash=revised["text_hash"]), submit=True)
        self.assertEqual(submitted["status"], "ACTIVE")
        self.assertIn("topic", [fact["key"] for fact in self.view()["facts"] if fact["status"] == "PENDING"])

    def test_playback_refuses_to_speak_after_stop_and_is_discarded(self):
        publication = self.approve()["publication_id"]
        with patch.dict(os.environ, {"RM_PROVIDER_MODE": "offline", "RM_PROVIDER_KILL_SWITCH": "0"}):
            job = self.jobs.submit(self.sid, "rm-one", "rm", "tts-1", "tts", 10, self.view()["state_version"], publication_id=publication)
            self.assertEqual(run_once(self.service)[0]["status"], "SUCCEEDED")
        playback = self.operations.audio.authorize_playback(self.sid, "customer", "customer", self.body(job_id=job["id"]))
        self.operations.audio.playback(self.sid, playback["playback_id"], "customer", "customer", start=True)
        self.turn("stop")
        self.assertEqual(self.operations.audio.playback(self.sid, playback["playback_id"], "customer", "customer")["status"], "CANCELLED")
        self.fault("SESSION_GATED", lambda: self.operations.audio.authorize_playback(
            self.sid, "customer", "customer", self.body(self.view()["state_version"], job_id=job["id"])))

    def transcript_id(self, upload):
        return self.operations.db.execute("SELECT id FROM rm_transcripts WHERE recording_id=?", (upload["recording_id"],)).fetchone()[0]


class WorkerAndActivationTests(RMCase):
    def setUp(self):
        super().setUp()
        self.environment = patch.dict(os.environ, {"RM_PROVIDER_MODE": "offline", "RM_PROVIDER_KILL_SWITCH": "0"})
        self.environment.start()
        self.addCleanup(self.environment.stop)
        self.activate()
        self.approve()

    def test_worker_recovers_and_queues_offline_only(self):
        jobs = Jobs(self.service, FakeProvider())
        jobs.budgets.configure(10, 100, 100, "fake-fixture-v1")
        jobs.set_kill(False)
        jobs.submit(self.sid, "rm-one", "rm", "worker-1", "text", 10, self.view()["state_version"])
        completed = run_once(self.service)
        self.assertEqual(completed[0]["status"], "SUCCEEDED")

    def test_operations_routes_expose_scoped_jobs_budget_and_receipts(self):
        operations = Operations(self.service)
        operations.jobs.budgets.configure(10, 100, 100, "fake-fixture-v1")
        operations.jobs.set_kill(False)
        version = self.view()["state_version"]
        job = operations.jobs.submit(self.sid, "rm-one", "rm", "route-1", "text", 10, version)
        status, listing = operations.route("GET", "/v1/rm/sessions/" + self.sid + "/jobs", "rm-one", "rm", {})
        self.assertEqual((status, [item["id"] for item in listing["jobs"]]), (200, [job["id"]]))
        self.assertEqual(listing["jobs"][0]["live_ready"], False)
        self.fault("NOT_FOUND", lambda: operations.route("GET", "/v1/rm/sessions/" + self.sid + "/jobs", "rm-two", "rm", {}))
        self.assertEqual(operations.route("GET", "/v1/rm/sessions/" + self.sid + "/budget", "customer", "customer", {})[1]["unit"], "fake_microcredits")
        missing = operations.receipt(self.sid, "rm-one", "missing-command")
        self.assertEqual((missing["status"], missing["safe_to_recreate"]), ("NOT_OBSERVED", False))
        status, controls = operations.route("GET", "/v1/rm/provider-controls", "operator", "operator", {})
        self.assertEqual((status, controls["paid_activation"]), (200, "BLOCKED"))
        self.fault("FORBIDDEN", lambda: operations.route("GET", "/v1/rm/provider-controls", "rm-one", "rm", {}))

    def test_operator_run_route_uses_worker_and_keeps_paid_path_blocked(self):
        operations = Operations(self.service)
        operations.jobs.budgets.configure(10, 100, 100, "fake-fixture-v1")
        operations.jobs.set_kill(False)
        status, result = operations.route("POST", "/v1/rm/provider-controls/run", "operator", "operator",
                                          {"command_id": "run-1", "expected_version": 0})
        self.assertEqual((status, result["offline_only"]), (200, True))

    def test_paid_activation_stays_blocked_with_placeholder_key(self):
        with patch("urllib.request.urlopen") as network:
            for key in (None, "NONFUNCTIONAL_PLACEHOLDER_DO_NOT_USE", "sk-your-key", "replace-me"):
                self.fault("PLACEHOLDER_KEY", lambda key=key: reject_live_activation(key))
            self.fault("LIVE_NOT_READY", lambda: reject_live_activation("synthetic-test-credential"))
            network.assert_not_called()
