from datetime import timedelta
import uuid

from .engine import Fault, digest


VALUES = {"topic": {"card", "savings", "deposit"}, "purpose": {"learning"},
          "discussion_permission": {"granted"}}


class Memory:
    def __init__(self, database, clock):
        self.db, self.clock = database, clock

    @staticmethod
    def validate(key, value):
        if key not in VALUES or not isinstance(value, str) or value not in VALUES[key]:
            raise Fault("FACT_NOT_ALLOWED", "Only explicit learning topic, purpose and discussion permission are supported")

    def facts(self, sid):
        return [dict(row) for row in self.db.execute("SELECT * FROM rm_facts WHERE session_id=? ORDER BY collected,id", (sid,))]

    def current(self, sid, key):
        return next((fact for fact in self.facts(sid) if fact["key"] == key and fact["status"] in ("PENDING", "CONFIRMED") and fact["expires"] > self.clock().isoformat()), None)

    def add(self, sid, key, value, source):
        self.validate(key, value)
        previous = self.current(sid, key)
        fact_id = str(uuid.uuid4())
        at = self.clock()
        self.db.execute("INSERT INTO rm_facts VALUES(?,?,?,?,?,?,?,?,?,NULL,NULL)",
                        (fact_id, sid, key, value, "PENDING", source, "synthetic learning", at.isoformat(), (at + timedelta(days=1)).isoformat()))
        if previous:
            self.db.execute("UPDATE rm_facts SET status='SUPERSEDED',superseded_by=? WHERE id=?", (fact_id, previous["id"]))
        if key == "topic":
            self.db.execute("UPDATE rm_facts SET status='SUPERSEDED',superseded_by=? WHERE session_id=? AND key='discussion_permission' AND status IN ('PENDING','CONFIRMED')", (fact_id, sid))
        return fact_id

    def expire(self, sid):
        return self.db.execute("UPDATE rm_facts SET status='EXPIRED' WHERE session_id=? AND status IN ('PENDING','CONFIRMED') AND expires<=?", (sid, self.clock().isoformat())).rowcount

    def confirm(self, sid, fact_id, value, source):
        fact = self.db.execute("SELECT * FROM rm_facts WHERE id=? AND session_id=?", (fact_id, sid)).fetchone()
        if fact is None:
            raise Fault("NOT_FOUND", "Fact not found", 404)
        if fact["status"] != "PENDING" or fact["value"] != value or fact["expires"] <= self.clock().isoformat():
            raise Fault("FACT_CONFLICT", "Confirm the exact current pending fact", 409)
        self.db.execute("UPDATE rm_facts SET status='CONFIRMED',confirmation_source=? WHERE id=?", (source, fact_id))

    def confirmed(self, sid):
        session = self.db.execute("SELECT status,consent FROM sessions WHERE id=?", (sid,)).fetchone()
        if session is None or session["status"] != "ACTIVE" or not session["consent"]:
            return {}
        return {fact["key"]: fact for fact in self.facts(sid) if fact["status"] == "CONFIRMED" and fact["expires"] > self.clock().isoformat()}

    def fingerprint(self, sid):
        return digest(self.facts(sid))
