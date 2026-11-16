from datetime import datetime, timezone
import os
import sqlite3
import tempfile
import unittest

from ai_rm.collections import Collections
from ai_rm.conversation import Conversation
from ai_rm.engine import Engine
from ai_rm.migrations import backup
from test_rm_conversation import RMCase


class RecoveryTests(RMCase):
    def test_restart_and_whole_database_restore_preserve_all_domains(self):
        self.ready()
        body = self.body()
        draft = self.pending()
        result = self.service.disposition(self.sid, draft["id"], "rm-one", "rm", "approve", body)
        collections = Collections(self.engine, lambda: self.at)
        case = collections.create("operator", {"synthetic": True, "borrower_ref": "syn-private", "loan_ref": "syn-loan", "balance_minor": 50000, "days_past_due": 30, "contact_permitted": True})
        collections.ingest(case["id"], "operator", {"event_id": "syn-contact", "expected_version": 0,
                           "kind": "contact_attempt", "channel": "voice", "data": {"outcome": "connected"}})
        legacy = self.engine.create_session("legacy")["session_id"]
        target = os.path.join(self.tmp.name, "restore.db")
        backup(self.engine.db, target)
        restored = Engine(target)
        try:
            service = Conversation(restored, ("rm-one",), clock=lambda: self.at)
            self.assertEqual(service.disposition(self.sid, draft["id"], "rm-one", "rm", "approve", body), result)
            self.assertEqual(len(service.projection(self.sid, "customer", "customer")["publications"]), 2)
            self.assertEqual(Collections(restored).get(case["id"], "operator")["balance_minor"], 50000)
            self.assertEqual(Collections(restored).events(case["id"], "operator")[0]["event_id"], "syn-contact")
            self.assertEqual(restored.session(legacy, "legacy")["status"], "NEW")
            self.assertTrue(restored.verify_audit())
        finally:
            restored.close()

    def test_rm_never_reads_collection_tables(self):
        collections = Collections(self.engine, lambda: self.at)
        collections.create("customer", {"synthetic": True, "borrower_ref": "syn-borrower", "loan_ref": "syn-loan", "balance_minor": 10000, "days_past_due": 90, "contact_permitted": True})
        accesses = []
        def authorize(action, table, column, database, source):
            if action == sqlite3.SQLITE_READ and table.startswith("collection_"):
                accesses.append(table)
                return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK
        self.engine.db.set_authorizer(authorize)
        try:
            self.ready()
            self.approve()
            self.assertEqual(accesses, [])
            self.assertNotIn("borrower", str(self.view()))
        finally:
            self.engine.db.set_authorizer(None)


class LegacyMigrationTests(unittest.TestCase):
    def test_actual_pre_rm_schema_upgrade_keeps_sessions_collections_and_audit(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "legacy.db")
            engine = Engine(path)
            sid = engine.create_session("legacy")["session_id"]
            collections = Collections(engine, lambda: datetime(2026, 11, 19, tzinfo=timezone.utc))
            case = collections.create("operator", {"synthetic": True, "borrower_ref": "syn-b", "loan_ref": "syn-l", "balance_minor": 10000, "days_past_due": 12, "contact_permitted": False})
            collections.ingest(case["id"], "operator", {"event_id": "syn-payment", "expected_version": 0,
                               "kind": "payment_verified", "channel": "email", "data": {"amount_minor": 2500, "ledger_reference": "syn-receipt", "source": "synthetic_ledger"}})
            audit = engine.db.execute("SELECT hash FROM events ORDER BY seq DESC LIMIT 1").fetchone()[0]
            for table in ("rm_publications", "rm_history", "rm_drafts", "rm_facts", "rm_commands", "rm_sessions", "rm_releases", "rm_revocations", "rm_schema"):
                engine.db.execute("DROP TABLE " + table)
            engine.close()
            for iteration in range(2):
                upgraded = Engine(path)
                self.assertEqual(upgraded.session(sid, "legacy")["status"], "NEW")
                self.assertEqual(Collections(upgraded).get(case["id"], "operator")["balance_minor"], 7500)
                self.assertEqual(Collections(upgraded).events(case["id"], "operator")[0]["data"]["amount_minor"], 2500)
                self.assertEqual(upgraded.db.execute("SELECT hash FROM events ORDER BY seq DESC LIMIT 1").fetchone()[0], audit)
                self.assertTrue(upgraded.verify_audit())
                upgraded.close()
