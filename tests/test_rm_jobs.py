from datetime import timedelta
import json
import os
import sqlite3
import threading
from unittest.mock import patch

from ai_rm.conversation import Conversation
from ai_rm.engine import Engine, Fault
from ai_rm.jobs import Jobs
from ai_rm.migrations import VERSION, backup, migrate
from ai_rm.providers import DisabledAdapter, FakeProvider, offline_enabled, reject_live_activation
from ai_rm.server import openai_speech, openai_transcribe
from test_rm_conversation import RMCase


class JobTests(RMCase):
    def setUp(self):
        super().setUp()
        self.environment = patch.dict(os.environ, {"RM_PROVIDER_MODE": "offline", "RM_PROVIDER_KILL_SWITCH": "0"})
        self.environment.start()
        self.addCleanup(self.environment.stop)
        self.network = patch("urllib.request.urlopen", side_effect=AssertionError("Offline tests must not use the network"))
        network = self.network.start()
        self.addCleanup(self.network.stop)
        self.addCleanup(network.assert_not_called)
        self.ready()
        self.provider = FakeProvider(actual_units=3)
        self.jobs = Jobs(self.service, self.provider)
        self.jobs.budgets.configure(10, 100, 100, "fake-fixture-v1")
        self.jobs.set_kill(False)

    def submit(self, request_id="job-one", kind="text", maximum=10, **extra):
        return self.jobs.submit(self.sid, "customer" if kind == "asr" else "rm-one", "customer" if kind == "asr" else "rm",
                                request_id, kind, maximum, self.view()["state_version"], **extra)

    def new_session(self, suffix):
        sid = self.service.create("customer-" + suffix, "customer", {"command_id": "create-" + suffix, "expected_version": 0,
                                  "synthetic": True, "scenario": "syn-learning-01"})["session_id"]
        self.service.consent(sid, "customer-" + suffix, "customer", {"command_id": "consent-" + suffix, "expected_version": 0,
                             "granted": True, "notice_version": self.view()["notice_version"]})
        return sid

    def test_provider_migration_and_backup_keep_jobs_holds_and_legacy_data(self):
        job = self.submit()
        migrate(self.engine.db)
        self.assertEqual(self.engine.db.execute("SELECT MAX(version) FROM rm_schema").fetchone()[0], VERSION)
        path = os.path.join(self.tmp.name, "backup.db")
        backup(self.engine.db, path)
        restored = Engine(path)
        try:
            service = Conversation(restored, ("rm-one",), clock=lambda: self.at)
            jobs = Jobs(service, FakeProvider())
            self.assertEqual(jobs.get(job["id"]), job)
            self.assertEqual(jobs.budgets.snapshot()["held"], 10)
            self.assertEqual(service.projection(self.sid, "rm-one", "rm")["facts"], self.view()["facts"])
            self.assertTrue(restored.verify_audit())
        finally:
            restored.close()

    def test_shared_concurrency_and_uncertain_day_carryover(self):
        self.jobs.budgets.configure(10, 100, 30, "fake-shared")
        first = self.submit()
        second_sid = self.new_session("second")
        second = self.jobs.submit(second_sid, "rm-one", "rm", "second-job", "text", 10, 1)
        third_sid = self.new_session("third")
        third = self.jobs.submit(third_sid, "rm-one", "rm", "third-job", "text", 10, 1)
        for job in (first, second):
            self.engine.db.execute("UPDATE rm_jobs SET status='DISPATCHING' WHERE id=?", (job["id"],))
        self.fault("JOB_BUSY", lambda: self.jobs.run(third["id"]))
        self.assertEqual(self.provider.calls, 0)
        self.at += timedelta(days=1)
        self.jobs.recover()
        self.assertEqual(self.jobs.budgets.snapshot()["held"], 20)
        fourth_sid = self.new_session("fourth")
        fourth = self.jobs.submit(fourth_sid, "rm-one", "rm", "fourth-job", "text", 10, 1)
        fifth_sid = self.new_session("fifth")
        self.fault("BUDGET_EXHAUSTED", lambda: self.jobs.submit(fifth_sid, "rm-one", "rm", "fifth-job", "text", 10, 1))
        self.fault("JOB_BUSY", lambda: self.jobs.run(fourth["id"]))
        self.assertEqual(self.jobs.budgets.snapshot()["held"], 30)

    def test_attempt_limits_remain_after_cancellation(self):
        for number in range(4):
            job = self.submit("limited-" + str(number))
            self.jobs.cancel(job["id"], "customer", "customer")
        self.fault("JOB_LIMIT", lambda: self.submit("fifth"))
        for number in range(16):
            sid = self.new_session("limit-" + str(number))
            job = self.jobs.submit(sid, "rm-one", "rm", "identity-" + str(number), "text", 1, 1)
            self.jobs.cancel(job["id"], "rm-one", "rm")
        sid = self.new_session("blocked-identity")
        self.fault("JOB_LIMIT", lambda: self.jobs.submit(sid, "rm-one", "rm", "twenty-one", "text", 1, 1))
        self.assertEqual(self.provider.calls, 0)

    def test_shared_day_attempt_limit_across_customer_identities(self):
        for number in range(50):
            suffix = "daily-" + str(number)
            sid = self.new_session(suffix)
            job = self.jobs.submit(sid, "customer-" + suffix, "customer", suffix, "asr", 1, 1, duration_ms=1, recording_consent=True)
            self.jobs.cancel(job["id"], "customer-" + suffix, "customer")
        sid = self.new_session("daily-blocked")
        self.fault("JOB_LIMIT", lambda: self.jobs.submit(sid, "customer-daily-blocked", "customer", "fifty-one", "asr", 1, 1,
                                                        duration_ms=1, recording_consent=True))

    def test_result_is_hidden_after_evidence_revocation_or_dependency_change(self):
        version = self.view()["state_version"]
        job = self.submit()
        self.assertEqual(self.jobs.run(job["id"])["status"], "SUCCEEDED")
        self.engine.db.execute("INSERT INTO rm_revocations VALUES('demo-savings','1','reviewer',?)", (self.at.isoformat(),))
        self.assertIsNone(self.jobs.get(job["id"])["result"])
        self.assertIsNone(self.jobs.submit(self.sid, "rm-one", "rm", "job-one", "text", 10, version)["result"])

    def test_current_workflow_migration_failure_rolls_back_atomically(self):
        # Simulate a database that still needs the newest (workflow) migration.
        for table in ("rm_playbacks", "rm_transcripts", "rm_recordings", "rm_inputs", "rm_runtime"):
            self.engine.db.execute("DROP TABLE " + table)
        self.engine.db.execute("DELETE FROM rm_schema WHERE version=3")
        with patch("ai_rm.migrations.WORKFLOW_STATEMENTS", ("CREATE TABLE partial_workflow(id TEXT)", "INVALID SQL")):
            with self.assertRaises(sqlite3.OperationalError):
                migrate(self.engine.db)
        self.assertIsNone(self.engine.db.execute("SELECT name FROM sqlite_master WHERE name='partial_workflow'").fetchone())
        self.assertEqual(self.engine.db.execute("SELECT MAX(version) FROM rm_schema").fetchone()[0], 2)
        migrate(self.engine.db)
        self.assertEqual(self.engine.db.execute("SELECT MAX(version) FROM rm_schema").fetchone()[0], VERSION)
        self.assertEqual(self.view()["status"], "ACTIVE")
        self.assertIsNotNone(self.engine.db.execute("SELECT name FROM sqlite_master WHERE name='rm_playbacks'").fetchone())

    def test_reassignment_cancels_old_rm_job_and_invalidates_exact_retry(self):
        job = self.submit()
        self.service.reassign(self.sid, "release", "release", self.body(assigned_rm="rm-two"))
        self.assertEqual(self.jobs.get(job["id"])["status"], "CANCELLED")
        self.fault("NOT_FOUND", lambda: self.jobs.submit(self.sid, "rm-one", "rm", "job-one", "text", 10, 0))
        self.assertEqual(self.jobs.budgets.snapshot()["held"], 0)

    def test_shadow_result_exact_retry_no_publication_or_fact_mutation(self):
        before = self.view()
        job = self.submit()
        self.assertEqual(self.submit()["id"], job["id"])
        result = self.jobs.run(job["id"])
        self.assertEqual(result["status"], "SUCCEEDED")
        self.assertEqual(self.jobs.run(job["id"]), result)
        self.assertEqual(self.submit(), result)
        self.assertEqual(self.provider.calls, 1)
        self.assertEqual(self.jobs.budgets.snapshot(), {"unit": "fake_microcredits", "held": 0, "reported": 3, "live_ready": False})
        after = self.view()
        for key in ("facts", "publications", "drafts", "state_version"):
            self.assertEqual(before[key], after[key])
        self.assertTrue(self.engine.verify_audit())
        self.fault("IDEMPOTENCY_CONFLICT", lambda: self.submit(maximum=9))

    def test_shared_text_asr_tts_allowance_and_approval(self):
        self.approve()
        publication = self.view()["publications"][-1]["id"]
        for request_id, kind, extra in (("text", "text", {}), ("asr", "asr", {"duration_ms": 30000, "recording_consent": True}),
                                        ("tts", "tts", {"publication_id": publication})):
            job = self.submit(request_id, kind, **extra)
            result = self.jobs.run(job["id"])
            self.assertEqual(result["status"], "SUCCEEDED")
            if kind == "asr":
                self.assertIsNone(json.loads(result["result"])["confidence"])
                self.assertTrue(json.loads(result["result"])["review_required"])
        self.assertEqual(self.jobs.budgets.snapshot()["reported"], 9)
        self.fault("AUDIO_BOUNDS", lambda: self.submit("bad-tts", "tts", publication_id="missing"))
        self.fault("AUDIO_BOUNDS", lambda: self.submit("bad-asr", "asr", duration_ms=None, recording_consent=True))
        self.fault("AUDIO_BOUNDS", lambda: self.submit("bad-asr", "asr", duration_ms=30001, recording_consent=True))
        self.fault("AUDIO_BOUNDS", lambda: self.submit("bad-asr", "asr", duration_ms=1, recording_consent=False))

    def test_authentication_and_one_session_lease(self):
        self.fault("NOT_FOUND", lambda: self.jobs.submit(self.sid, "rm-two", "rm", "wrong", "text", 10, self.view()["state_version"]))
        self.fault("FORBIDDEN", lambda: self.jobs.submit(self.sid, "customer", "customer", "wrong", "text", 10, self.view()["state_version"]))
        job = self.submit()
        self.fault("JOB_BUSY", lambda: self.submit("second"))
        self.fault("NOT_FOUND", lambda: self.jobs.cancel(job["id"], "rm-two", "rm"))
        self.jobs.cancel(job["id"], "customer", "customer")
        self.assertEqual(self.jobs.run(job["id"])["status"], "CANCELLED")
        self.assertEqual(self.provider.calls, 0)
        self.assertEqual(self.jobs.budgets.snapshot()["held"], 0)

    def test_fixed_point_caps_and_configuration_are_fail_closed(self):
        for amount in (0, 11, True, 1.2, -1):
            with self.subTest(amount=amount), self.assertRaises(Fault):
                self.submit(maximum=amount)
        self.jobs.budgets.configure(10, 10, 100, "fake-fixture-v1")
        self.jobs.run(self.submit()["id"])
        self.fault("BUDGET_EXHAUSTED", lambda: self.submit("second"))
        self.fault("BUDGET_LOCKED", lambda: self.jobs.budgets.configure(10, 100, 100, "fake-fixture-v1"))
        self.assertEqual(self.engine.db.execute("SELECT COUNT(*) FROM rm_jobs").fetchone()[0], 1)

    def test_zero_allowance_and_unknown_pricing(self):
        self.jobs.budgets.configure(0, 0, 0, "fake-zero")
        self.fault("BUDGET_EXHAUSTED", lambda: self.submit())
        self.fault("PRICING_REQUIRED", lambda: self.jobs.budgets.configure(1, 1, 1, ""))
        self.fault("PRICING_REQUIRED", lambda: self.jobs.budgets.configure(1, 1, 1, "live-usd"))

    def test_timeout_retains_hold_across_restart_and_day_boundary(self):
        job = self.submit()
        with patch.object(self.provider, "generate", side_effect=TimeoutError("secret must not persist")) as generate:
            self.assertEqual(self.jobs.run(job["id"])["status"], "UNCERTAIN")
            self.jobs.run(job["id"])
            generate.assert_called_once()
        self.at += timedelta(days=1)
        self.engine.close()
        self.engine = Engine(self.path)
        self.service = Conversation(self.engine, ("rm-one", "rm-two"), "rm-one", lambda: self.at)
        self.jobs = Jobs(self.service, self.provider)
        self.jobs.recover()
        self.assertEqual(self.jobs.get(job["id"])["status"], "UNCERTAIN")
        self.assertEqual(self.jobs.budgets.snapshot()["held"], 10)
        self.assertNotIn("secret", str(self.jobs.get(job["id"])))
        self.jobs.reconcile(job["id"], 4, "fake-invoice-1")
        self.jobs.reconcile(job["id"], 4, "fake-invoice-1")
        self.fault("RECONCILIATION_CONFLICT", lambda: self.jobs.reconcile(job["id"], 0, "different"))
        self.assertEqual(self.jobs.budgets.snapshot()["reported"], 4)
        self.assertEqual(self.jobs.budgets.snapshot()["held"], 0)

    def test_crash_recovery_before_and_after_dispatch(self):
        job = self.submit()
        self.at += timedelta(seconds=21)
        self.jobs.recover()
        self.assertEqual(self.jobs.get(job["id"])["status"], "CANCELLED")
        self.assertEqual(self.jobs.budgets.snapshot()["held"], 0)
        job = self.submit("after")
        self.engine.db.execute("UPDATE rm_jobs SET status='DISPATCHING',dispatched=? WHERE id=?", (self.at.timestamp(), job["id"]))
        self.at += timedelta(seconds=21)
        self.jobs.recover()
        self.assertEqual(self.jobs.run(job["id"])["status"], "UNCERTAIN")
        self.assertEqual(self.jobs.budgets.snapshot()["held"], 10)
        self.assertEqual(self.provider.calls, 0)

    def test_withdrawal_during_dispatch_leaves_writer_free_and_discards_result(self):
        job = self.submit()
        def respond(context, deadline):
            self.assertFalse(self.engine.db.in_transaction)
            other = Engine(self.path)
            try:
                service = Conversation(other, ("rm-one",), clock=lambda: self.at)
                service.consent(self.sid, "customer", "customer", self.body(granted=False, notice_version=self.view()["notice_version"]))
                self.assertEqual(self.jobs.get(job["id"])["status"], "UNCERTAIN")
                self.assertEqual(self.jobs.budgets.snapshot()["held"], 10)
            finally:
                other.close()
            return {"result": context["expected"], "actual_units": 3}
        with patch.object(self.provider, "generate", side_effect=respond):
            result = self.jobs.run(job["id"])
        self.assertEqual(result["status"], "DISCARDED")
        self.assertIsNone(result["result"])
        self.assertEqual(self.jobs.budgets.snapshot()["reported"], 3)

    def test_stop_before_dispatch_releases_reservation(self):
        job = self.submit()
        self.turn("stop")
        self.assertEqual(self.jobs.run(job["id"])["status"], "CANCELLED")
        self.assertEqual(self.provider.calls, 0)
        self.assertEqual(self.jobs.budgets.snapshot()["held"], 0)

    def test_late_result_and_unsupported_wording_never_publish(self):
        job = self.submit()
        def delayed(context, deadline):
            self.at += timedelta(seconds=21)
            return {"result": context["expected"], "actual_units": 2}
        with patch.object(self.provider, "generate", side_effect=delayed):
            self.assertEqual(self.jobs.run(job["id"])["status"], "DISCARDED")
        self.provider.response = {"text": "Guaranteed approval with no fees"}
        result = self.jobs.run(self.submit("unsafe")["id"])
        self.assertEqual(result["status"], "DISCARDED")
        self.assertIsNone(result["result"])
        self.provider.response = {"text": "x" * 4001}
        result = self.jobs.run(self.submit("oversized")["id"])
        self.assertEqual(result["status"], "DISCARDED")
        self.assertIsNone(result["result"])

    def test_evidence_revocation_prevents_dispatch(self):
        job = self.submit()
        self.engine.db.execute("INSERT INTO rm_revocations VALUES('demo-savings','1','reviewer',?)", (self.at.isoformat(),))
        self.assertEqual(self.jobs.run(job["id"])["status"], "CANCELLED")
        self.assertEqual(self.provider.calls, 0)

    def test_kill_switch_cancels_queued_and_holds_dispatched(self):
        job = self.submit()
        self.jobs.set_kill(True)
        self.assertEqual(self.jobs.get(job["id"])["status"], "CANCELLED")
        self.fault("PROVIDER_DISABLED", lambda: self.submit("disabled"))
        self.jobs.set_kill(False)
        job = self.submit("dispatched")
        def respond(context, deadline):
            self.jobs.set_kill(True)
            raise TimeoutError()
        with patch.object(self.provider, "generate", side_effect=respond):
            self.assertEqual(self.jobs.run(job["id"])["status"], "UNCERTAIN")
        self.assertEqual(self.jobs.budgets.snapshot()["held"], 10)

    def test_overrun_is_recorded_and_trips_kill(self):
        self.provider.actual_units = 11
        self.assertEqual(self.jobs.run(self.submit()["id"])["status"], "DISCARDED")
        self.assertEqual(self.jobs.budgets.snapshot()["reported"], 11)
        self.fault("PROVIDER_DISABLED", lambda: self.submit("overrun"))

    def test_unknown_usage_keeps_full_reservation(self):
        for number, usage in enumerate((None, -1, 1.5)):
            job = self.submit("unknown-" + str(number))
            with patch.object(self.provider, "generate", return_value={"result": {}, "actual_units": usage}):
                self.assertEqual(self.jobs.run(job["id"])["status"], "UNCERTAIN")
            self.assertEqual(self.jobs.budgets.snapshot()["held"], 10)
            self.jobs.reconcile(job["id"], 0, "fake-confirmed-no-charge-" + str(number))
        self.fault("PROVIDER_DISABLED", lambda: self.submit("breaker"))
        self.at += timedelta(seconds=301)
        self.assertEqual(self.submit("after-breaker")["status"], "QUEUED")

    def test_offline_defaults_and_placeholder_live_activation_never_use_network(self):
        self.jobs.adapter = DisabledAdapter()
        self.fault("PROVIDER_DISABLED", lambda: self.submit())
        with patch.dict(os.environ, {"RM_PROVIDER_MODE": "disabled"}):
            self.fault("PROVIDER_DISABLED", offline_enabled)
        with patch.dict(os.environ, {"RM_PROVIDER_KILL_SWITCH": "1"}):
            self.fault("PROVIDER_DISABLED", offline_enabled)
        with patch.dict(os.environ, {}, clear=True):
            self.fault("PROVIDER_DISABLED", offline_enabled)
        with patch("urllib.request.urlopen") as network:
            for key in (None, "NONFUNCTIONAL_PLACEHOLDER_DO_NOT_USE", "sk-your-key", "replace-me"):
                self.fault("PLACEHOLDER_KEY", lambda: reject_live_activation(key))
            self.fault("LIVE_NOT_READY", lambda: reject_live_activation("synthetic-test-credential"))
            self.fault("LIVE_NOT_READY", lambda: openai_speech("synthetic", "synthetic-test-credential"))
            self.fault("PLACEHOLDER_KEY", lambda: openai_transcribe(b"synthetic", "audio/wav", "placeholder"))
            with patch.dict(os.environ, {"RM_PROVIDER_MODE": "live", "OPENAI_API_KEY": "placeholder"}):
                self.fault("PLACEHOLDER_KEY", offline_enabled)
                self.fault("PLACEHOLDER_KEY", lambda: DisabledAdapter().generate({}, 0))
            network.assert_not_called()

    def test_atomic_final_allowance_race_uses_database_not_process_counters(self):
        self.jobs.budgets.configure(10, 100, 10, "fake-race-v1")
        other_sid = self.service.create("other", "customer", {"command_id": "create-other", "expected_version": 0, "synthetic": True, "scenario": "syn-learning-01"})["session_id"]
        self.service.consent(other_sid, "other", "customer", {"command_id": "consent-other", "expected_version": 0, "granted": True, "notice_version": self.view()["notice_version"]})
        barrier = threading.Barrier(2)
        results = []
        def submit(sid):
            engine = Engine(self.path)
            try:
                service = Conversation(engine, ("rm-one",), clock=lambda: self.at)
                jobs = Jobs(service, FakeProvider())
                barrier.wait(timeout=5)
                version = service.raw(sid)["version"]
                try:
                    jobs.submit(sid, "rm-one", "rm", sid, "text", 10, version)
                    results.append("reserved")
                except Fault as error:
                    results.append(error.code)
            finally:
                engine.close()
        threads = [threading.Thread(target=submit, args=(sid,)) for sid in (self.sid, other_sid)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=10)
            self.assertFalse(thread.is_alive())
        self.assertCountEqual(results, ["reserved", "BUDGET_EXHAUSTED"])
        self.assertEqual(self.jobs.budgets.snapshot()["held"], 10)
