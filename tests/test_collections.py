from datetime import datetime, timedelta, timezone
import os
import tempfile
import unittest
from unittest.mock import patch

from ai_rm.engine import Engine, Fault
from ai_rm.collections import Collections, percentile
from collections_demo import run
import test_engine as api_fixture


class CollectionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "collections.sqlite3")
        self.engine = Engine(self.path)
        self.at = datetime(2026, 11, 16, 5, 0, tzinfo=timezone.utc)
        self.service = Collections(self.engine, lambda: self.at)
        self.sequence = 0
        self.cid = self.create()["id"]

    def tearDown(self):
        self.engine.close()
        self.tmp.cleanup()

    def create(self, borrower="syn-borrower", loan="syn-loan", permission=True, owner="op"):
        return self.service.create(owner, {"synthetic": True, "borrower_ref": borrower, "loan_ref": loan,
            "balance_minor": 100000, "days_past_due": 30, "contact_permitted": permission})

    def request(self, kind, data=None, channel="voice", cid=None):
        self.sequence += 1
        case = self.service.get(cid or self.cid, "op")
        return {"event_id": f"syn-event-{self.sequence}", "expected_version": case["version"],
                "kind": kind, "channel": channel, "data": data or {}}

    def event(self, kind, data=None, channel="voice", cid=None):
        return self.service.ingest(cid or self.cid, "op", self.request(kind, data, channel, cid))

    def fault(self, code, operation):
        with self.assertRaises(Fault) as caught:
            operation()
        self.assertEqual(caught.exception.code, code)

    def verify(self):
        self.event("contact_attempt", {"outcome": "connected"})
        self.event("identity_verified")

    def promise(self):
        self.verify()
        return self.event("ptp_proposed", {"amount_minor": 50000, "due_date": "2026-11-17"}, "whatsapp")["case"]["state"]["promise"]

    def confirm(self):
        proposal = self.promise()
        self.event("ptp_confirmed", {"proposal_event_id": proposal["proposal_event_id"], "explicit_confirmation": True})

    def test_identity_floor(self):
        self.fault("IDENTITY_REQUIRED", lambda: self.event("ptp_proposed", {"amount_minor": 1, "due_date": "2026-11-17"}))
        self.fault("JOURNEY_ORDER", lambda: self.event("identity_verified"))

    def test_cross_channel_memory_requires_explicit_confirmation(self):
        proposal = self.promise()
        self.assertEqual(proposal["status"], "PROPOSED")
        self.fault("CONFIRMATION_REQUIRED", lambda: self.event("ptp_confirmed", {"proposal_event_id": proposal["proposal_event_id"], "explicit_confirmation": False}))
        self.event("ptp_confirmed", {"proposal_event_id": proposal["proposal_event_id"], "explicit_confirmation": True})
        self.assertEqual(self.service.get(self.cid, "op")["state"]["promise"]["status"], "CONFIRMED")
        self.fault("PROMISE_EXISTS", lambda: self.event("ptp_proposed", {"amount_minor": 30000, "due_date": "2026-11-18"}, "email"))

    def test_contact_cap_is_across_channels_and_loans(self):
        sibling = self.create(loan="syn-second")["id"]
        self.event("contact_attempt", {"outcome": "no_answer"})
        self.event("contact_attempt", {"outcome": "no_answer"}, "whatsapp", sibling)
        self.event("contact_attempt", {"outcome": "no_answer"}, "email")
        self.fault("CONTACT_CAP", lambda: self.event("contact_attempt", {"outcome": "connected"}, cid=sibling))
        self.at += timedelta(hours=24)
        self.event("contact_attempt", {"outcome": "connected"}, cid=sibling)

    def test_contact_window_and_permission(self):
        self.at = self.at.replace(hour=20)
        self.fault("CONTACT_WINDOW", lambda: self.event("contact_attempt", {"outcome": "no_answer"}))
        cid = self.create(loan="syn-not-permitted", permission=False)["id"]
        self.fault("CONTACT_NOT_PERMITTED", lambda: self.event("contact_attempt", {"outcome": "connected"}, cid=cid))

    def test_window_boundaries_are_local_time(self):
        # Asia/Kolkata is UTC+05:30. End is exclusive.
        self.at = self.at.replace(hour=3, minute=30)
        self.event("contact_attempt", {"outcome": "no_answer"})
        self.at = self.at.replace(hour=12, minute=30)
        self.fault("CONTACT_WINDOW", lambda: self.event("contact_attempt", {"outcome": "no_answer"}))

    def test_schema_rejects_unstructured_or_impossible_promises(self):
        self.verify()
        self.fault("SCHEMA", lambda: self.event("ptp_proposed", {"amount_minor": True, "due_date": "2026-11-17"}))
        self.fault("SCHEMA", lambda: self.event("ptp_proposed", {"amount_minor": 100001, "due_date": "2026-11-17"}))
        self.fault("SCHEMA", lambda: self.event("ptp_proposed", {"amount_minor": 100, "due_date": "yesterday"}))
        self.fault("SCHEMA", lambda: self.event("ptp_proposed", {"amount_minor": 100, "due_date": "2026-11-15"}))

    def test_holds_block_sibling_loans_and_persist_even_when_paid(self):
        sibling = self.create(loan="syn-second")["id"]
        self.event("wrong_person")
        self.event("payment_verified", {"amount_minor": 100000, "ledger_reference": "syn-settle", "source": "synthetic_ledger"})
        self.fault("OUTREACH_SUPPRESSED", lambda: self.event("contact_attempt", {"outcome": "connected"}, cid=sibling))

    def test_all_hold_reasons_pause_progress(self):
        for kind in ("hardship", "dispute", "wrong_person", "opt_out", "human_requested", "payment_reported"):
            with self.subTest(kind=kind):
                cid = self.create(borrower="syn-" + kind.replace("_", "-"), loan="syn-" + kind.replace("_", "-"))["id"]
                self.event(kind, cid=cid)
                self.fault("TERMINAL_STATE", lambda: self.event("identity_verified", cid=cid))

    def test_reported_paid_is_not_verified_paid(self):
        result = self.event("payment_reported")["case"]
        self.assertEqual(result["balance_minor"], 100000)
        self.assertEqual(result["status"], "HOLD")
        self.assertEqual(self.service.report("op")["recovery"]["verified_recovered_minor"], 0)

    def test_receipts_deduplicate_across_different_event_ids(self):
        data = {"amount_minor": 50000, "ledger_reference": "syn-ledger", "source": "synthetic_ledger"}
        self.event("payment_verified", data)
        self.fault("DUPLICATE_RECEIPT", lambda: self.event("payment_verified", data))
        self.assertEqual(self.service.get(self.cid, "op")["balance_minor"], 50000)
        self.fault("LEDGER_SOURCE", lambda: self.event("payment_verified", {**data, "source": "borrower_claim"}))

    def test_exact_retry_and_version_conflict(self):
        request = self.request("contact_attempt", {"outcome": "connected"})
        original = self.service.ingest(self.cid, "op", request)
        self.assertEqual(original, self.service.ingest(self.cid, "op", request))
        self.fault("IDEMPOTENCY_CONFLICT", lambda: self.service.ingest(self.cid, "op", {**request, "channel": "email"}))
        self.fault("VERSION_CONFLICT", lambda: self.service.ingest(self.cid, "op", {**request, "event_id": "syn-stale"}))

    def test_owner_and_portfolio_isolation(self):
        self.fault("NOT_FOUND", lambda: self.service.get(self.cid, "other"))
        self.assertEqual(self.service.report("other")["case_count"], 0)
        self.create(owner="other")
        self.assertEqual(self.service.report("op")["case_count"], 1)

    def test_restart_preserves_cross_channel_state(self):
        self.confirm()
        self.engine.close()
        self.engine = Engine(self.path)
        self.service = Collections(self.engine, lambda: self.at)
        self.assertEqual(self.service.get(self.cid, "op")["state"]["promise"]["status"], "CONFIRMED")
        self.assertTrue(self.engine.verify_audit())

    def test_future_promises_excluded_and_late_payments_not_kept(self):
        self.confirm()
        report = self.service.report("op")
        self.assertEqual(report["promises"]["matured_denominator"], 0)
        self.assertIsNone(report["promises"]["kept_rate"])
        self.at += timedelta(days=3)
        self.event("payment_verified", {"amount_minor": 100000, "ledger_reference": "syn-late", "source": "synthetic_ledger"})
        self.assertEqual(self.service.report("op")["promises"]["kept_on_time"], 0)

    def test_partial_payments_can_fulfill_a_partial_promise(self):
        self.confirm()
        for index in range(2):
            self.event("payment_verified", {"amount_minor": 25000, "ledger_reference": f"syn-part-{index}", "source": "synthetic_ledger"})
        self.at += timedelta(days=3)
        report = self.service.report("op")
        self.assertEqual(report["promises"]["kept_rate"], 1.0)
        self.assertEqual(report["funnel"][-1]["cases"], 0)

    def test_latency_null_empty_and_nearest_rank(self):
        self.assertIsNone(self.service.report("op")["observed_pipeline_p95_ms"])
        self.assertEqual(percentile([3, 1, 2], .95), 3)
        self.event("turn_observed", dict(asr_ms=10, policy_ms=20, retrieval_ms=30, model_ms=40, validation_ms=50, tts_ms=60))
        self.assertEqual(self.service.report("op")["observed_pipeline_p95_ms"], 210)

    def test_denials_are_minimised_and_idempotently_recorded(self):
        request = self.request("identity_verified")
        for _ in range(2):
            self.fault("JOURNEY_ORDER", lambda: self.service.ingest(self.cid, "op", request))
        self.assertEqual(self.service.report("op")["denials"], [{"code": "JOURNEY_ORDER", "count": 1}])
        self.assertEqual(self.service.get(self.cid, "op")["version"], 0)
        self.assertTrue(self.engine.verify_audit())

    def test_demo_has_reproducible_funnel_and_bottlenecks(self):
        report = run()
        self.assertEqual([row["cases"] for row in report["funnel"]], [8, 7, 5, 5, 4, 3, 2])
        self.assertEqual(report["promises"]["matured_denominator"], 3)
        self.assertEqual(report["promises"]["kept_on_time"], 2)
        self.assertEqual(report["recovery"]["verified_recovered_minor"], 200000)
        self.assertEqual({row["code"] for row in report["bottlenecks"]}, {"COVERAGE", "REACHABILITY", "UNCONFIRMED_PROMISE", "PAYMENT_RECONCILIATION", "HANDOFF_ACK_OVERDUE", "MATURED_PTP_NOT_KEPT"})


