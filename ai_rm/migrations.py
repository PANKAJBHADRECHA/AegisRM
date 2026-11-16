import sqlite3


VERSION = 3
STATEMENTS = (
    """CREATE TABLE rm_sessions(session_id TEXT PRIMARY KEY REFERENCES sessions(id),
      mode TEXT NOT NULL DEFAULT 'rm_synthetic', scenario TEXT NOT NULL, stage TEXT NOT NULL,
      assigned_rm TEXT NOT NULL, assignment_version INTEGER NOT NULL DEFAULT 1,
      release_id TEXT NOT NULL, suppressed TEXT NOT NULL DEFAULT '[]',
      open_question TEXT, closure_reason TEXT, failures INTEGER NOT NULL DEFAULT 0,
      notice_version TEXT NOT NULL, consent_at TEXT, last_command TEXT)""",
    """CREATE TABLE rm_facts(id TEXT PRIMARY KEY, session_id TEXT NOT NULL REFERENCES rm_sessions(session_id),
      key TEXT NOT NULL, value TEXT NOT NULL, status TEXT NOT NULL, source TEXT NOT NULL,
      purpose TEXT NOT NULL, collected TEXT NOT NULL, expires TEXT NOT NULL,
      confirmation_source TEXT, superseded_by TEXT)""",
    """CREATE TABLE rm_drafts(id TEXT PRIMARY KEY, session_id TEXT NOT NULL REFERENCES rm_sessions(session_id),
      status TEXT NOT NULL, envelope TEXT NOT NULL, binding TEXT NOT NULL,
      created TEXT NOT NULL, expires TEXT NOT NULL, reviewer TEXT, disposition_at TEXT)""",
    """CREATE TABLE rm_commands(actor TEXT NOT NULL, command_id TEXT NOT NULL,
      fingerprint TEXT NOT NULL, response TEXT NOT NULL, PRIMARY KEY(actor,command_id))""",
    """CREATE TABLE rm_history(seq INTEGER PRIMARY KEY AUTOINCREMENT,
      session_id TEXT NOT NULL REFERENCES rm_sessions(session_id), command_id TEXT NOT NULL,
      kind TEXT NOT NULL, reason TEXT NOT NULL, state_version INTEGER NOT NULL, at TEXT NOT NULL)""",
    """CREATE TABLE rm_publications(id TEXT PRIMARY KEY, session_id TEXT NOT NULL REFERENCES rm_sessions(session_id),
      draft_id TEXT NOT NULL UNIQUE REFERENCES rm_drafts(id), text TEXT NOT NULL, text_hash TEXT NOT NULL,
      envelope TEXT NOT NULL, reviewer TEXT NOT NULL, state_version INTEGER NOT NULL, at TEXT NOT NULL)""",
    """CREATE TABLE rm_releases(id TEXT PRIMARY KEY, manifest TEXT NOT NULL, status TEXT NOT NULL,
      author TEXT NOT NULL, approver TEXT, evaluation TEXT, created TEXT NOT NULL)""",
    """CREATE TABLE rm_revocations(evidence_id TEXT NOT NULL, version TEXT NOT NULL,
      actor TEXT NOT NULL, at TEXT NOT NULL, PRIMARY KEY(evidence_id,version))""",
    "CREATE INDEX rm_facts_session ON rm_facts(session_id,status)",
    "CREATE INDEX rm_drafts_session ON rm_drafts(session_id,status)",
)

