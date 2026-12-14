
CREATE TABLE IF NOT EXISTS users (
    id SERIAL PRIMARY KEY,
    full_name VARCHAR(255) NOT NULL,
    email VARCHAR(255) NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    role VARCHAR(20) NOT NULL
        CHECK (role IN ('candidate', 'employer')),
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS candidates (
    id SERIAL PRIMARY KEY,
    user_id INTEGER NOT NULL UNIQUE,
    education TEXT,
    skills TEXT,
    experience TEXT,
    bio TEXT,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,

    CONSTRAINT fk_candidate_user
        FOREIGN KEY (user_id)
        REFERENCES users(id)
        ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS assessments (
    id SERIAL PRIMARY KEY,
    title VARCHAR(255) NOT NULL,
    description TEXT,
    technical_role VARCHAR(50),
    difficulty VARCHAR(20) NOT NULL
        CHECK (difficulty IN ('easy', 'medium', 'hard')),
    duration INTEGER NOT NULL
        CHECK (duration > 0),
    created_by INTEGER NOT NULL,
    status VARCHAR(20) NOT NULL DEFAULT 'draft'
        CHECK (status IN ('draft', 'published', 'closed')),
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,

    CONSTRAINT fk_assessment_employer
        FOREIGN KEY (created_by)
        REFERENCES users(id)
        ON DELETE RESTRICT
);

ALTER TABLE assessments
    ADD COLUMN IF NOT EXISTS technical_role VARCHAR(50);

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1
        FROM pg_constraint
        WHERE conname = 'chk_assessment_technical_role'
          AND conrelid = 'assessments'::regclass
    ) THEN
        ALTER TABLE assessments
            ADD CONSTRAINT chk_assessment_technical_role
            CHECK (
                technical_role IS NULL
                OR technical_role IN (
                    'SE Intern',
                    'SE',
                    'SSE',
                    'AI Intern',
                    'AI Engineer',
                    'DevOps Intern',
                    'DevOps Engineer'
                )
            );
    END IF;
END;
$$;

CREATE TABLE IF NOT EXISTS assessment_tasks (
    id SERIAL PRIMARY KEY,
    assessment_id INTEGER NOT NULL,
    title VARCHAR(255) NOT NULL,
    description TEXT NOT NULL,
    task_type VARCHAR(20) NOT NULL
        CHECK (task_type IN ('coding', 'IQ')),
    difficulty VARCHAR(20) NOT NULL
        CHECK (difficulty IN ('easy', 'medium', 'hard')),
    instructions TEXT NOT NULL,
    maximum_score NUMERIC(7, 2) NOT NULL
        CHECK (maximum_score > 0),
    time_limit_seconds INTEGER
        CHECK (time_limit_seconds IS NULL OR time_limit_seconds > 0),
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,

    CONSTRAINT fk_task_assessment
        FOREIGN KEY (assessment_id)
        REFERENCES assessments(id)
        ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS submissions (
    id SERIAL PRIMARY KEY,
    candidate_id INTEGER NOT NULL,
    assessment_id INTEGER NOT NULL,
    answers JSONB DEFAULT '{}'::jsonb,
    score NUMERIC(5,2),
    status VARCHAR(20) NOT NULL DEFAULT 'in_progress'
        CHECK (status IN ('in_progress', 'submitted', 'evaluated')),
    started_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    submitted_at TIMESTAMP,

    CONSTRAINT fk_submission_candidate
        FOREIGN KEY (candidate_id)
        REFERENCES candidates(id)
        ON DELETE CASCADE,

    CONSTRAINT fk_submission_assessment
        FOREIGN KEY (assessment_id)
        REFERENCES assessments(id)
        ON DELETE RESTRICT,

    CONSTRAINT unique_candidate_assessment
        UNIQUE (candidate_id, assessment_id),

    CONSTRAINT chk_submission_score
        CHECK (score IS NULL OR (score >= 0 AND score <= 100))
);

CREATE TABLE IF NOT EXISTS assessment_invitations (
    id SERIAL PRIMARY KEY,
    assessment_id INTEGER NOT NULL,
    invited_by INTEGER NOT NULL,
    invited_email VARCHAR(254) NOT NULL,
    candidate_id INTEGER,
    token_hash CHAR(64) NOT NULL UNIQUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    expires_at TIMESTAMPTZ NOT NULL,
    accepted_at TIMESTAMPTZ,
    revoked_at TIMESTAMPTZ,

    CONSTRAINT fk_invitation_assessment
        FOREIGN KEY (assessment_id)
        REFERENCES assessments(id)
        ON DELETE CASCADE,

    CONSTRAINT fk_invitation_employer
        FOREIGN KEY (invited_by)
        REFERENCES users(id)
        ON DELETE RESTRICT,

    CONSTRAINT fk_invitation_candidate
        FOREIGN KEY (candidate_id)
        REFERENCES candidates(id)
        ON DELETE CASCADE,

    CONSTRAINT chk_invitation_expiry
        CHECK (expires_at > created_at),

    CONSTRAINT chk_invitation_claim_state
        CHECK ((candidate_id IS NULL) = (accepted_at IS NULL))
);

CREATE INDEX IF NOT EXISTS idx_assessments_created_by
    ON assessments(created_by);

CREATE INDEX IF NOT EXISTS idx_assessment_tasks_assessment
    ON assessment_tasks(assessment_id);

CREATE INDEX IF NOT EXISTS idx_submissions_candidate
    ON submissions(candidate_id);

CREATE INDEX IF NOT EXISTS idx_submissions_assessment
    ON submissions(assessment_id);

CREATE INDEX IF NOT EXISTS idx_invitations_assessment_email
    ON assessment_invitations(assessment_id, invited_email);

CREATE INDEX IF NOT EXISTS idx_invitations_candidate_assessment
    ON assessment_invitations(candidate_id, assessment_id);

CREATE TABLE IF NOT EXISTS workspace_sessions (
    id UUID PRIMARY KEY,
    candidate_id INTEGER NOT NULL REFERENCES candidates(id) ON DELETE RESTRICT,
    assessment_id INTEGER NOT NULL REFERENCES assessments(id) ON DELETE RESTRICT,
    task_id INTEGER NOT NULL REFERENCES assessment_tasks(id) ON DELETE RESTRICT,
    submission_id INTEGER NOT NULL REFERENCES submissions(id) ON DELETE RESTRICT,
    status VARCHAR(20) NOT NULL DEFAULT 'provisioning'
        CHECK (status IN ('provisioning', 'ready', 'failed', 'terminated', 'expired')),
    task_snapshot JSONB NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    expires_at TIMESTAMPTZ NOT NULL,
    last_seen_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CHECK (expires_at > created_at)
);

-- A task has one durable workspace identity per candidate. Retrying creation
-- resumes that identity; terminal sessions cannot silently reset an attempt.
CREATE UNIQUE INDEX IF NOT EXISTS idx_workspace_candidate_task
    ON workspace_sessions(candidate_id, task_id);

CREATE TABLE IF NOT EXISTS coding_task_evaluation_configs (
    task_id INTEGER PRIMARY KEY REFERENCES assessment_tasks(id) ON DELETE CASCADE,
    programming_language VARCHAR(50) NOT NULL,
    runtime VARCHAR(100) NOT NULL,
    entry_point VARCHAR(255) NOT NULL,
    time_limit_seconds INTEGER NOT NULL DEFAULT 30
        CHECK (time_limit_seconds > 0 AND time_limit_seconds <= 300),
    memory_limit_mb INTEGER NOT NULL DEFAULT 256
        CHECK (memory_limit_mb >= 16 AND memory_limit_mb <= 4096),
    maximum_score INTEGER NOT NULL DEFAULT 100
        CHECK (maximum_score > 0 AND maximum_score <= 100000),
    evaluation_mode VARCHAR(20) NOT NULL DEFAULT 'test_based'
        CHECK (evaluation_mode IN ('test_based', 'test_and_review')),
    rubric_version VARCHAR(100) NOT NULL DEFAULT 'deterministic-v1',
    updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS coding_task_starter_files (
    id SERIAL PRIMARY KEY,
    task_id INTEGER NOT NULL REFERENCES assessment_tasks(id) ON DELETE CASCADE,
    path VARCHAR(160) NOT NULL,
    content TEXT NOT NULL,
    sort_order INTEGER NOT NULL DEFAULT 0
        CHECK (sort_order >= 0 AND sort_order <= 10000),
    UNIQUE (task_id, path),
    CHECK (length(content) <= 100000)
);

CREATE TABLE IF NOT EXISTS coding_task_test_cases (
    id SERIAL PRIMARY KEY,
    task_id INTEGER NOT NULL REFERENCES assessment_tasks(id) ON DELETE CASCADE,
    name VARCHAR(255) NOT NULL,
    description TEXT,
    visibility VARCHAR(20) NOT NULL
        CHECK (visibility IN ('public', 'hidden')),
    input_json JSONB NOT NULL,
    expected_output_json JSONB NOT NULL,
    comparison_rule VARCHAR(30) NOT NULL DEFAULT 'exact'
        CHECK (comparison_rule IN ('exact', 'json_exact', 'whitespace_normalized')),
    weight INTEGER NOT NULL DEFAULT 1
        CHECK (weight > 0 AND weight <= 100000),
    timeout_seconds INTEGER NOT NULL DEFAULT 10
        CHECK (timeout_seconds > 0 AND timeout_seconds <= 300),
    sort_order INTEGER NOT NULL DEFAULT 0
        CHECK (sort_order >= 0 AND sort_order <= 10000),
    is_active BOOLEAN NOT NULL DEFAULT TRUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (task_id, name)
);

CREATE INDEX IF NOT EXISTS idx_coding_test_cases_task_visible
    ON coding_task_test_cases(task_id, visibility, is_active, sort_order);

CREATE TABLE IF NOT EXISTS coding_execution_runs (
    id UUID PRIMARY KEY,
    workspace_id UUID NOT NULL REFERENCES workspace_sessions(id) ON DELETE RESTRICT,
    submission_id INTEGER NOT NULL REFERENCES submissions(id) ON DELETE RESTRICT,
    task_id INTEGER NOT NULL REFERENCES assessment_tasks(id) ON DELETE RESTRICT,
    request_id UUID NOT NULL UNIQUE,
    programming_language VARCHAR(50) NOT NULL,
    status VARCHAR(30) NOT NULL
        CHECK (status IN (
            'completed', 'failed', 'timeout', 'compilation_error',
            'runtime_error', 'rejected', 'unavailable'
        )),
    stdout TEXT,
    stderr TEXT,
    exit_code INTEGER,
    duration_ms INTEGER CHECK (duration_ms IS NULL OR duration_ms >= 0),
    source_snapshot_hash CHAR(64) NOT NULL,
    source_snapshot JSONB NOT NULL,
    test_summary JSONB NOT NULL DEFAULT '{}'::jsonb,
    candidate_stdout TEXT NOT NULL DEFAULT '',
    candidate_stderr TEXT NOT NULL DEFAULT '',
    result_version VARCHAR(50) NOT NULL DEFAULT 'evaluation-result-v1',
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CHECK (length(stdout) <= 100000),
    CHECK (length(stderr) <= 100000),
    CHECK (length(candidate_stdout) <= 100000),
    CHECK (length(candidate_stderr) <= 100000)
);

CREATE INDEX IF NOT EXISTS idx_coding_runs_submission_task
    ON coding_execution_runs(submission_id, task_id, created_at DESC);

CREATE TABLE IF NOT EXISTS coding_execution_receipts (
    request_id UUID PRIMARY KEY,
    workspace_id UUID NOT NULL REFERENCES workspace_sessions(id) ON DELETE RESTRICT,
    submission_id INTEGER NOT NULL REFERENCES submissions(id) ON DELETE RESTRICT,
    task_id INTEGER NOT NULL REFERENCES assessment_tasks(id) ON DELETE RESTRICT,
    purpose VARCHAR(30) NOT NULL
        CHECK (purpose IN ('preview', 'task_submission')),
    source_snapshot_hash CHAR(64) NOT NULL,
    request_fingerprint CHAR(64) NOT NULL,
    manifest_fingerprint CHAR(64) NOT NULL,
    test_manifest_version UUID NOT NULL,
    accepted_at TIMESTAMPTZ NOT NULL,
    deadline_at TIMESTAMPTZ NOT NULL,
    request_payload JSONB NOT NULL,
    grading_snapshot JSONB NOT NULL,
    state VARCHAR(20) NOT NULL DEFAULT 'pending'
        CHECK (state IN ('pending', 'cancelling', 'completed', 'cancelled', 'failed')),
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CHECK (deadline_at > accepted_at)
);

CREATE INDEX IF NOT EXISTS idx_coding_execution_receipts_workspace
    ON coding_execution_receipts(workspace_id, created_at DESC);

-- Existing receipts cannot be reconstructed from current employer settings.
-- Keep legacy rows nullable; replay rejects them explicitly instead of guessing.
ALTER TABLE coding_execution_receipts
    ADD COLUMN IF NOT EXISTS request_payload JSONB,
    ADD COLUMN IF NOT EXISTS grading_snapshot JSONB;

ALTER TABLE coding_execution_runs
    DROP CONSTRAINT IF EXISTS coding_execution_runs_status_check;

ALTER TABLE coding_execution_runs
    ADD CONSTRAINT coding_execution_runs_status_check CHECK (status IN (
        'completed', 'failed', 'timeout', 'cancelled', 'compilation_error',
        'runtime_error', 'rejected', 'unavailable'
    ));

ALTER TABLE coding_execution_runs
    ADD COLUMN IF NOT EXISTS candidate_test_summary JSONB NOT NULL DEFAULT '{}'::jsonb;

ALTER TABLE coding_execution_runs
    ADD COLUMN IF NOT EXISTS candidate_stdout TEXT NOT NULL DEFAULT '',
    ADD COLUMN IF NOT EXISTS candidate_stderr TEXT NOT NULL DEFAULT '';

CREATE TABLE IF NOT EXISTS coding_test_results (
    id BIGSERIAL PRIMARY KEY,
    run_id UUID NOT NULL REFERENCES coding_execution_runs(id) ON DELETE CASCADE,
    test_case_id INTEGER REFERENCES coding_task_test_cases(id) ON DELETE SET NULL,
    test_name VARCHAR(255),
    visibility VARCHAR(20) NOT NULL
        CHECK (visibility IN ('public', 'hidden')),
    status VARCHAR(20) NOT NULL
        CHECK (status IN ('passed', 'failed', 'skipped', 'timeout', 'error')),
    actual_output TEXT,
    expected_output TEXT,
    execution_time_ms INTEGER NOT NULL DEFAULT 0
        CHECK (execution_time_ms >= 0),
    earned_points INTEGER NOT NULL DEFAULT 0
        CHECK (earned_points >= 0),
    maximum_points INTEGER NOT NULL DEFAULT 0
        CHECK (maximum_points >= 0),
    error_message TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (run_id, test_case_id),
    CHECK (length(actual_output) <= 100000),
    CHECK (length(expected_output) <= 100000),
    CHECK (length(error_message) <= 2000)
);

CREATE TABLE IF NOT EXISTS coding_evaluation_evidence (
    submission_id INTEGER NOT NULL REFERENCES submissions(id) ON DELETE RESTRICT,
    task_id INTEGER NOT NULL REFERENCES assessment_tasks(id) ON DELETE RESTRICT,
    execution_run_id UUID NOT NULL REFERENCES coding_execution_runs(id) ON DELETE RESTRICT,
    source_snapshot_hash CHAR(64) NOT NULL,
    test_summary JSONB NOT NULL,
    execution_metadata JSONB NOT NULL,
    rubric_version VARCHAR(100) NOT NULL,
    evidence_version VARCHAR(50) NOT NULL DEFAULT 'evaluation-evidence-v1',
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (submission_id, task_id, execution_run_id)
);

CREATE TABLE IF NOT EXISTS coding_evaluations (
    submission_id INTEGER NOT NULL REFERENCES submissions(id) ON DELETE RESTRICT,
    task_id INTEGER NOT NULL REFERENCES assessment_tasks(id) ON DELETE RESTRICT,
    deterministic_score INTEGER NOT NULL DEFAULT 0
        CHECK (deterministic_score >= 0),
    ai_score INTEGER,
    final_score INTEGER NOT NULL DEFAULT 0
        CHECK (final_score >= 0),
    evaluation_status VARCHAR(20) NOT NULL DEFAULT 'pending'
        CHECK (evaluation_status IN ('pending', 'evaluated', 'rejected', 'ai_pending')),
    rubric_version VARCHAR(100) NOT NULL,
    evaluated_at TIMESTAMPTZ,
    PRIMARY KEY (submission_id, task_id),
    CHECK (ai_score IS NULL OR ai_score >= 0)
);