class CollectionAPITests(unittest.TestCase):
    call = api_fixture.APITests.call
    tearDown = api_fixture.APITests.tearDown

    def setUp(self):
        api_fixture.APITests.setUp(self)
        self.server.identities.update({"operator-test-token": ("op1", "operator"), "other-operator-token": ("op2", "operator")})
        fixed = datetime(2026, 11, 16, 5, 0, tzinfo=timezone.utc)
        clock_patch = patch("ai_rm.server.Collections", side_effect=lambda engine: Collections(engine, lambda: fixed))
        clock_patch.start()
        self.addCleanup(clock_patch.stop)

    def test_case_api_role_isolation_and_report(self):
        body = {"synthetic": True, "borrower_ref": "syn-one", "loan_ref": "syn-loan", "balance_minor": 10000,
                "days_past_due": 30, "contact_permitted": True}
        self.assertEqual(self.call("/v1/collections/cases", body)[0], 403)
        status, case = self.call("/v1/collections/cases", body, "operator-test-token")
        self.assertEqual(status, 201)
        self.assertEqual(self.call("/v1/collections/cases", token="operator-test-token")[1]["cases"][0]["id"], case["id"])
        path = "/v1/collections/cases/" + case["id"]
        self.assertEqual(self.call(path, token="other-operator-token")[0], 404)
        status, result = self.call(path + "/events", {"event_id": "syn-hardship", "expected_version": 0, "kind": "hardship", "channel": "whatsapp", "data": {}}, "operator-test-token")
        self.assertEqual(status, 200)
        self.assertEqual(result["case"]["status"], "HOLD")
        self.assertEqual(self.call(path + "/events", token="operator-test-token")[1]["events"][0]["kind"], "hardship")
        self.assertEqual(self.call("/v1/collections/report", token="operator-test-token")[1]["case_count"], 1)

    def test_http_cross_channel_read_write_and_replay(self):
        token = "operator-test-token"
        _, case = self.call("/v1/collections/cases", {"synthetic": True, "borrower_ref": "syn-memory", "loan_ref": "syn-loan",
                           "balance_minor": 100000, "days_past_due": 30, "contact_permitted": True}, token)
        path = "/v1/collections/cases/" + case["id"]
        actions = [
            ("voice", "contact_attempt", {"outcome": "connected"}),
            ("voice", "identity_verified", {}),
            ("whatsapp", "ptp_proposed", {"amount_minor": 50000, "due_date": "2026-11-17"}),
            ("email", "ptp_confirmed", {"proposal_event_id": "syn-http-2", "explicit_confirmation": True}),
        ]
        for version, (channel, kind, data) in enumerate(actions):
            body = {"event_id": f"syn-http-{version}", "expected_version": version, "kind": kind, "channel": channel, "data": data}
            status, response = self.call(path + "/events", body, token)
            self.assertEqual(status, 200, response)
            self.assertEqual(self.call(path + "/events", body, token)[1], response)
        status, restored = self.call(path, token=token)
        self.assertEqual(status, 200)
        self.assertEqual(restored["state"]["promise"]["status"], "CONFIRMED")
        self.assertEqual(restored["state"]["promise"]["source_channel"], "whatsapp")
        self.assertEqual(restored["version"], 4)
