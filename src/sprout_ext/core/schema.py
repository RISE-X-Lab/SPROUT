"""Single PostgreSQL DDL owner for all sprout_ext tables, indexes, and views."""

from __future__ import annotations

from psycopg import Connection

SCHEMA_LOCK = 1397772884


def ensure_store_base(db: Connection) -> None:
    """Initialize or validate the root sprout_store version and sessions table."""
    db.execute(f"SELECT pg_advisory_xact_lock({SCHEMA_LOCK})")
    if db.execute("SELECT to_regclass('sprout_store')").fetchone() == (None,):
        if db.execute("SELECT 1 FROM pg_tables WHERE schemaname='public' LIMIT 1").fetchone():
            raise ValueError("unrecognized database")
        db.execute("CREATE TABLE sprout_store (version INTEGER PRIMARY KEY)")
        db.execute("INSERT INTO sprout_store VALUES (1)")
        db.execute("""
            CREATE TABLE sessions (
                subject TEXT NOT NULL, role TEXT NOT NULL, experiment TEXT NOT NULL,
                epoch BIGINT NOT NULL, expires_at BIGINT NOT NULL,
                token_hash BYTEA UNIQUE, verifier BYTEA,
                PRIMARY KEY (subject, role, experiment)
            )
        """)
    elif db.execute("SELECT version FROM sprout_store").fetchall() != [(1,)]:
        raise ValueError("unrecognized store version")


def ensure_submissions(db: Connection) -> None:
    """Create input_bundles and submitted_tasks tables."""
    db.execute("""
        CREATE TABLE IF NOT EXISTS input_bundles (
            digest TEXT PRIMARY KEY NOT NULL, payload BYTEA NOT NULL
        )
    """)
    db.execute("""
        CREATE TABLE IF NOT EXISTS submitted_tasks (
            submission_order BIGINT GENERATED ALWAYS AS IDENTITY UNIQUE,
            request_body BYTEA NOT NULL, request_digest TEXT NOT NULL,
            task_id TEXT PRIMARY KEY NOT NULL, experiment TEXT NOT NULL,
            subject TEXT NOT NULL, submission_key TEXT NOT NULL,
            digest TEXT NOT NULL REFERENCES input_bundles(digest),
            state TEXT NOT NULL DEFAULT 'queued',
            UNIQUE (experiment, subject, submission_key)
        )
    """)


def ensure_strategy_requests(db: Connection) -> None:
    """Create strategy_requests table after searches."""
    db.execute(f"SELECT pg_advisory_xact_lock({SCHEMA_LOCK})")
    db.execute("""
        CREATE TABLE IF NOT EXISTS strategy_requests(
            experiment TEXT,search TEXT REFERENCES searches,consumer TEXT,request TEXT,
            specification TEXT NOT NULL,handles TEXT[] NOT NULL,
            PRIMARY KEY(experiment,search,consumer,request))
    """)


def ensure_leases(db: Connection) -> None:
    """Create task_leases, uniqueness indexes, and late_outputs."""
    db.execute(f"SELECT pg_advisory_xact_lock({SCHEMA_LOCK})")
    db.execute("""
        CREATE TABLE IF NOT EXISTS task_leases (
            task_id TEXT NOT NULL REFERENCES submitted_tasks, experiment TEXT NOT NULL,
            generation BIGINT NOT NULL, attempt TEXT UNIQUE NOT NULL,
            subject TEXT NOT NULL, epoch BIGINT NOT NULL, request_id TEXT NOT NULL,
            token_hash BYTEA NOT NULL, claimed_at DOUBLE PRECISION NOT NULL,
            expires_at DOUBLE PRECISION NOT NULL, sequence BIGINT NOT NULL DEFAULT 0,
            result_digest TEXT, UNIQUE (experiment, subject, epoch, request_id)
        )
    """)
    db.execute("""
        ALTER TABLE task_leases DROP CONSTRAINT IF EXISTS task_leases_pkey,
            ADD COLUMN IF NOT EXISTS cause TEXT,
            ADD COLUMN IF NOT EXISTS evidence JSONB,
            ADD COLUMN IF NOT EXISTS stop JSONB,
            ADD COLUMN IF NOT EXISTS parent TEXT,
            ADD COLUMN IF NOT EXISTS frozen TEXT;
        CREATE UNIQUE INDEX IF NOT EXISTS task_generation ON task_leases(task_id,generation);
        CREATE UNIQUE INDEX IF NOT EXISTS task_writer ON task_leases(task_id)
            WHERE cause IS NULL AND result_digest IS NULL;
        CREATE UNIQUE INDEX IF NOT EXISTS task_winner ON task_leases(task_id)
            WHERE result_digest IS NOT NULL;
        CREATE TABLE IF NOT EXISTS late_outputs (
            attempt TEXT REFERENCES task_leases(attempt), digest TEXT, payload JSONB NOT NULL,
            PRIMARY KEY(attempt,digest)
        )
    """)