PROVIDER_STATEMENTS = (
    """CREATE TABLE IF NOT EXISTS rm_provider_controls(id INTEGER PRIMARY KEY CHECK(id=1),
      killed INTEGER NOT NULL DEFAULT 1, blocked_until REAL NOT NULL DEFAULT 0,
      call_limit INTEGER NOT NULL DEFAULT 0, session_limit INTEGER NOT NULL DEFAULT 0,
      day_limit INTEGER NOT NULL DEFAULT 0, pricing_version TEXT NOT NULL DEFAULT '',
      unit TEXT NOT NULL DEFAULT 'fake_microcredits')""",
    "INSERT OR IGNORE INTO rm_provider_controls(id) VALUES(1)",
    """CREATE TABLE IF NOT EXISTS rm_jobs(id TEXT PRIMARY KEY,
      session_id TEXT NOT NULL REFERENCES rm_sessions(session_id), actor TEXT NOT NULL,
      request_id TEXT NOT NULL, fingerprint TEXT NOT NULL, kind TEXT NOT NULL,
      status TEXT NOT NULL, binding TEXT NOT NULL, context TEXT NOT NULL,
      created REAL NOT NULL, deadline REAL NOT NULL, dispatched REAL,
      cancelled INTEGER NOT NULL DEFAULT 0, result TEXT, error_at REAL,
      UNIQUE(actor,request_id))""",
    """CREATE UNIQUE INDEX IF NOT EXISTS rm_job_session_lease ON rm_jobs(session_id)
      WHERE status IN ('QUEUED','DISPATCHING','UNCERTAIN')""",
    """CREATE TABLE IF NOT EXISTS rm_reservations(job_id TEXT PRIMARY KEY REFERENCES rm_jobs(id),
      session_id TEXT NOT NULL, day TEXT NOT NULL, maximum INTEGER NOT NULL,
      held INTEGER NOT NULL, spent INTEGER NOT NULL DEFAULT 0,
      pricing_version TEXT NOT NULL, unit TEXT NOT NULL, receipt TEXT)""",
)

WORKFLOW_STATEMENTS = (
    """CREATE TABLE IF NOT EXISTS rm_runtime(session_id TEXT PRIMARY KEY REFERENCES rm_sessions(session_id),
      consent_generation INTEGER NOT NULL DEFAULT 0, interaction_generation INTEGER NOT NULL DEFAULT 0)""",
    "INSERT OR IGNORE INTO rm_runtime(session_id) SELECT session_id FROM rm_sessions",
    """CREATE TABLE IF NOT EXISTS rm_inputs(session_id TEXT NOT NULL REFERENCES rm_sessions(session_id),
      command_id TEXT NOT NULL, text_hash TEXT NOT NULL, version INTEGER NOT NULL,
      PRIMARY KEY(session_id,command_id))""",
    """CREATE TABLE IF NOT EXISTS rm_recordings(id TEXT PRIMARY KEY, session_id TEXT NOT NULL REFERENCES rm_sessions(session_id),
      consent_generation INTEGER NOT NULL, interaction_generation INTEGER NOT NULL, version INTEGER NOT NULL,
      status TEXT NOT NULL, duration_ms INTEGER, audio_hash TEXT, job_id TEXT UNIQUE,
      created REAL NOT NULL, expires REAL NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS rm_transcripts(id TEXT PRIMARY KEY, session_id TEXT NOT NULL REFERENCES rm_sessions(session_id),
      recording_id TEXT NOT NULL UNIQUE REFERENCES rm_recordings(id), job_id TEXT NOT NULL UNIQUE REFERENCES rm_jobs(id),
      revision INTEGER NOT NULL, text TEXT, text_hash TEXT NOT NULL, status TEXT NOT NULL,
      binding TEXT NOT NULL, expires REAL NOT NULL, submitted_input_id TEXT)""",
    """CREATE TABLE IF NOT EXISTS rm_playbacks(id TEXT PRIMARY KEY, session_id TEXT NOT NULL REFERENCES rm_sessions(session_id),
      publication_id TEXT NOT NULL REFERENCES rm_publications(id), job_id TEXT NOT NULL REFERENCES rm_jobs(id),
      status TEXT NOT NULL, binding TEXT NOT NULL, audio_hash TEXT NOT NULL, expires REAL NOT NULL)""",
)


def migrate(db):
    db.execute("BEGIN IMMEDIATE")
    try:
        db.execute("CREATE TABLE IF NOT EXISTS rm_schema(version INTEGER PRIMARY KEY)")
        current = db.execute("SELECT COALESCE(MAX(version),0) FROM rm_schema").fetchone()[0]
        if current > VERSION:
            raise RuntimeError("Database schema is newer than this application")
        if current < 1:
            for statement in STATEMENTS:
                db.execute(statement)
            db.execute("INSERT INTO rm_schema VALUES(1)")
        if current < 2:
            for statement in PROVIDER_STATEMENTS:
                db.execute(statement)
            db.execute("INSERT INTO rm_schema VALUES(2)")
        if current < 3:
            for statement in WORKFLOW_STATEMENTS:
                db.execute(statement)
            db.execute("INSERT INTO rm_schema VALUES(3)")
        db.execute("COMMIT")
    except BaseException:
        db.execute("ROLLBACK")
        raise


def backup(db, destination):
    with sqlite3.connect(destination) as target:
        db.backup(target)
