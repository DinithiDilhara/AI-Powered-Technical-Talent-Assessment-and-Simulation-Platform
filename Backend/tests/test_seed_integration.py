"""Run sample seed blocks twice in an isolated real PostgreSQL schema."""

from pathlib import Path

from psycopg import sql

import test_postgres_integration as postgres_tests


class SeedIntegrationTests(postgres_tests.PostgresIntegrationTests):
    test_full_workflow_and_concurrent_idempotent_claim = None
    test_submission_failure_rolls_back_invitation_claim = None
    test_invalid_expired_revoked_and_mismatched_tokens_rejected = None

    @staticmethod
    def snapshot(connection):
        tables = (
            ("assessments", "id"), ("assessment_tasks", "id"),
            ("coding_task_evaluation_configs", "task_id"),
            ("coding_task_starter_files", "id"), ("coding_task_test_cases", "id"),
        )
        return {
            table: connection.execute(
                sql.SQL("SELECT * FROM {} ORDER BY {}").format(
                    sql.Identifier(table), sql.Identifier(order),
                )
            ).fetchall()
            for table, order in tables
        }

    def test_seed_uses_scoped_task_ids_and_is_idempotent(self):
        seed = (Path(__file__).parents[1] / "database" / "seed.sql").read_text(encoding="utf-8")
        with self.connect() as connection:
            employer_id = connection.execute("SELECT id FROM users WHERE role = 'employer'").fetchone()[0]
            sample_id = connection.execute(
                """INSERT INTO assessments
                   (title, description, technical_role, difficulty, duration, created_by, status)
                   VALUES (%s, 'Existing sample', 'SE Intern', 'easy', 30, %s, 'published')
                   RETURNING id""",
                ("Software Engineering Intern \u2014 Basic Coding Assessment", employer_id),
            ).fetchone()[0]
            # Older same-title tasks in another assessment must neither suppress
            # sample inserts nor receive sample files/configuration/test cases.
            unrelated_ids = []
            for title, name in (
                ("Two Sum", "basic two sum"),
                ("Balanced Parentheses", "simple balanced"),
                ("Find Duplicate Numbers", "basic duplicates"),
            ):
                unrelated_id = connection.execute(
                    """INSERT INTO assessment_tasks
                       (assessment_id, title, description, task_type, difficulty, instructions, maximum_score)
                       VALUES (%s, %s, 'Owner description', 'coding', 'easy', 'Owner instructions', 25)
                       RETURNING id""",
                    (self.assessment_id, title),
                ).fetchone()[0]
                unrelated_ids.append(unrelated_id)
                connection.execute(
                    """INSERT INTO coding_task_evaluation_configs
                       (task_id, programming_language, runtime, entry_point, maximum_score, rubric_version)
                       VALUES (%s, 'python', 'python-3.12', 'owner.py', 25, 'owner-rubric')""",
                    (unrelated_id,),
                )
                connection.execute(
                    "INSERT INTO coding_task_starter_files (task_id, path, content) VALUES (%s, 'owner.py', 'owner source')",
                    (unrelated_id,),
                )
                connection.execute(
                    """INSERT INTO coding_task_test_cases
                       (task_id, name, visibility, input_json, expected_output_json, weight)
                       VALUES (%s, %s, 'public', '1'::jsonb, '2'::jsonb, 25)""",
                    (unrelated_id, name),
                )
            before = self.snapshot(connection)
            connection.execute(seed)
            first = self.snapshot(connection)
            tasks = connection.execute(
                "SELECT title FROM assessment_tasks WHERE assessment_id = %s ORDER BY title", (sample_id,),
            ).fetchall()
            self.assertEqual(tasks, [("Balanced Parentheses",), ("Find Duplicate Numbers",), ("Two Sum",)])
            sample_counts = connection.execute(
                """SELECT
                   (SELECT count(*) FROM coding_task_evaluation_configs c JOIN assessment_tasks t ON t.id = c.task_id WHERE t.assessment_id = %s),
                   (SELECT count(*) FROM coding_task_starter_files s JOIN assessment_tasks t ON t.id = s.task_id WHERE t.assessment_id = %s),
                   (SELECT count(*) FROM coding_task_test_cases c JOIN assessment_tasks t ON t.id = c.task_id WHERE t.assessment_id = %s)""",
                (sample_id, sample_id, sample_id),
            ).fetchone()
            self.assertEqual(sample_counts, (3, 3, 10))
            self.assertEqual(first["assessments"], before["assessments"])
            for table, scope_column, order in (
                ("assessment_tasks", "id", "id"),
                ("coding_task_evaluation_configs", "task_id", "task_id"),
                ("coding_task_starter_files", "task_id", "id"),
                ("coding_task_test_cases", "task_id", "id"),
            ):
                owner_rows = connection.execute(
                    sql.SQL("SELECT * FROM {} WHERE {} = ANY(%s) ORDER BY {}").format(
                        sql.Identifier(table), sql.Identifier(scope_column), sql.Identifier(order),
                    ),
                    (unrelated_ids,),
                ).fetchall()
                # No owner row was changed, removed, or supplemented.
                self.assertEqual(owner_rows, before[table], table)
            connection.execute(seed)
            self.assertEqual(self.snapshot(connection), first)