def ensure_results(db: Connection) -> None:
    """Create scripted_results table for sealed attempt payloads."""
    db.execute("""
        CREATE TABLE IF NOT EXISTS scripted_results (
            attempt TEXT PRIMARY KEY REFERENCES task_leases(attempt),
            digest TEXT NOT NULL, payload BYTEA NOT NULL
        )
    """)


def ensure_history(db: Connection) -> None:
    """Create history_streams and history_chunks tables."""
    db.execute(f"SELECT pg_advisory_xact_lock({SCHEMA_LOCK})")
    db.execute("""
        CREATE TABLE IF NOT EXISTS history_streams (
            attempt TEXT PRIMARY KEY, run TEXT NOT NULL, experiment TEXT NOT NULL,
            task TEXT NOT NULL REFERENCES submitted_tasks, generation BIGINT NOT NULL,
            subject TEXT NOT NULL, conflict BOOLEAN NOT NULL DEFAULT false,
            final BIGINT, raw_count BIGINT, stream_hash TEXT,
            UNIQUE (experiment,run), UNIQUE (attempt,run)
        )
    """)
    db.execute("""
        CREATE TABLE IF NOT EXISTS history_chunks (
            attempt TEXT NOT NULL, run TEXT NOT NULL, seq BIGINT NOT NULL CHECK (seq>0),
            body BYTEA NOT NULL, digest TEXT NOT NULL,
            PRIMARY KEY (attempt,run,seq),
            FOREIGN KEY (attempt,run) REFERENCES history_streams(attempt,run)
        )
    """)


def ensure_ledger(db: Connection) -> None:
    """Create ledger accounting tables."""
    db.execute(f"SELECT pg_advisory_xact_lock({SCHEMA_LOCK})")
    db.execute("""
        CREATE TABLE IF NOT EXISTS ledger_accounts (
            id TEXT PRIMARY KEY, experiment TEXT NOT NULL, spending_limit NUMERIC NOT NULL,
            rates JSONB NOT NULL, frozen BOOLEAN NOT NULL DEFAULT FALSE
        );
        CREATE TABLE IF NOT EXISTS ledger_attempts (
            attempt TEXT PRIMARY KEY, account TEXT NOT NULL REFERENCES ledger_accounts,
            bounds JSONB NOT NULL, initial NUMERIC NOT NULL, hold NUMERIC,
            closed BOOLEAN NOT NULL DEFAULT FALSE
        );
        CREATE TABLE IF NOT EXISTS ledger_calls (
            attempt TEXT REFERENCES ledger_attempts, call_id TEXT,
            bounds JSONB, reserved NUMERIC NOT NULL, actual NUMERIC, pending NUMERIC NOT NULL,
            receipt JSONB, evidence JSONB NOT NULL DEFAULT '[]',
            conflict BOOLEAN NOT NULL DEFAULT FALSE,
            PRIMARY KEY(attempt,call_id)
        );
        CREATE TABLE IF NOT EXISTS ledger_decisions (
            attempt TEXT, call_id TEXT, revision INTEGER, selection INTEGER NOT NULL,
            PRIMARY KEY(attempt,call_id,revision),
            FOREIGN KEY(attempt,call_id) REFERENCES ledger_calls,
            CHECK (selection BETWEEN 1 AND revision)
        )
    """)


