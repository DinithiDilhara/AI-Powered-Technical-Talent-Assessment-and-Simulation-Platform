"""Exercise additive workspace upgrades against populated, test-owned tables."""

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

from psycopg import sql
from psycopg.rows import dict_row

import test_postgres_integration as postgres_tests
from app.routers.workspaces import _public_run_result


class WorkspaceSchemaUpgradeTests(postgres_tests.PostgresIntegrationTests):
    # The inherited API workflows have their own tests; reuse only their isolated
    # PostgreSQL schema and authenticated assessment/candidate fixture here.
    test_full_workflow_and_concurrent_idempotent_claim = None
    test_submission_failure_rolls_back_invitation_claim = None
    test_invalid_expired_revoked_and_mismatched_tokens_rejected = None

    def test_populated_legacy_schema_upgrades_twice_without_leaking_private_results(self):
        claim = self.call("POST", "/invitations/claim", self.payload, self.candidate)
        submission_id = claim["submission"]["id"]
        workspace_id, run_id = uuid4(), uuid4()
        private_marker = "legacy-hidden-result-must-stay-private"
        public_output = "visible-case-output"
        source = [{"path": "main.py", "content": "# Historical source snapshot only\n"}]
        schema_sql = (Path(__file__).parents[1] / "database" / "schema.sql").read_text()

        with self.connect() as connection:
            # setUp created this randomly named schema. No application/public
            # schema or pre-existing receipt is touched by this fixture.
            self.assertTrue(self.schema.startswith("tf_test_"))
            self.assertEqual(connection.execute(
                "SELECT count(*) FROM coding_execution_receipts"
            ).fetchone()[0], 0)
            connection.execute("DROP TABLE coding_execution_receipts")
            connection.execute("""ALTER TABLE coding_execution_runs
                DROP COLUMN candidate_test_summary,
                DROP COLUMN candidate_stdout,
                DROP COLUMN candidate_stderr""")
            connection.execute("""ALTER TABLE coding_execution_runs
                DROP CONSTRAINT coding_execution_runs_status_check""")
            connection.execute("""ALTER TABLE coding_execution_runs
                ADD CONSTRAINT coding_execution_runs_status_check CHECK (status IN (
                    'completed', 'failed', 'timeout', 'compilation_error',
                    'runtime_error', 'rejected', 'unavailable'
                ))""")

            task_id = connection.execute("""INSERT INTO assessment_tasks
                (assessment_id, title, description, task_type, difficulty,
                 instructions, maximum_score)
                VALUES (%s, 'Legacy coding task', 'Retain existing results',
                        'coding', 'easy', 'Read input and print output', 10)
                RETURNING id""", (self.assessment_id,)).fetchone()[0]
            candidate_id = connection.execute(
                "SELECT candidate_id FROM submissions WHERE id = %s", (submission_id,)
            ).fetchone()[0]
            now = datetime.now(timezone.utc)
            connection.execute("""INSERT INTO workspace_sessions
                (id, candidate_id, assessment_id, task_id, submission_id,
                 status, task_snapshot, created_at, expires_at)
                VALUES (%s, %s, %s, %s, %s, 'ready', %s::jsonb, %s, %s)""",
                (workspace_id, candidate_id, self.assessment_id, task_id,
                 submission_id, json.dumps({"title": "Legacy task snapshot"}),
                 now, now + timedelta(minutes=30)))
            connection.execute("""INSERT INTO coding_execution_runs
                (id, workspace_id, submission_id, task_id, request_id,
                 programming_language, status, stdout, stderr, exit_code,
                 duration_ms, source_snapshot_hash, source_snapshot, test_summary)
                VALUES (%s, %s, %s, %s, %s, 'python', 'completed', %s, %s,
                        0, 73, %s, %s::jsonb, %s::jsonb)""",
                (run_id, workspace_id, submission_id, task_id, run_id,
                 private_marker, "private-diagnostic-" + private_marker,
                 "a" * 64, json.dumps(source),
                 json.dumps({"total": 2, "passed": 1, "private": private_marker})))
            test_ids = []
            for visibility, name, output in (
                ("public", "Visible legacy case", public_output),
                ("hidden", private_marker, private_marker),
            ):
                test_id = connection.execute("""INSERT INTO coding_task_test_cases
                    (task_id, name, visibility, input_json, expected_output_json)
                    VALUES (%s, %s, %s, '{}'::jsonb, %s::jsonb) RETURNING id""",
                    (task_id, name, visibility, json.dumps(output))).fetchone()[0]
                test_ids.append(test_id)
                connection.execute("""INSERT INTO coding_test_results
                    (run_id, test_case_id, test_name, visibility, status,
                     actual_output, expected_output, execution_time_ms,
                     earned_points, maximum_points)
                    VALUES (%s, %s, %s, %s, 'passed', %s, %s, 5, 1, 1)""",
                    (run_id, test_id, name, visibility,
                     json.dumps(output), json.dumps(output)))

            legacy_run = connection.execute(
                "SELECT to_jsonb(r) FROM coding_execution_runs r WHERE id = %s", (run_id,)
            ).fetchone()[0]
            preserved_tables = (
                "users", "candidates", "assessments", "assessment_tasks",
                "submissions", "assessment_invitations", "workspace_sessions",
                "coding_task_test_cases", "coding_test_results",
            )
            # Table names are fixed test constants, never request input.
            before = {
                table: connection.execute(sql.SQL(
                    "SELECT jsonb_agg(to_jsonb(t) ORDER BY t.id) FROM {} t"
                ).format(sql.Identifier(table))).fetchone()[0]
                for table in preserved_tables
            }

        for application in (1, 2):
            with self.subTest(schema_application=application), self.connect() as connection:
                connection.execute(schema_sql)
                upgraded = connection.execute(
                    "SELECT to_jsonb(r) FROM coding_execution_runs r WHERE id = %s", (run_id,)
                ).fetchone()[0]
                self.assertEqual(
                    {key: upgraded[key] for key in legacy_run}, legacy_run,
                    "Upgrade changed an existing execution result",
                )
                self.assertEqual(upgraded["candidate_test_summary"], {})
                self.assertEqual(upgraded["candidate_stdout"], "")
                self.assertEqual(upgraded["candidate_stderr"], "")
                for table, rows in before.items():
                    self.assertEqual(connection.execute(sql.SQL(
                        "SELECT jsonb_agg(to_jsonb(t) ORDER BY t.id) FROM {} t"
                    ).format(sql.Identifier(table))).fetchone()[0], rows)
                receipt_columns = {
                    row[0] for row in connection.execute("""SELECT column_name
                        FROM information_schema.columns
                        WHERE table_schema = %s AND table_name = 'coding_execution_receipts'""",
                        (self.schema,))
                }
                self.assertTrue({
                    "request_id", "workspace_id", "purpose", "request_payload",
                    "grading_snapshot", "deadline_at", "state",
                }.issubset(receipt_columns))
                self.assertEqual(connection.execute(
                    "SELECT count(*) FROM coding_execution_receipts"
                ).fetchone()[0], 0)
                with connection.cursor(row_factory=dict_row) as cursor:
                    cursor.execute("SELECT * FROM coding_execution_runs WHERE id = %s", (run_id,))
                    projected = _public_run_result(cursor, cursor.fetchone())
                self.assertNotIn(private_marker, json.dumps(projected, default=str))
                self.assertEqual(len(projected["test_results"]), 1)
                self.assertEqual(projected["test_results"][0]["test_case_id"], test_ids[0])
                self.assertEqual(projected["test_results"][0]["actual_output"], public_output)

        # A real write proves the widened constraint accepts cancellation while
        # the original completed result remains preserved.
        cancelled_id = uuid4()
        with self.connect() as connection:
            connection.execute("""INSERT INTO coding_execution_runs
                (id, workspace_id, submission_id, task_id, request_id,
                 programming_language, status, source_snapshot_hash, source_snapshot)
                VALUES (%s, %s, %s, %s, %s, 'python', 'cancelled', %s, %s::jsonb)""",
                (cancelled_id, workspace_id, submission_id, task_id,
                 cancelled_id, "b" * 64, json.dumps(source)))
            self.assertEqual(connection.execute(
                "SELECT status FROM coding_execution_runs WHERE id = %s", (run_id,)
            ).fetchone()[0], "completed")
            self.assertEqual(connection.execute(
                "SELECT status FROM coding_execution_runs WHERE id = %s", (cancelled_id,)
            ).fetchone()[0], "cancelled")
