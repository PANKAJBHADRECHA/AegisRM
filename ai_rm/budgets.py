from datetime import timezone

from .engine import Fault


def units(value):
    if type(value) is not int or not 0 <= value <= 10**12:
        raise Fault("BUDGET_UNITS", "Use nonnegative integer fake microcredits, at most 10^12")
    return value


class Budgets:
    def __init__(self, engine, clock):
        self.engine, self.db, self.clock = engine, engine.db, clock

    def configure(self, call_limit, session_limit, day_limit, pricing_version):
        limits = [units(value) for value in (call_limit, session_limit, day_limit)]
        if not isinstance(pricing_version, str) or not pricing_version.startswith("fake-") or len(pricing_version) > 80:
            raise Fault("PRICING_REQUIRED", "An explicit fake pricing version is required; monetary pricing is unsupported")
        def execute():
            if self.db.execute("SELECT 1 FROM rm_reservations LIMIT 1").fetchone():
                raise Fault("BUDGET_LOCKED", "Budget configuration is immutable after the first reservation", 409)
            self.db.execute("UPDATE rm_provider_controls SET call_limit=?,session_limit=?,day_limit=?,pricing_version=? WHERE id=1",
                            (*limits, pricing_version))
        return execute() if self.db.in_transaction else self.engine.transaction(execute)

    def reserve(self, job_id, sid, maximum):
        units(maximum)
        control = self.db.execute("SELECT * FROM rm_provider_controls WHERE id=1").fetchone()
        day = self.clock().astimezone(timezone.utc).date().isoformat()
        session_total = self.db.execute("SELECT COALESCE(SUM(held+spent),0) FROM rm_reservations WHERE session_id=?", (sid,)).fetchone()[0]
        day_total = self.db.execute("SELECT COALESCE(SUM(held + CASE WHEN day=? THEN spent ELSE 0 END),0) FROM rm_reservations", (day,)).fetchone()[0]
        if not control["pricing_version"] or maximum <= 0 or maximum > control["call_limit"] or session_total + maximum > control["session_limit"] or day_total + maximum > control["day_limit"]:
            raise Fault("BUDGET_EXHAUSTED", "No offline allowance; keep using deterministic responses", 409)
        self.db.execute("INSERT INTO rm_reservations VALUES(?,?,?,?,?,0,?,?,NULL)",
                        (job_id, sid, day, maximum, maximum, control["pricing_version"], control["unit"]))

    def settle(self, job_id, actual, receipt):
        units(actual)
        if not isinstance(receipt, str) or not 1 <= len(receipt) <= 128:
            raise Fault("USAGE_RECEIPT", "A nonempty accounting reference is required")
        row = self.db.execute("SELECT * FROM rm_reservations WHERE job_id=?", (job_id,)).fetchone()
        if row["receipt"] is not None:
            if row["spent"] != actual or row["receipt"] != receipt:
                raise Fault("RECONCILIATION_CONFLICT", "Reservation already reconciled differently", 409)
            return
        self.db.execute("UPDATE rm_reservations SET held=0,spent=?,receipt=? WHERE job_id=?", (actual, receipt, job_id))
        if actual > row["maximum"]:
            self.db.execute("UPDATE rm_provider_controls SET killed=1 WHERE id=1")

    def snapshot(self):
        totals = self.db.execute("SELECT COALESCE(SUM(held),0),COALESCE(SUM(spent),0) FROM rm_reservations").fetchone()
        return {"unit": "fake_microcredits", "held": totals[0], "reported": totals[1], "live_ready": False}
