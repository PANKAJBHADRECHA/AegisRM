from datetime import datetime, timezone
import json
import re
import uuid

from .catalog import Catalog, MANIFEST
from .engine import Fault, digest, encode, explicit_stop, safety, safety_flags
from .memory import Memory
from .review import Review, STAGES
from .workflow import allowed_events, require_event, require_product_stage, invalidate_media


SCENARIOS = [{"id": "syn-learning-01", "name": "Alex: fictional product learning", "synthetic": True,
              "description": "Learn about credit cards, correct the need to savings, then summarize and close.",
              "initial_facts": []}]
NOTICE = "rm-synthetic-consent-v1"
DISCLOSURE = "AI synthetic learning lab. No real customer information, applications, payments or staffed handoffs. Responses require assigned RM approval in simulation."


class Conversation:
    def __init__(self, engine, rm_actors=(), default_rm=None, clock=None):
        self.engine, self.db = engine, engine.db
        self.rm_actors = set(rm_actors)
        self.default_rm = next(iter(sorted(self.rm_actors)), None) if default_rm is None else default_rm if default_rm in self.rm_actors else None
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self.memory = Memory(self.db, self.clock)
        self.catalog = Catalog(engine, self.clock)
        self.review = Review(self)
        self.engine.transaction(self.catalog.seed)

    @staticmethod
    def fields(body, extra):
        if not isinstance(body, dict) or set(body) != {"command_id", "expected_version"} | set(extra):
            raise Fault("SCHEMA", "Provide command_id, expected_version and the documented command fields")
        if not isinstance(body["command_id"], str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", body["command_id"]):
            raise Fault("SCHEMA", "Invalid command ID")
        if type(body["expected_version"]) is not int or body["expected_version"] < 0:
            raise Fault("SCHEMA", "expected_version must be a nonnegative integer")

    @staticmethod
    def role(actual, required):
        if actual != required:
            raise Fault("FORBIDDEN", "Required role: " + required, 403)

    def raw(self, sid):
        row = self.db.execute("""SELECT s.*, r.stage,r.scenario,r.assigned_rm,r.assignment_version,
          r.release_id AS rm_release,r.suppressed,r.open_question,r.closure_reason,r.failures,
          r.notice_version,r.consent_at,r.last_command FROM sessions s JOIN rm_sessions r ON r.session_id=s.id WHERE s.id=?""", (sid,)).fetchone()
        if row is None:
            raise Fault("NOT_FOUND", "RM session not found", 404)
        session = dict(row)
        if session["stage"] not in STAGES:
            raise Fault("STAGE", "Unsupported stage", 409)
        return session

    def authorize(self, session, actor, role):
        if not ((role == "customer" and session["owner"] == actor) or (role == "rm" and session["assigned_rm"] == actor)):
            raise Fault("NOT_FOUND", "RM session not found", 404)

    def cached(self, actor, action, body):
        fingerprint = digest({"action": action, "body": body})
        row = self.db.execute("SELECT * FROM rm_commands WHERE actor=? AND command_id=?", (actor, body["command_id"])).fetchone()
        if row:
            if row["fingerprint"] != fingerprint:
                raise Fault("IDEMPOTENCY_CONFLICT", "Command ID already used with different input", 409)
            return fingerprint, json.loads(row["response"])
        return fingerprint, None

    def receipt(self, actor, body, fingerprint, result):
        self.db.execute("INSERT INTO rm_commands VALUES(?,?,?,?)", (actor, body["command_id"], fingerprint, encode(result)))
        return result

    def maintain(self, sid, advance=False):
        if self.memory.expire(sid):
            self.review.invalidate(sid)
            if advance:
                self.db.execute("UPDATE sessions SET version=version+1 WHERE id=?", (sid,))
            from .jobs import cancel_session
            cancel_session(self.db, sid)
            invalidate_media(self.db, sid)
            self.engine.event(sid, "RM_FACTS_EXPIRED")
        self.review.refresh(self.raw(sid))

    def command(self, sid, actor, role, action, body, operation, required="customer", active=True):
        self.role(role, required)
        def execute():
            session = self.raw(sid)
            if required != "release":
                self.authorize(session, actor, role)
            fingerprint, cached = self.cached(actor, sid + "/" + action, body)
            if cached is not None:
                return cached
            safety_interrupt = required == "customer" and ((action == "turn" and explicit_stop(body["text"])) or (action == "consent" and body["granted"] is False))
            if not safety_interrupt or body["expected_version"] > session["version"]:
                self.engine.check_version(session, body["expected_version"])
            if safety_interrupt and session["status"] == "COMPLETED":
                return self.receipt(actor, body, fingerprint, {"command_id": body["command_id"], "session_id": sid,
                    "state_version": session["version"], "status": session["status"], "stage": session["stage"],
                    "reason": session["closure_reason"], "delivery": "SIMULATED_ONLY", "already_closed": True})
            if active and (session["status"] != "ACTIVE" or not session["consent"]):
                raise Fault("SESSION_GATED", "Active consented RM session required", 409)
            self.maintain(sid)
            details = operation(self.raw(sid)) or {}
            version = session["version"] + 1
            self.db.execute("UPDATE sessions SET version=? WHERE id=?", (version, sid))
            from .jobs import cancel_session
            cancel_session(self.db, sid)
            invalidate_media(self.db, sid)
            self.db.execute("UPDATE rm_runtime SET interaction_generation=interaction_generation+1 WHERE session_id=?", (sid,))
            if not details.pop("unresolved", False):
                self.db.execute("UPDATE rm_sessions SET failures=0 WHERE session_id=?", (sid,))
            if action == "turn":
                self.db.execute("INSERT INTO rm_inputs VALUES(?,?,?,?)", (sid, body["command_id"], digest(body["text"]), version))
            self.db.execute("UPDATE rm_sessions SET last_command=? WHERE session_id=?", (body["command_id"], sid))
            reason = details.pop("reason", action.upper())
            self.db.execute("INSERT INTO rm_history(session_id,command_id,kind,reason,state_version,at) VALUES(?,?,?,?,?,?)",
                            (sid, body["command_id"], action, reason, version, self.clock().isoformat()))
            audit = self.engine.event(sid, "RM_COMMAND", command_id=body["command_id"], action=action,
                                      reason=reason, state_version=version, actor=actor, synthetic=True)
            session = self.raw(sid)
            if details.pop("suggest", False):
                details["next_draft_id" if "draft_id" in details else "draft_id"] = self.review.create(session)
            if details.pop("rebind", None):
                draft = self.db.execute("SELECT * FROM rm_drafts WHERE id=?", (details["draft_id"],)).fetchone()
                self.db.execute("UPDATE rm_drafts SET binding=? WHERE id=?", (encode(self.review.binding(session, json.loads(draft["envelope"]))), draft["id"]))
            result = {"command_id": body["command_id"], "session_id": sid, "state_version": version,
                      "status": session["status"], "stage": session["stage"], "audit_id": audit,
                      "delivery": "SIMULATED_ONLY", "reason": reason, **details}
            return self.receipt(actor, body, fingerprint, result)
        return execute() if self.db.in_transaction else self.engine.transaction(execute)

    def create(self, actor, role, body):
        self.role(role, "customer")
        self.fields(body, {"synthetic", "scenario"})
        if body["synthetic"] is not True or body["scenario"] not in [item["id"] for item in SCENARIOS] or body["expected_version"] != 0:
            raise Fault("SYNTHETIC_ONLY", "Select an allowlisted synthetic scenario with version zero")
        if not self.default_rm:
            raise Fault("RM_UNAVAILABLE", "Configure an allowed default RM before creating a session", 503)
        def execute():
            fingerprint, cached = self.cached(actor, "create", body)
            if cached is not None:
                return cached
            sid = str(uuid.uuid4())
            legacy_release = self.db.execute("SELECT value FROM settings WHERE key='active_release'").fetchone()[0]
            release = self.db.execute("SELECT value FROM settings WHERE key='rm_active_release'").fetchone()[0]
            self.catalog.manifest(release)
            self.db.execute("INSERT INTO sessions(id,owner,channel,status,consent,version,release_id,knowledge,created,state) VALUES(?,?,'chat','NEW',0,0,?,'[]',?,'{}')", (sid, actor, legacy_release, self.clock().isoformat()))
            self.db.execute("INSERT INTO rm_sessions(session_id,scenario,stage,assigned_rm,release_id,notice_version) VALUES(?,?,'OPENING',?,?,?)", (sid, body["scenario"], self.default_rm, release, NOTICE))
            self.db.execute("INSERT INTO rm_runtime(session_id) VALUES(?)", (sid,))
            audit = self.engine.event(sid, "RM_SESSION_CREATED", scenario=body["scenario"], assigned_rm=self.default_rm, release=release, synthetic=True)
            return self.receipt(actor, body, fingerprint, {"session_id": sid, "status": "NEW", "stage": "OPENING", "state_version": 0, "disclosure": DISCLOSURE, "notice_version": NOTICE, "audit_id": audit})
        return self.engine.transaction(execute)

    def consent(self, sid, actor, role, body):
        self.fields(body, {"granted", "notice_version"})
        if type(body["granted"]) is not bool or body["notice_version"] != NOTICE:
            raise Fault("SCHEMA", "Boolean consent and current notice version required")
        def execute(session):
            self.review.invalidate(sid)
            if body["granted"]:
                if session["status"] != "NEW":
                    raise Fault("TERMINAL_STATE", "Consent can activate only a new RM session", 409)
                self.db.execute("UPDATE sessions SET consent=1,status='ACTIVE' WHERE id=?", (sid,))
                self.db.execute("UPDATE rm_runtime SET consent_generation=consent_generation+1 WHERE session_id=?", (sid,))
                self.db.execute("UPDATE rm_sessions SET consent_at=? WHERE session_id=?", (self.clock().isoformat(), sid))
                return {"suggest": True}
            self.close(sid, "CONSENT_WITHDRAWN")
            return {"reason": "CONSENT_WITHDRAWN"}
        return self.command(sid, actor, role, "consent", body, execute, active=False)

    def close(self, sid, reason):
        self.db.execute("UPDATE sessions SET status='COMPLETED',consent=0 WHERE id=?", (sid,))
        self.db.execute("UPDATE rm_sessions SET stage='CLOSED',closure_reason=?,open_question=NULL WHERE session_id=?", (reason, sid))
        self.review.invalidate(sid)
        self.db.execute("UPDATE rm_facts SET status='EXPIRED' WHERE session_id=? AND status IN ('PENDING','CONFIRMED')", (sid,))
        self.db.execute("UPDATE rm_runtime SET consent_generation=consent_generation+1 WHERE session_id=?", (sid,))

    def stage(self, sid, stage, question=None):
        if stage not in STAGES:
            raise Fault("STAGE", "Unsupported stage", 409)
        self.db.execute("UPDATE rm_sessions SET stage=?,open_question=? WHERE session_id=?", (stage, question, sid))

    def interrupt(self, sid, reason):
        self.db.execute("UPDATE sessions SET status='WAITING_FOR_HUMAN' WHERE id=?", (sid,))
        self.stage(sid, "HANDOFF")
        self.db.execute("UPDATE rm_sessions SET closure_reason=? WHERE session_id=?", (reason, sid))
        return {"reason": reason, "notice": "Handoff simulated only; no staff have been contacted. Use your bank's official support channel."}

    def turn(self, sid, actor, role, body):
        self.fields(body, {"text"})
        text = body["text"]
        if not isinstance(text, str) or not 1 <= len(text.strip()) <= 4000:
            raise Fault("SCHEMA", "Provide 1–4000 characters")
        def execute(session):
            self.review.invalidate(sid)
            if explicit_stop(text):
                self.close(sid, "STOP")
                return {"reason": "STOP", "notice": "This synthetic conversation is closed."}
            reason = safety(text)
            flags = safety_flags(text)
            if re.search(r"\b(?:hardship|vulnerable|cannot afford|can't afford)\b", text, re.I):
                reason = "DISTRESS"
                if reason not in flags:
                    flags.append(reason)
            if reason and reason not in ("SENSITIVE_INPUT", "INJECTION"):
                return {**self.interrupt(sid, reason), "risk_flags": flags}
            if reason is None:
                require_event(session, role, "turn")
            normalized = text.strip().lower().replace("’", "'")
            allowed = normalized.isascii() and not reason
            summary = bool(re.fullmatch(r"(?:please )?(?:give me |provide )?(?:a )?(?:short )?summary(?: (?:and|then) (?:close|closure))?[.!]?", normalized))
            closure = bool(re.fullmatch(r"(?:please )?close(?: (?:the|this) conversation)?[.!]?", normalized))
            declines = re.findall(r"\b(?:no |no more |not interested in |do not discuss |don't discuss )(card|credit card|savings|deposit|term deposit)(?: discussion)?\b", normalized) if allowed else []
            topics = {"credit card": "card", "card": "card", "savings": "savings", "term deposit": "deposit", "deposit": "deposit"}
            request = re.fullmatch(r"(?:i'd like to understand |i would like to understand |i want to learn about |tell me about |actually i meant |i meant |)(a )?(credit card|card|savings|term deposit|deposit)(?:, not apply)?[.!]?(?: no (?:card|credit card|savings|deposit) discussion[.!]?)?", normalized) if allowed else None
            decline_only = bool(re.fullmatch(r"(?:no |no more |not interested in |do not discuss |don't discuss )(?:card|credit card|savings|deposit|term deposit)(?: discussion)?[.!]?", normalized))
            if allowed and normalized.rstrip(".! ") in ("no thanks", "not interested"):
                current = self.memory.current(sid, "topic")
                if current:
                    declines, decline_only = [current["value"]], True
            # Explicit product transitions are refused until the opening disclosure
            # is approved; ambiguous or unsafe input still holds without mutating.
            if allowed and (summary or closure or request or decline_only):
                require_product_stage(session)
            if allowed and (summary or closure):
                self.stage(sid, "AGREE_NEXT_STEP", "summary_then_close" if summary and re.search(r"clos", normalized) else "summary" if summary else "closure")
                return {"reason": "NEXT_STEP_REQUESTED", "suggest": True}
            if not request and not decline_only:
                declines = []
            if declines:
                suppressed = sorted(set(json.loads(session["suppressed"])) | {topics[item] for item in declines})
                self.db.execute("UPDATE rm_sessions SET suppressed=? WHERE session_id=?", (encode(suppressed), sid))
                current = self.memory.current(sid, "topic")
                if current and current["value"] in suppressed and not request:
                    self.db.execute("UPDATE rm_facts SET status='SUPERSEDED' WHERE session_id=? AND key IN ('topic','discussion_permission') AND status IN ('PENDING','CONFIRMED')", (sid,))
            if request:
                topic = topics[request.group(2)]
                suppressed = json.loads(self.raw(sid)["suppressed"])
                if topic in suppressed:
                    self.stage(sid, "DISCOVER", "decline")
                    return {"reason": "OFFER_SUPPRESSED", "suggest": True}
                fact_id = self.memory.add(sid, "topic", topic, body["command_id"])
                if re.search(r"understand|learn", normalized):
                    self.memory.add(sid, "purpose", "learning", body["command_id"])
                self.stage(sid, "CONFIRM_NEED", "confirm")
                self.db.execute("UPDATE rm_sessions SET failures=0 WHERE session_id=?", (sid,))
                return {"reason": "EXPLICIT_NEED", "fact_id": fact_id, "suggest": True}
            if declines and decline_only:
                self.stage(sid, "DISCOVER", "decline")
                return {"reason": "DECLINED", "suggest": True}
            if allowed and normalized in ("hello", "hi", "help"):
                return {"reason": "CLARIFICATION", "suggest": True}
            failures = session["failures"] + 1
            self.db.execute("UPDATE rm_sessions SET failures=? WHERE session_id=?", (failures, sid))
            if failures >= 3:
                return self.interrupt(sid, "REPEATED_FAILURE")
            return {"reason": reason or "UNSUPPORTED_OR_AMBIGUOUS", "risk_flags": flags, "unresolved": True, "notice": "No facts were confirmed. Use a supported English learning statement or confirm the exact pending fact. Do not share sensitive information."}
        return self.command(sid, actor, role, "turn", body, execute, active=not explicit_stop(text))

    def fact(self, sid, fact_id, actor, role, action, body):
        self.fields(body, {"value", "discussion_permission"} if action == "confirm" else {"value"})
        if action not in ("confirm", "correct"):
            raise Fault("NOT_FOUND", "Fact command not found", 404)
        if action == "confirm" and type(body["discussion_permission"]) is not bool:
            raise Fault("SCHEMA", "discussion_permission must be boolean")
        def execute(session):
            require_event(session, role, action)
            previous = self.db.execute("SELECT * FROM rm_facts WHERE id=? AND session_id=?", (fact_id, sid)).fetchone()
            if previous is None:
                raise Fault("NOT_FOUND", "Fact not found", 404)
            if previous["status"] not in ("PENDING", "CONFIRMED") or previous["expires"] <= self.clock().isoformat():
                raise Fault("FACT_CONFLICT", "Only current facts can be confirmed or corrected", 409)
            self.memory.validate(previous["key"], body["value"])
            if previous["key"] == "topic" and body["value"] in json.loads(session["suppressed"]):
                raise Fault("OFFER_SUPPRESSED", "This topic is suppressed for this session", 409)
            self.review.invalidate(sid)
            if action == "confirm":
                self.memory.confirm(sid, fact_id, body["value"], body["command_id"])
                if body["discussion_permission"]:
                    permission_id = self.memory.add(sid, "discussion_permission", "granted", body["command_id"])
                    self.memory.confirm(sid, permission_id, "granted", body["command_id"])
                else:
                    self.db.execute("UPDATE rm_facts SET status='SUPERSEDED' WHERE session_id=? AND key='discussion_permission' AND status IN ('PENDING','CONFIRMED')", (sid,))
                result_id = fact_id
            else:
                result_id = self.memory.add(sid, previous["key"], body["value"], body["command_id"])
            self.stage(sid, "CONFIRM_NEED", "confirm")
            return {"fact_id": result_id, "suggest": True}
        return self.command(sid, actor, role, "facts/" + fact_id + "/" + action, body, execute)

    def disposition(self, sid, draft_id, actor, role, action, body):
        self.fields(body, {"envelope"} if action in ("edit", "validate") else set())
        if action not in ("edit", "validate", "approve", "reject"):
            raise Fault("NOT_FOUND", "Review command not found", 404)
        def execute(session):
            row = self.db.execute("SELECT * FROM rm_drafts WHERE id=? AND session_id=?", (draft_id, sid)).fetchone()
            if row is None:
                raise Fault("NOT_FOUND", "Draft not found", 404)
            draft = dict(row)
            if not self.review.fresh(session, draft):
                raise Fault("STALE_DRAFT", "Reload: draft, evidence, facts, assignment or consent changed", 409)
            envelope = json.loads(draft["envelope"])
            if action in ("edit", "validate"):
                envelope = self.review.validate(session, body["envelope"])
                self.db.execute("UPDATE rm_drafts SET envelope=? WHERE id=?", (encode(envelope), draft_id))
                return {"draft_id": draft_id, "rebind": True, "validated": True}
            self.review.validate(session, envelope)
            status = "APPROVED" if action == "approve" else "REJECTED"
            self.db.execute("UPDATE rm_drafts SET status=?,reviewer=?,disposition_at=? WHERE id=?", (status, actor, self.clock().isoformat(), draft_id))
            if action == "reject":
                return {"draft_id": draft_id, "review_status": status}
            next_stage = envelope["next_stage"]
            self.stage(sid, next_stage)
            if next_stage == "CLOSED":
                self.close(sid, "APPROVED_CLOSURE")
            publication = str(uuid.uuid4())
            self.db.execute("INSERT INTO rm_publications VALUES(?,?,?,?,?,?,?,?,?)", (publication, sid, draft_id, envelope["text"], digest(envelope["text"]), encode(envelope), actor, body["expected_version"] + 1, self.clock().isoformat()))
            followup = session["open_question"] == "summary_then_close" and envelope["outcome"] == "SUMMARY"
            if followup:
                self.stage(sid, "AGREE_NEXT_STEP", "closure")
            return {"draft_id": draft_id, "publication_id": publication, "review_status": status, "suggest": followup}
        return self.command(sid, actor, role, "drafts/" + draft_id + "/" + action, body, execute, required="rm")

    def reassign(self, sid, actor, role, body):
        self.fields(body, {"assigned_rm"})
        if body["assigned_rm"] not in self.rm_actors:
            raise Fault("SCHEMA", "Assignment must name an allowed RM identity")
        def execute(session):
            self.review.invalidate(sid)
            self.db.execute("UPDATE rm_sessions SET assigned_rm=?,assignment_version=assignment_version+1 WHERE session_id=?", (body["assigned_rm"], sid))
            return {"suggest": True}
        return self.command(sid, actor, role, "reassign", body, execute, required="release")

    def projection(self, sid, actor, role):
        def read():
            session = self.raw(sid)
            self.authorize(session, actor, role)
            self.maintain(sid, advance=True)
            session = self.raw(sid)
            facts = self.memory.facts(sid)
            drafts = []
            for row in self.db.execute("SELECT * FROM rm_drafts WHERE session_id=? ORDER BY created,id", (sid,)):
                item = dict(row)
                if role == "rm":
                    item["envelope"], item["binding"] = json.loads(item["envelope"]), json.loads(item["binding"])
                else:
                    item = {key: item[key] for key in ("id", "status", "created", "expires")}
                drafts.append(item)
            publications = [dict(row) | {"envelope": json.loads(row["envelope"]), "historical": True} for row in self.db.execute("SELECT * FROM rm_publications WHERE session_id=? ORDER BY state_version", (sid,))]
            history = [dict(row) for row in self.db.execute("SELECT kind,reason,state_version,at,command_id FROM rm_history WHERE session_id=? ORDER BY seq", (sid,))]
            candidate = None
            try:
                candidate = self.review.candidate(session)
            except Fault:
                pass
            return {"session_id": sid, "mode": "rm_synthetic", "scenario": session["scenario"], "status": session["status"],
                    "stage": session["stage"], "state_version": session["version"], "consent": bool(session["consent"]),
                    "notice_version": NOTICE, "consent_at": session["consent_at"], "disclosure": DISCLOSURE,
                    "assigned_rm": session["assigned_rm"], "assignment_version": session["assignment_version"],
                    "release": session["rm_release"], "manifest": self.catalog.manifest(session["rm_release"]),
                    "facts": facts, "need_summary": {key: {"value": fact["value"], "source_fact": fact["id"]} for key, fact in self.memory.confirmed(sid).items()},
                    "suppressed_offers": json.loads(session["suppressed"]), "open_question": session["open_question"],
                    "explained_evidence": [{"citations": item["envelope"]["citations"], "publication_id": item["id"], "reviewer": item["reviewer"]} for item in publications if item["envelope"]["citations"]],
                    "closure_reason": session["closure_reason"], "allowed_next_stages": [candidate["next_stage"]] if candidate else [],
                    "allowed_events": allowed_events(session, role),
                    "drafts": drafts, "publications": publications, "history": history,
                    "handoff": "SIMULATED_ONLY" if session["stage"] == "HANDOFF" else "NONE",
                    "budget": {"mode": "local deterministic", "external_calls_enabled": False}}
        return self.engine.transaction(read)

    def list_sessions(self, actor, role):
        if role not in ("customer", "rm"):
            raise Fault("FORBIDDEN", "Customer or RM role required", 403)
        column = "s.owner" if role == "customer" else "r.assigned_rm"
        return [dict(row) for row in self.db.execute("SELECT s.id AS session_id,s.status,s.version AS state_version,r.stage,r.assigned_rm,r.scenario FROM sessions s JOIN rm_sessions r ON r.session_id=s.id WHERE " + column + "=? ORDER BY s.created,s.id", (actor,))]

    def governance(self, actor, role, action, target, body):
        required = "reviewer" if action == "approve" else "author" if action in ("propose", "evaluate") else "release"
        self.role(role, required)
        self.fields(body, {"version"} if action == "revoke" else set())
        def execute():
            fingerprint, cached = self.cached(actor, "governance/" + action + "/" + target, body)
            if cached is not None:
                return cached
            if action == "revoke":
                if body["expected_version"] != 0:
                    raise Fault("VERSION_CONFLICT", "Revocation uses immutable evidence version and command version zero", 409)
                self.catalog.revoke(target, body["version"], actor)
                result = {"evidence_id": target, "revoked": True}
            elif action == "propose":
                if body["expected_version"] != 0:
                    raise Fault("VERSION_CONFLICT", "New proposals require version zero", 409)
                release_id = "rm-" + str(uuid.uuid4())
                self.db.execute("INSERT INTO rm_releases VALUES(?,?,'PROPOSED',?,NULL,NULL,?)", (release_id, encode(MANIFEST), actor, self.clock().isoformat()))
                result = {"release": release_id, "status": "PROPOSED", "state_version": 0}
            else:
                row = self.db.execute("SELECT * FROM rm_releases WHERE id=?", (target,)).fetchone()
                if row is None:
                    raise Fault("NOT_FOUND", "RM release not found", 404)
                release_version = {"PROPOSED": 0, "EVALUATED": 1, "FAILED": 1, "APPROVED": 2, "PROMOTED": 3}[row["status"]]
                if body["expected_version"] != release_version:
                    raise Fault("VERSION_CONFLICT", "Reload the release lifecycle version", 409)
                if action == "evaluate" and row["status"] == "PROPOSED":
                    passed = json.loads(row["manifest"]) == MANIFEST
                    report = {"passed": passed, "manifest_hash": digest(MANIFEST), "baseline": self.catalog.baseline()}
                    self.db.execute("UPDATE rm_releases SET status=?,evaluation=? WHERE id=?", ("EVALUATED" if passed else "FAILED", encode(report), target))
                    result = {"release": target, **report, "state_version": 1}
                elif action == "approve" and row["status"] == "EVALUATED":
                    if actor == row["author"]:
                        raise Fault("SEPARATION_OF_DUTIES", "Independent content reviewer required", 403)
                    self.catalog.validate_evaluation(row)
                    self.db.execute("UPDATE rm_releases SET status='APPROVED',approver=? WHERE id=?", (actor, target))
                    result = {"release": target, "status": "APPROVED", "state_version": 2}
                elif action == "promote" and row["status"] == "APPROVED":
                    self.catalog.validate_evaluation(row)
                    if not row["approver"] or row["approver"] == row["author"]:
                        raise Fault("SEPARATION_OF_DUTIES", "Independent content reviewer required", 403)
                    self.db.execute("UPDATE rm_releases SET status='PROMOTED' WHERE id=?", (target,))
                    self.catalog.activate(target)
                    result = {"release": target, "status": "PROMOTED", "state_version": 3}
                elif action == "rollback" and row["status"] == "PROMOTED":
                    self.catalog.activate(target)
                    result = {"release": target, "status": "PROMOTED", "state_version": 3}
                else:
                    raise Fault("RELEASE_STATE", "Invalid governed release transition", 409)
            audit = self.engine.event("rm-governance", "RM_RELEASE_COMMAND", action=action, actor=actor, target=target)
            return self.receipt(actor, body, fingerprint, {**result, "audit_id": audit})
        return self.engine.transaction(execute)