def ensure_meter(db: Connection) -> None:
    """Create meter_routes table."""
    db.execute(f"SELECT pg_advisory_xact_lock({SCHEMA_LOCK})")
    db.execute("""
        CREATE TABLE IF NOT EXISTS meter_routes (
            attempt TEXT PRIMARY KEY REFERENCES ledger_attempts,
            verifier BYTEA NOT NULL
        )
    """)


def ensure_parents(db: Connection) -> None:
    """Create parent proof, branch, and choice tables."""
    db.execute("""
        CREATE TABLE IF NOT EXISTS parent_inputs (
            id TEXT PRIMARY KEY, experiment TEXT NOT NULL,
            attempt TEXT NOT NULL REFERENCES scripted_results(attempt),
            step INTEGER NOT NULL CHECK(step>0), proof JSONB NOT NULL,
            UNIQUE(attempt,step)
        )
    """)
    db.execute("ALTER TABLE parent_inputs ADD COLUMN IF NOT EXISTS loss_reason TEXT")
    db.execute("""
        CREATE TABLE IF NOT EXISTS parent_branches (
            id TEXT PRIMARY KEY, parent_id TEXT NOT NULL REFERENCES parent_inputs,
            version BIGINT NOT NULL DEFAULT 1, proof_epoch BIGINT,
            needs_choice BOOLEAN NOT NULL DEFAULT FALSE
        )
    """)
    db.execute("""
        ALTER TABLE parent_branches
        ADD COLUMN IF NOT EXISTS issues TEXT[] NOT NULL DEFAULT '{}',
        ADD COLUMN IF NOT EXISTS loss_reason TEXT
    """)
    db.execute("""
        CREATE TABLE IF NOT EXISTS parent_choices (
            branch TEXT PRIMARY KEY REFERENCES parent_branches,
            version BIGINT NOT NULL, action TEXT NOT NULL, actor TEXT NOT NULL,
            task TEXT UNIQUE, parent_id TEXT REFERENCES parent_inputs, step INTEGER,
            budget NUMERIC CHECK (budget > 0),
            CHECK ((action='cancel' AND task IS NULL AND parent_id IS NULL AND step IS NULL
                    AND budget IS NULL)
                OR (action='replace' AND task IS NOT NULL AND parent_id IS NOT NULL
                    AND step IS NOT NULL AND budget IS NULL)
                OR (action='root' AND task IS NOT NULL AND parent_id IS NULL AND step IS NULL
                    AND budget IS NOT NULL))
        )
    """)


def ensure_policy(db: Connection) -> None:
    """Create policy load, call, and rescore tables plus sample_requests columns."""
    db.execute("""
        ALTER TABLE sample_requests ADD COLUMN IF NOT EXISTS policy JSONB,
            ADD COLUMN IF NOT EXISTS issue TEXT, ADD COLUMN IF NOT EXISTS decision JSONB,
            ADD COLUMN IF NOT EXISTS revisions TEXT[];
        CREATE TABLE IF NOT EXISTS policy_loads (
            experiment TEXT, version TEXT, model TEXT NOT NULL, digest TEXT NOT NULL,
            sequence TEXT NOT NULL, step BIGINT NOT NULL, conflicting BOOLEAN NOT NULL DEFAULT FALSE,
            PRIMARY KEY(experiment,version)
        );
        CREATE TABLE IF NOT EXISTS policy_calls (
            attempt TEXT, chat TEXT, body_hash TEXT NOT NULL, insertion TEXT, scoring TEXT,
            PRIMARY KEY(attempt,chat), UNIQUE(attempt,scoring),
            FOREIGN KEY(attempt,chat) REFERENCES ledger_calls,
            FOREIGN KEY(attempt,scoring) REFERENCES ledger_calls
        );
        CREATE TABLE IF NOT EXISTS policy_rescores (
            position BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            attempt TEXT, chat TEXT, scoring_attempt TEXT, revision TEXT UNIQUE,
            scorer JSONB NOT NULL, scores TEXT NOT NULL,
            FOREIGN KEY(attempt,chat) REFERENCES policy_calls,
            FOREIGN KEY(scoring_attempt,revision) REFERENCES ledger_calls
        )
    """)


