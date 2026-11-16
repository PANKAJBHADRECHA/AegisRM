import os
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from ai_rm.engine import Engine, Fault, explicit_stop
from ai_rm.migrations import backup, migrate
from ai_rm.server import Server


class FoundationTests(unittest.TestCase):
    def test_stop_precedence_and_quoted_ambiguity(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "db")
            engine = Engine(path)
            sid = engine.create_session("owner")["session_id"]
            engine.consent(sid, "owner", True, 0)
            request = {"turn_id": "stop", "expected_version": 1, "channel": "chat",
                       "input": {"text": "stop, fraud", "final": True}}
            result = engine.turn(sid, "owner", request)
            self.assertEqual(result["status"], "COMPLETED")
            self.assertEqual(result["safety"]["reason_code"], "STOP")
            engine.close()
            engine = Engine(path)
            self.assertEqual(engine.turn(sid, "owner", request), result)
            with self.assertRaises(Fault):
                engine.consent(sid, "owner", True, 2)
            self.assertTrue(engine.verify_audit())
            engine.close()
        for text in ('"stop"', 'what does stop mean?', 'maybe stop', 'do not stop'):
            self.assertFalse(explicit_stop(text))

    def test_new_audit_omits_customer_text(self):
        engine = Engine(":memory:")
        try:
            sid = engine.create_session("owner")["session_id"]
            engine.consent(sid, "owner", True, 0)
            engine.turn(sid, "owner", {"turn_id": "t1", "expected_version": 1, "channel": "chat",
                                      "input": {"text": "hello private fictional phrase", "final": True}})
            self.assertNotIn("private fictional", str(engine.audit(sid, "owner")))
        finally:
            engine.close()

    def test_standalone_stop_sentence_and_negative_forms(self):
        for text in ("Stop. Please tell me about savings.", "Please stop! What are its fees?", "Stop.\nFraud", " stop. ", "stop; savings", "stop, fraud"):
            with self.subTest(text=text):
                self.assertTrue(explicit_stop(text))
        for text in ('"Stop." Tell me about savings.', "'Stop.'", "What does stop mean?", "Maybe stop. Tell me about savings.", "Do not stop. Tell me about savings.", "Stop if the rate changes.", "Stop? Tell me about savings."):
            with self.subTest(text=text):
                self.assertFalse(explicit_stop(text))

    def test_legacy_sentence_stop_retry_restart_and_sticky_closure(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "legacy")
            engine = Engine(path)
            sid = engine.create_session("owner")["session_id"]
            engine.consent(sid, "owner", True, 0)
            engine.turn(sid, "owner", {"turn_id": "need", "expected_version": 1, "channel": "chat", "input": {"text": "savings", "final": True}})
            request = {"turn_id": "stop", "expected_version": 2, "channel": "chat", "input": {"text": "Stop. Please tell me about savings.", "final": True}}
            result = engine.turn(sid, "owner", request)
            self.assertEqual((result["status"], result["safety"]["reason_code"]), ("COMPLETED", "STOP"))
            self.assertFalse(engine.session(sid, "owner")["consent"])
            event_count = len(engine.audit(sid, "owner"))
            engine.close()
            engine = Engine(path)
            try:
                self.assertEqual(engine.turn(sid, "owner", request), result)
                self.assertEqual(len(engine.audit(sid, "owner")), event_count)
                with self.assertRaises(Fault) as caught:
                    engine.turn(sid, "owner", {**request, "turn_id": "later", "expected_version": 3})
                self.assertEqual(caught.exception.code, "SESSION_GATED")
                with self.assertRaises(Fault):
                    engine.consent(sid, "owner", True, 3)
            finally:
                engine.close()

    def test_flags_default_off_even_with_key(self):
        with patch.dict(os.environ, {"OPENAI_API_KEY": "synthetic-test-key"}, clear=True):
            server = Server(("127.0.0.1", 0), ":memory:", {})
            try:
                self.assertEqual(server.capabilities, {"rm": False, "audio": False, "text": False})
            finally:
                server.server_close()

    def test_migration_repeat_backup_restore_and_future_schema(self):
        with tempfile.TemporaryDirectory() as directory:
            engine = Engine(os.path.join(directory, "source"))
            sid = engine.create_session("owner")["session_id"]
            migrate(engine.db)
            target = os.path.join(directory, "backup")
            backup(engine.db, target)
            engine.close()
            restored = Engine(target)
            self.assertEqual(restored.session(sid, "owner")["status"], "NEW")
            self.assertTrue(restored.verify_audit())
            restored.db.execute("INSERT INTO rm_schema VALUES(99)")
            with self.assertRaises(RuntimeError):
                migrate(restored.db)
            restored.close()

    def test_interrupted_migration_rolls_back(self):
        database = sqlite3.connect(":memory:", isolation_level=None)
        database.execute("CREATE TABLE sessions(id TEXT PRIMARY KEY)")
        with patch("ai_rm.migrations.STATEMENTS", ("CREATE TABLE partial(id TEXT)", "INVALID SQL")):
            with self.assertRaises(sqlite3.OperationalError):
                migrate(database)
        self.assertIsNone(database.execute("SELECT name FROM sqlite_master WHERE name='partial'").fetchone())
        migrate(database)
        self.assertEqual(database.execute("SELECT version FROM rm_schema").fetchone()[0], 1)
        database.close()
