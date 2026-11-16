"""Synthetic collections journey laboratory; no outbound transport or money movement."""
from datetime import date, datetime, timedelta, timezone
import json
import math
import re
import uuid
from zoneinfo import ZoneInfo

from .engine import Fault, digest, encode


POLICY = {"version": "synthetic-collections-v1", "timezone": "Asia/Kolkata",
          "contact_start_hour": 9, "contact_end_hour": 18, "rolling_24h_attempt_cap": 3,
          "handoff_ack_slo_minutes": 15}
CHANNELS = {"voice", "whatsapp", "email"}
HOLDS = {"hardship", "dispute", "wrong_person", "opt_out", "human_requested", "payment_reported"}
TIMINGS = {"asr_ms", "policy_ms", "retrieval_ms", "model_ms", "validation_ms", "tts_ms"}


def percentile(values, quantile):
    return sorted(values)[max(0, math.ceil(len(values) * quantile) - 1)] if values else None


class Collections:
    """Use a separate bank-operated identity at the API boundary, never customer claims."""
    def __init__(self, engine, clock=None):
        self.engine, self.db = engine, engine.db
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self.db.executescript("""
        CREATE TABLE IF NOT EXISTS collection_cases(
          id TEXT PRIMARY KEY, owner TEXT NOT NULL, borrower_ref TEXT NOT NULL, loan_ref TEXT NOT NULL,
          dpd INTEGER NOT NULL, original_minor INTEGER NOT NULL, balance_minor INTEGER NOT NULL,
          status TEXT NOT NULL, version INTEGER NOT NULL, state TEXT NOT NULL, created TEXT NOT NULL,
          UNIQUE(owner,borrower_ref,loan_ref));
        CREATE TABLE IF NOT EXISTS collection_events(
          case_id TEXT NOT NULL REFERENCES collection_cases(id), event_id TEXT NOT NULL,
          owner TEXT NOT NULL, fingerprint TEXT NOT NULL, kind TEXT NOT NULL, channel TEXT NOT NULL,
          data TEXT NOT NULL, occurred TEXT NOT NULL, response TEXT NOT NULL,
          PRIMARY KEY(owner,event_id));
        CREATE INDEX IF NOT EXISTS collection_events_case ON collection_events(case_id);
        CREATE INDEX IF NOT EXISTS collection_events_owner_time ON collection_events(owner,occurred,event_id);
        CREATE INDEX IF NOT EXISTS collection_events_case_kind_time ON collection_events(case_id,kind,occurred);
        CREATE TABLE IF NOT EXISTS collection_receipts(
          owner TEXT NOT NULL, reference TEXT NOT NULL, case_id TEXT NOT NULL REFERENCES collection_cases(id),
          amount_minor INTEGER NOT NULL, PRIMARY KEY(owner,reference));
        CREATE TABLE IF NOT EXISTS collection_denials(
          owner TEXT NOT NULL, case_id TEXT NOT NULL, event_id TEXT NOT NULL, code TEXT NOT NULL,
          occurred TEXT NOT NULL, PRIMARY KEY(owner,case_id,event_id,code));
        """)

    def time(self):
        value = self.clock()
        if value.tzinfo is None:
            raise ValueError("Clock must be timezone aware")
        return value.astimezone(timezone.utc)

    @staticmethod
    def fields(data, fields):
        if not isinstance(data, dict) or set(data) != fields:
            raise Fault("SCHEMA", "Expected fields: " + ", ".join(sorted(fields)))

    @staticmethod
    def reference(value):
        if not isinstance(value, str) or not re.fullmatch(r"syn-[a-zA-Z0-9-]{1,80}", value):
            raise Fault("SYNTHETIC_REFERENCE", "Use an opaque synthetic reference beginning syn-")

    def create(self, owner, body):
        self.fields(body, {"synthetic", "borrower_ref", "loan_ref", "balance_minor", "days_past_due", "contact_permitted"})
        if body["synthetic"] is not True or type(body["contact_permitted"]) is not bool:
            raise Fault("SYNTHETIC_ONLY", "Synthetic cases and boolean contact permission required")
        for key in ("borrower_ref", "loan_ref"):
            self.reference(body[key])
        if type(body["balance_minor"]) is not int or not 0 < body["balance_minor"] <= 10**10:
            raise Fault("SCHEMA", "balance_minor must be a positive integer up to 10^10")
        if type(body["days_past_due"]) is not int or not 0 <= body["days_past_due"] <= 3650:
            raise Fault("SCHEMA", "days_past_due must be an integer between 0 and 3650")
        def operation():
            exists = self.db.execute("SELECT id FROM collection_cases WHERE owner=? AND borrower_ref=? AND loan_ref=?",
                                     (owner, body["borrower_ref"], body["loan_ref"])).fetchone()
            if exists:
                raise Fault("CASE_EXISTS", "Borrower/loan already exists", 409)
            cid = str(uuid.uuid4())
            state = {"identity_verified": False, "contact_permitted": body["contact_permitted"],
                     "promise": None, "hold_reason": None, "handoff": None}
            at = self.time().isoformat()
            self.db.execute("INSERT INTO collection_cases VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                            (cid, owner, body["borrower_ref"], body["loan_ref"], body["days_past_due"],
                             body["balance_minor"], body["balance_minor"], "OPEN", 0, encode(state), at))
            self.engine.event(cid, "COLLECTION_CASE_CREATED", policy=POLICY["version"], synthetic=True)
            return self.get(cid, owner)
        return self.engine.transaction(operation)

    def get(self, cid, owner):
        row = self.db.execute("SELECT * FROM collection_cases WHERE id=? AND owner=?", (cid, owner)).fetchone()
        if row is None:
            raise Fault("NOT_FOUND", "Case not found", 404)
        result = dict(row)
        result["state"] = json.loads(result["state"])
        result["synthetic"] = True
        result["currency"] = "INR"
        result.pop("owner")
        return result

    def list_cases(self, owner):
        return [self.get(row[0], owner) for row in self.db.execute(
            "SELECT id FROM collection_cases WHERE owner=? ORDER BY created DESC", (owner,))]

    def events(self, cid, owner):
        self.get(cid, owner)
        return [dict(row) | {"data": json.loads(row["data"])} for row in self.db.execute(
            "SELECT event_id,kind,channel,data,occurred FROM collection_events WHERE case_id=? AND owner=? ORDER BY occurred,event_id",
            (cid, owner))]

    def outreach_gate(self, case, owner, at):
        state = case["state"]
        if not state["contact_permitted"]:
            raise Fault("CONTACT_NOT_PERMITTED", "No synthetic outreach permission", 409)
        # A suppression on any loan blocks further contact with that borrower in this local tenant.
        siblings = self.db.execute("SELECT status,state FROM collection_cases WHERE owner=? AND borrower_ref=?", (owner, case["borrower_ref"]))
        if any(json.loads(row["state"])["hold_reason"] for row in siblings) or case["status"] == "PAID":
            raise Fault("OUTREACH_SUPPRESSED", "Borrower has an active hold or this loan is paid", 409)
        local = at.astimezone(ZoneInfo(POLICY["timezone"]))
        if not POLICY["contact_start_hour"] <= local.hour < POLICY["contact_end_hour"]:
            raise Fault("CONTACT_WINDOW", "Outside the synthetic contact window", 409)
        count = self.db.execute("""SELECT COUNT(*) FROM collection_events e JOIN collection_cases c ON c.id=e.case_id
          WHERE c.owner=? AND c.borrower_ref=? AND e.kind='contact_attempt' AND e.occurred>?""",
          (owner, case["borrower_ref"], (at - timedelta(hours=24)).isoformat())).fetchone()[0]
        if count >= POLICY["rolling_24h_attempt_cap"]:
            raise Fault("CONTACT_CAP", "Borrower contact cap reached across loans and channels", 409)

    def ingest(self, cid, owner, body):
        self.fields(body, {"event_id", "expected_version", "kind", "channel", "data"})
        self.reference(body["event_id"])
        if not isinstance(body["kind"], str) or not isinstance(body["channel"], str) or body["channel"] not in CHANNELS:
            raise Fault("SCHEMA", "Channel must be voice, whatsapp or email")
        if type(body["expected_version"]) is not int or not isinstance(body["data"], dict):
            raise Fault("SCHEMA", "Integer version and structured data required")
        fingerprint = digest({"case_id": cid, **body})
        def operation():
            case = self.get(cid, owner)
            existing = self.db.execute("SELECT * FROM collection_events WHERE owner=? AND event_id=?", (owner, body["event_id"])).fetchone()
            if existing:
                if existing["fingerprint"] != fingerprint:
                    raise Fault("IDEMPOTENCY_CONFLICT", "Event ID already used for a different request", 409)
                return json.loads(existing["response"])
            if case["version"] != body["expected_version"]:
                raise Fault("VERSION_CONFLICT", "Reload borrower/loan memory before writing", 409)
            at = self.time()
            kind, data = body["kind"], body["data"]
            state, status, balance = case["state"], case["status"], case["balance_minor"]
            if kind == "contact_attempt":
                self.fields(data, {"outcome"})
                if data["outcome"] not in ("connected", "no_answer", "carrier_rejected"):
                    raise Fault("SCHEMA", "Unknown contact outcome")
                self.outreach_gate(case, owner, at)
            elif kind == "identity_verified":
                self.fields(data, set())
                self.open_required(case)
                reached = self.db.execute("SELECT 1 FROM collection_events WHERE case_id=? AND kind='contact_attempt' AND json_extract(data,'$.outcome')='connected'", (cid,)).fetchone()
                if not reached:
                    raise Fault("JOURNEY_ORDER", "Record a synthetic connected interaction first", 409)
                state["identity_verified"] = True
                status = "IDENTITY_VERIFIED"
                if state["promise"]:
                    status = "PTP_" + state["promise"]["status"]
            elif kind == "ptp_proposed":
                self.fields(data, {"amount_minor", "due_date"})
                self.open_required(case)
                if not state["identity_verified"]:
                    raise Fault("IDENTITY_REQUIRED", "Verify synthetic identity before recording a promise", 409)
                if state["promise"]:
                    raise Fault("PROMISE_EXISTS", "Existing promise cannot be silently replaced or downgraded", 409)
                if type(data["amount_minor"]) is not int or not 0 < data["amount_minor"] <= balance:
                    raise Fault("SCHEMA", "Promise amount must be a positive integer within remaining balance")
                try:
                    due = date.fromisoformat(data["due_date"])
                    if due.isoformat() != data["due_date"]:
                        raise ValueError()
                except (ValueError, TypeError):
                    raise Fault("SCHEMA", "Use an ISO due_date YYYY-MM-DD")
                today = at.astimezone(ZoneInfo(POLICY["timezone"])).date()
                if not today <= due <= today + timedelta(days=90):
                    raise Fault("SCHEMA", "Synthetic promise date must be today to 90 days ahead")
                state["promise"] = {**data, "status": "PROPOSED", "proposal_event_id": body["event_id"], "source_channel": body["channel"], "confirmed_at": None}
                status = "PTP_PROPOSED"
            elif kind == "ptp_confirmed":
                self.fields(data, {"proposal_event_id", "explicit_confirmation"})
                self.open_required(case)
                promise = state["promise"]
                if not promise or promise["status"] != "PROPOSED" or data["proposal_event_id"] != promise["proposal_event_id"] or data["explicit_confirmation"] is not True:
                    raise Fault("CONFIRMATION_REQUIRED", "Explicit confirmation of the current proposal is required", 409)
                promise.update(status="CONFIRMED", confirmed_at=at.isoformat(), confirmation_event_id=body["event_id"])
                status = "PTP_CONFIRMED"
            elif kind in HOLDS:
                self.fields(data, set())
                if status == "PAID":
                    raise Fault("TERMINAL_STATE", "Paid case cannot reenter collection", 409)
                if kind == "opt_out":
                    state["contact_permitted"] = False
                # Preserve the first unresolved reason; later events cannot clear a safety hold.
                state["hold_reason"] = state["hold_reason"] or kind
                state["handoff"] = state["handoff"] or {"requested_at": at.isoformat(), "acknowledged_at": None, "simulated": True}
                status = "HOLD"
            elif kind == "handoff_acknowledged":
                self.fields(data, set())
                if not state["handoff"] or state["handoff"]["acknowledged_at"]:
                    raise Fault("HANDOFF_STATE", "An unacknowledged handoff is required", 409)
                state["handoff"]["acknowledged_at"] = at.isoformat()
            elif kind == "payment_verified":
                self.fields(data, {"amount_minor", "ledger_reference", "source"})
                if data["source"] != "synthetic_ledger":
                    raise Fault("LEDGER_SOURCE", "Only the synthetic ledger adapter may report verification")
                self.reference(data["ledger_reference"])
                if type(data["amount_minor"]) is not int or not 0 < data["amount_minor"] <= balance:
                    raise Fault("SCHEMA", "Verified payment must be within remaining balance")
                if self.db.execute("SELECT 1 FROM collection_receipts WHERE owner=? AND reference=?", (owner, data["ledger_reference"])).fetchone():
                    raise Fault("DUPLICATE_RECEIPT", "Ledger reference has already been applied", 409)
                self.db.execute("INSERT INTO collection_receipts VALUES(?,?,?,?)", (owner, data["ledger_reference"], cid, data["amount_minor"]))
                balance -= data["amount_minor"]
                if balance == 0:
                    status = "PAID"
            elif kind == "turn_observed":
                self.fields(data, TIMINGS)
                if any(type(value) is not int or not 0 <= value <= 600000 for value in data.values()):
                    raise Fault("SCHEMA", "Stage timings must be integer milliseconds between 0 and 600000")
            else:
                raise Fault("EVENT_KIND", "Unsupported collection event")
            self.db.execute("UPDATE collection_cases SET status=?,version=version+1,state=?,balance_minor=? WHERE id=?",
                            (status, encode(state), balance, cid))
            audit = self.engine.event(cid, "COLLECTION_EVENT", event_id=body["event_id"], action=kind, channel=body["channel"],
                                      before=case["status"], after=status, policy=POLICY["version"], synthetic=True)
            result = {"case": self.get(cid, owner), "audit_id": audit, "delivery": "SIMULATED_ONLY"}
            self.db.execute("INSERT INTO collection_events VALUES(?,?,?,?,?,?,?,?,?)", (cid, body["event_id"], owner, fingerprint,
                            kind, body["channel"], encode(data), at.isoformat(), encode(result)))
            return result
        try:
            return self.engine.transaction(operation)
        except Fault as error:
            # Preserve a minimised diagnostic after rolling back the rejected action.
            # An unauthorized caller never learns or writes to another operator's case.
            try:
                self.get(cid, owner)
            except Fault:
                raise error
            def record_denial():
                cursor = self.db.execute("INSERT OR IGNORE INTO collection_denials VALUES(?,?,?,?,?)", (owner, cid, body["event_id"], error.code, self.time().isoformat()))
                if cursor.rowcount:
                    self.engine.event(cid, "COLLECTION_EVENT_DENIED", event_id=body["event_id"], reason=error.code, synthetic=True)
            self.engine.transaction(record_denial)
            raise

    @staticmethod
    def open_required(case):
        if case["status"] in ("HOLD", "PAID"):
            raise Fault("TERMINAL_STATE", "Safety hold or paid case cannot advance autonomously", 409)

    def report(self, owner):
        # One read transaction prevents a report combining different committed snapshots.
        self.db.execute("BEGIN")
        try:
            cases = [dict(row) | {"state": json.loads(row["state"])} for row in self.db.execute("SELECT * FROM collection_cases WHERE owner=?", (owner,))]
            events = [dict(row) | {"data": json.loads(row["data"])} for row in self.db.execute("SELECT case_id,event_id,kind,channel,data,occurred FROM collection_events WHERE owner=? ORDER BY occurred,event_id", (owner,))]
            result = self.analyze(cases, events, self.time())
            result["denials"] = [dict(row) for row in self.db.execute("SELECT code,COUNT(*) AS count FROM collection_denials WHERE owner=? GROUP BY code ORDER BY code", (owner,))]
            self.db.execute("COMMIT")
            return result
        except BaseException:
            self.db.execute("ROLLBACK")
            raise

    @staticmethod
    def analyze(cases, events, at):
        def ids(kind):
            return {e["case_id"] for e in events if e["kind"] == kind}
        receipts_by_case = {}
        for event in events:
            if event["kind"] == "payment_verified":
                receipts_by_case.setdefault(event["case_id"], []).append(event)
        connected = {e["case_id"] for e in events if e["kind"] == "contact_attempt" and e["data"]["outcome"] == "connected"}
        paid = {c["id"] for c in cases if c["status"] == "PAID"}
        funnel, cohort = [], {c["id"] for c in cases}
        for name, milestone in (("allocated", cohort), ("attempted", ids("contact_attempt")), ("connected", connected),
                                ("identity_verified", ids("identity_verified")), ("ptp_proposed", ids("ptp_proposed")),
                                ("ptp_confirmed", ids("ptp_confirmed")), ("fully_paid", paid)):
            denominator = len(cohort)
            cohort = cohort & milestone
            funnel.append({"stage": name, "cases": len(cohort), "denominator": denominator,
                           "conversion_rate": len(cohort) / denominator if denominator else None,
                           "lost_from_previous": denominator - len(cohort)})
        timings = [e["data"] for e in events if e["kind"] == "turn_observed"]
        latency = [{"stage": key, "samples": len(timings), "p50_ms": percentile([t[key] for t in timings], .5),
                    "p95_ms": percentile([t[key] for t in timings], .95)} for key in sorted(TIMINGS)] if timings else []
        total_latency = [sum(t.values()) for t in timings]
        today = at.astimezone(ZoneInfo(POLICY["timezone"])).date()
        confirmed = [c for c in cases if c["state"]["promise"] and c["state"]["promise"]["status"] == "CONFIRMED"]
        matured = [c for c in confirmed if date.fromisoformat(c["state"]["promise"]["due_date"]) < today]
        kept = 0
        overdue = 0
        for c in matured:
            promise = c["state"]["promise"]
            # Only verified receipts after explicit confirmation and on/before due date count.
            amount = sum(e["data"]["amount_minor"] for e in receipts_by_case.get(c["id"], [])
                         if datetime.fromisoformat(e["occurred"]) >= datetime.fromisoformat(promise["confirmed_at"])
                         and datetime.fromisoformat(e["occurred"]).astimezone(ZoneInfo(POLICY["timezone"])).date() <= date.fromisoformat(promise["due_date"]))
            kept += amount >= promise["amount_minor"]
            overdue += amount < promise["amount_minor"]
        unacked = [c for c in cases if c["state"]["handoff"] and not c["state"]["handoff"]["acknowledged_at"]
                   and at - datetime.fromisoformat(c["state"]["handoff"]["requested_at"]) > timedelta(minutes=POLICY["handoff_ack_slo_minutes"])]
        unresolved_reports = sum(c["balance_minor"] > 0 and c["id"] in ids("payment_reported") for c in cases)
        findings = []
        def finding(code, count, explanation, action):
            if count:
                findings.append({"code": code, "affected_cases": count, "observation": explanation, "investigate": action, "causal_claim": False})
        finding("COVERAGE", len({c["id"] for c in cases} - ids("contact_attempt")), "Allocated cases without any contact attempt", "Check consent, suppression and campaign capacity; an unattempted case is not necessarily an operational failure")
        finding("REACHABILITY", len(ids("contact_attempt") - connected), "Attempted cases without a connected interaction", "Separate carrier rejection, no answer, scheduling and invalid-number causes before changing prompts")
        finding("UNCONFIRMED_PROMISE", len(ids("ptp_proposed") - ids("ptp_confirmed")), "Proposals without an explicit confirmation event", "Check confirmation UX, actual borrower intent and cross-channel event delivery")
        finding("PAYMENT_RECONCILIATION", unresolved_reports, "Reported-paid cases with an outstanding synthetic ledger balance", "Reconcile receipts; do not mark paid from a conversation claim")
        finding("HANDOFF_ACK_OVERDUE", len(unacked), "Simulated handoffs beyond the demo acknowledgment SLO", "Inspect queue ownership and acknowledgment delivery")
        finding("MATURED_PTP_NOT_KEPT", overdue, "Matured confirmed promises not met on time by verified receipts", "Check reconciliation and affordability/support options; do not increase pressure automatically")
        allocated = sum(c["original_minor"] for c in cases)
        recovered = sum(c["original_minor"] - c["balance_minor"] for c in cases)
        cohorts = []
        for label, low, high in (("0-30", 0, 30), ("31-90", 31, 90), ("91+", 91, 3650)):
            group = [c for c in cases if low <= c["dpd"] <= high]
            if group:
                cohorts.append({"dpd_bucket": label, "cases": len(group), "fully_paid_cases": sum(c["status"] == "PAID" for c in group),
                                "note": "Descriptive synthetic cohort; not a causal effect or underwriting recommendation"})
        return {"synthetic": True, "as_of": at.isoformat(), "policy": POLICY,
                "scope": "All allocated cases and ingested events for this local operator; no production data",
                "case_count": len(cases), "event_count": len(events), "funnel": funnel,
                "funnel_definition": "Unique cases intersected cumulatively through the PTP path; direct payments are reported separately",
                "direct_paid_cases": len(paid) - funnel[-1]["cases"],
                "recovery": {"currency": "INR", "allocated_minor": allocated, "verified_recovered_minor": recovered, "rate": recovered / allocated if allocated else None},
                "promises": {"confirmed": len(confirmed), "matured_denominator": len(matured), "kept_on_time": kept,
                             "kept_rate": kept / len(matured) if matured else None},
                "latency": latency, "observed_pipeline_p95_ms": percentile(total_latency, .95),
                "largest_stage_p95": max(latency, key=lambda item: item["p95_ms"]) if latency else None,
                "latency_definition": "Nearest-rank percentiles of adapter-supplied synthetic stage durations; totals exclude queueing/transport and are not measured telephony latency",
                "bottlenecks": findings, "dpd_cohorts": cohorts,
                "sample_warning": "Small synthetic sample; no statistical significance, production performance or vendor comparison established" if len(cases) < 20 else "Synthetic data only; no causal or production claim",
                "evidence": {"control_version": POLICY["version"], "audit_event_count": len(events),
                             "controls_demonstrated": ["explicit_promise_confirmation", "operator_scoped_access", "borrower_contact_cap", "hold_suppression", "receipt_deduplication"],
                             "certification": False, "external_grc_export": "Aggregate JSON only; no Arcbase integration or framework compliance asserted"}}