def ensure_sampling(db: Connection) -> None:
    """Create sample_requests and sample_calls tables and policy extensions."""
    db.execute(f"SELECT pg_advisory_xact_lock({SCHEMA_LOCK})")
    db.execute("""
        CREATE TABLE IF NOT EXISTS sample_requests (
            experiment TEXT, search TEXT, consumer TEXT, request TEXT,
            task TEXT REFERENCES submitted_tasks, position BIGINT GENERATED ALWAYS AS IDENTITY UNIQUE,
            delivery TEXT UNIQUE, result TEXT REFERENCES task_leases(attempt), run TEXT,
            payload TEXT, digest TEXT, acknowledged BOOLEAN NOT NULL DEFAULT FALSE,
            PRIMARY KEY(experiment,search,consumer,request,task),
            UNIQUE(experiment,search,consumer,request,result)
        );
        CREATE TABLE IF NOT EXISTS sample_calls (
            attempt TEXT, run TEXT NOT NULL, seq BIGINT, call_id TEXT NOT NULL,
            PRIMARY KEY(attempt,seq), UNIQUE(attempt,call_id),
            FOREIGN KEY(attempt,run) REFERENCES history_streams(attempt,run),
            FOREIGN KEY(attempt,call_id) REFERENCES ledger_calls
        )
    """)
    ensure_policy(db)


def ensure_search(db: Connection) -> None:
    """Create search isolation tables and search_visible view."""
    db.execute(f"SELECT pg_advisory_xact_lock({SCHEMA_LOCK})")
    db.execute("""
        CREATE TABLE IF NOT EXISTS searches (
            id TEXT PRIMARY KEY REFERENCES ledger_accounts,
            inputs TEXT[] NOT NULL, model TEXT NOT NULL,
            revision TEXT, fork TEXT REFERENCES task_leases(attempt), step BIGINT
        );
        CREATE TABLE IF NOT EXISTS search_tasks (
            task_id TEXT PRIMARY KEY REFERENCES submitted_tasks,
            owner TEXT NOT NULL REFERENCES searches,
            parent TEXT REFERENCES task_leases(attempt), step BIGINT
        );
        CREATE TABLE IF NOT EXISTS search_prefix (
            revision TEXT, attempt TEXT REFERENCES task_leases(attempt),
            PRIMARY KEY (revision,attempt)
        );
        CREATE OR REPLACE VIEW search_visible AS
            SELECT t.owner AS search,l.attempt
            FROM search_tasks t JOIN task_leases l USING(task_id)
            JOIN submitted_tasks q USING(task_id) JOIN ledger_attempts a USING(attempt)
            WHERE a.account=t.owner AND q.state='finished' AND l.result_digest IS NOT NULL
            UNION ALL
            SELECT s.id,p.attempt FROM searches s JOIN search_prefix p USING(revision)
    """)


def ensure_trainer(db: Connection) -> None:
    """Create trainer_decisions and trainer_queue tables."""
    db.execute(f"SELECT pg_advisory_xact_lock({SCHEMA_LOCK})")
    db.execute("""
        CREATE TABLE IF NOT EXISTS trainer_decisions(
            delivery TEXT PRIMARY KEY, identity JSONB UNIQUE NOT NULL, envelope JSONB NOT NULL,
            reference JSONB NOT NULL, decision JSONB NOT NULL, pending BOOLEAN NOT NULL DEFAULT TRUE);
        CREATE TABLE IF NOT EXISTS trainer_queue(
            delivery TEXT PRIMARY KEY REFERENCES trainer_decisions)
    """)
