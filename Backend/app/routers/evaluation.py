from datetime import datetime, timezone
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException
from psycopg.rows import dict_row

from app.database import get_connection
from app.dependencies import require_role
from app.evaluation_schemas import (
    CodingTaskEvaluationConfigCreate,
    StarterFileCreate,
    TestCaseCreate,
    TestCaseUpdate,
)
from app.schemas import AssessmentTaskCreate
from app.execution_service import get_execution_service
from app.evaluation_service import score_test_results


router = APIRouter(tags=["Evaluation"])
employer_user = require_role("employer")
candidate_user = require_role("candidate")


def employer_task(cursor, assessment_id: int, task_id: int, employer_id: int):
    cursor.execute(
        """SELECT t.* FROM assessment_tasks t
           JOIN assessments a ON a.id = t.assessment_id
           WHERE t.id = %s AND t.assessment_id = %s AND a.created_by = %s""",
        (task_id, assessment_id, employer_id),
    )
    task = cursor.fetchone()
    if task is None:
        raise HTTPException(404, "Assessment task not found")
    if task["task_type"] != "coding":
        raise HTTPException(422, "Evaluation features require a coding task")
    return task


@router.post("/assessments/{assessment_id}/tasks")
def create_coding_task(
    assessment_id: int,
    data: AssessmentTaskCreate,
    user=Depends(employer_user),
):
    if data.assessment_id != assessment_id:
        raise HTTPException(422, "Task assessment ID must match the route")
    if data.task_type.value != "coding":
        raise HTTPException(422, "This Member 3 endpoint creates coding tasks")
    connection = get_connection()
    try:
        with connection.cursor(row_factory=dict_row) as cursor:
            cursor.execute(
                """SELECT id FROM assessments
                   WHERE id = %s AND created_by = %s""",
                (assessment_id, user["id"]),
            )
            if cursor.fetchone() is None:
                raise HTTPException(404, "Assessment not found")
            cursor.execute(
                """INSERT INTO assessment_tasks
                   (assessment_id, title, description, task_type, difficulty,
                    instructions, maximum_score, time_limit_seconds)
                   VALUES (%s, %s, %s, 'coding', %s, %s, %s, %s)
                   RETURNING *""",
                (
                    assessment_id, data.title, data.description, data.difficulty.value,
                    data.instructions, data.maximum_score, data.time_limit_seconds,
                ),
            )
            row = cursor.fetchone()
        connection.commit()
        return row
    except HTTPException:
        connection.rollback()
        raise
    except Exception:
        connection.rollback()
        raise HTTPException(500, "Could not create coding task")
    finally:
        connection.close()


@router.get("/assessments/{assessment_id}/tasks")
def list_assessment_tasks(
    assessment_id: int,
    user=Depends(employer_user),
):
    connection = get_connection()
    try:
        with connection.cursor(row_factory=dict_row) as cursor:
            cursor.execute(
                """SELECT t.* FROM assessment_tasks t
                   JOIN assessments a ON a.id = t.assessment_id
                   WHERE t.assessment_id = %s AND a.created_by = %s
                   ORDER BY t.id""",
                (assessment_id, user["id"]),
            )
            return cursor.fetchall()
    except Exception:
        raise HTTPException(500, "Could not retrieve coding tasks")
    finally:
        connection.close()


@router.post("/assessments/{assessment_id}/tasks/{task_id}/test-cases")
def create_test_case(
    assessment_id: int,
    task_id: int,
    data: TestCaseCreate,
    user=Depends(employer_user),
):
    connection = get_connection()
    try:
        with connection.cursor(row_factory=dict_row) as cursor:
            employer_task(cursor, assessment_id, task_id, user["id"])
            cursor.execute(
                """INSERT INTO coding_task_test_cases
                   (task_id, name, description, visibility, input_json, expected_output_json,
                    comparison_rule, weight, timeout_seconds, sort_order, is_active)
                   VALUES (%s, %s, %s, %s, %s::jsonb, %s::jsonb, %s, %s, %s, %s, %s)
                   RETURNING *""",
                (
                    task_id, data.name, data.description, data.visibility.value,
                    data.input.model_dump_json() if hasattr(data.input, "model_dump_json") else __import__("json").dumps(data.input),
                    data.expected_output.model_dump_json() if hasattr(data.expected_output, "model_dump_json") else __import__("json").dumps(data.expected_output),
                    data.comparison_rule.value, data.weight, data.timeout_seconds,
                    data.order, data.is_active,
                ),
            )
            row = cursor.fetchone()
        connection.commit()
        return row
    except HTTPException:
        connection.rollback()
        raise
    except Exception:
        connection.rollback()
        raise HTTPException(500, "Could not create test case")
    finally:
        connection.close()


@router.get("/assessments/{assessment_id}/tasks/{task_id}/test-cases")
def list_test_cases(
    assessment_id: int,
    task_id: int,
    user=Depends(employer_user),
):
    connection = get_connection()
    try:
        with connection.cursor(row_factory=dict_row) as cursor:
            employer_task(cursor, assessment_id, task_id, user["id"])
            cursor.execute(
                """SELECT * FROM coding_task_test_cases
                   WHERE task_id = %s ORDER BY sort_order, id""",
                (task_id,),
            )
            rows = cursor.fetchall()
        return rows
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(500, "Could not retrieve test cases")
    finally:
        connection.close()


@router.put("/assessments/{assessment_id}/tasks/{task_id}/test-cases/{test_case_id}")
def update_test_case(
    assessment_id: int,
    task_id: int,
    test_case_id: int,
    data: TestCaseUpdate,
    user=Depends(employer_user),
):
    values = data.model_dump(exclude_unset=True)
    if not values:
        raise HTTPException(422, "At least one test-case field must be provided")
    allowed = {
        "name": "name", "description": "description", "visibility": "visibility",
        "comparison_rule": "comparison_rule", "weight": "weight",
        "timeout_seconds": "timeout_seconds", "order": "sort_order",
        "is_active": "is_active",
    }
    if "visibility" in values:
        values["visibility"] = values["visibility"].value
    if "comparison_rule" in values:
        values["comparison_rule"] = values["comparison_rule"].value
    for key in ("input", "expected_output"):
        if key in values:
            import json
            values[key] = json.dumps(values[key])

    assignments = []
    params = []
    for key, value in values.items():
        if key not in allowed and key not in {"input", "expected_output"}:
            continue
        if key == "input":
            assignments.append("input_json = %s::jsonb")
        elif key == "expected_output":
            assignments.append("expected_output_json = %s::jsonb")
        else:
            assignments.append(f"{allowed[key]} = %s")
        params.append(value)

    connection = get_connection()
    try:
        with connection.cursor(row_factory=dict_row) as cursor:
            employer_task(cursor, assessment_id, task_id, user["id"])
            params.extend((test_case_id, task_id))
            cursor.execute(
                f"""UPDATE coding_task_test_cases
                    SET {', '.join(assignments)}, updated_at = CURRENT_TIMESTAMP
                    WHERE id = %s AND task_id = %s
                    RETURNING *""",
                tuple(params),
            )
            row = cursor.fetchone()
            if row is None:
                raise HTTPException(404, "Test case not found")
        connection.commit()
        return row
    except HTTPException:
        connection.rollback()
        raise
    except Exception:
        connection.rollback()
        raise HTTPException(500, "Could not update test case")
    finally:
        connection.close()


@router.delete("/assessments/{assessment_id}/tasks/{task_id}/test-cases/{test_case_id}")
def deactivate_test_case(
    assessment_id: int,
    task_id: int,
    test_case_id: int,
    user=Depends(employer_user),
):
    connection = get_connection()
    try:
        with connection.cursor(row_factory=dict_row) as cursor:
            employer_task(cursor, assessment_id, task_id, user["id"])
            cursor.execute(
                """UPDATE coding_task_test_cases SET is_active = FALSE, updated_at = CURRENT_TIMESTAMP
                   WHERE id = %s AND task_id = %s
                   RETURNING id""",
                (test_case_id, task_id),
            )
            row = cursor.fetchone()
            if row is None:
                raise HTTPException(404, "Test case not found")
        connection.commit()
        return {"id": test_case_id, "is_active": False}
    except HTTPException:
        connection.rollback()
        raise
    except Exception:
        connection.rollback()
        raise HTTPException(500, "Could not deactivate test case")
    finally:
        connection.close()


@router.put("/assessments/{assessment_id}/tasks/{task_id}/starter-files")
def set_starter_files(
    assessment_id: int,
    task_id: int,
    files: list[StarterFileCreate],
    user=Depends(employer_user),
):
    if len(files) > 100:
        raise HTTPException(422, "A coding task supports at most 100 starter files")
    connection = get_connection()
    try:
        with connection.cursor(row_factory=dict_row) as cursor:
            employer_task(cursor, assessment_id, task_id, user["id"])
            cursor.execute("DELETE FROM coding_task_starter_files WHERE task_id = %s", (task_id,))
            for file in files:
                cursor.execute(
                    """INSERT INTO coding_task_starter_files
                       (task_id, path, content, sort_order)
                       VALUES (%s, %s, %s, %s)
                       ON CONFLICT (task_id, path) DO UPDATE SET
                        content = EXCLUDED.content,
                        sort_order = EXCLUDED.sort_order""",
                    (task_id, file.path, file.content, file.order),
                )
        connection.commit()
        return {"task_id": task_id, "files": [file.model_dump() for file in files]}
    except HTTPException:
        connection.rollback()
        raise
    except Exception:
        connection.rollback()
        raise HTTPException(500, "Could not update starter files")
    finally:
        connection.close()


@router.put("/assessments/{assessment_id}/tasks/{task_id}/evaluation-config")
def set_evaluation_config(
    assessment_id: int,
    task_id: int,
    data: CodingTaskEvaluationConfigCreate,
    user=Depends(employer_user),
):
    connection = get_connection()
    try:
        with connection.cursor(row_factory=dict_row) as cursor:
            employer_task(cursor, assessment_id, task_id, user["id"])
            cursor.execute(
                """INSERT INTO coding_task_evaluation_configs
                   (task_id, programming_language, runtime, entry_point, time_limit_seconds,
                    memory_limit_mb, maximum_score, evaluation_mode, rubric_version)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                   ON CONFLICT (task_id) DO UPDATE SET
                    programming_language = EXCLUDED.programming_language,
                    runtime = EXCLUDED.runtime,
                    entry_point = EXCLUDED.entry_point,
                    time_limit_seconds = EXCLUDED.time_limit_seconds,
                    memory_limit_mb = EXCLUDED.memory_limit_mb,
                    maximum_score = EXCLUDED.maximum_score,
                    evaluation_mode = EXCLUDED.evaluation_mode,
                    rubric_version = EXCLUDED.rubric_version,
                    updated_at = CURRENT_TIMESTAMP
                   RETURNING *""",
                (
                    task_id, data.programming_language, data.runtime, data.entry_point,
                    data.time_limit_seconds, data.memory_limit_mb, data.maximum_score,
                    data.evaluation_mode.value, data.rubric_version,
                ),
            )
            row = cursor.fetchone()
        connection.commit()
        return row
    except HTTPException:
        connection.rollback()
        raise
    except Exception:
        connection.rollback()
        raise HTTPException(500, "Could not configure coding evaluation")
    finally:
        connection.close()


@router.get("/candidate/tasks/{task_id}")
def get_candidate_coding_task(task_id: int, user=Depends(candidate_user)):
    connection = get_connection()
    try:
        with connection.cursor(row_factory=dict_row) as cursor:
            cursor.execute(
                """SELECT t.*, c.programming_language, c.runtime, c.entry_point,
                          c.time_limit_seconds AS execution_time_limit_seconds,
                          c.memory_limit_mb, c.maximum_score AS evaluation_maximum_score,
                          c.rubric_version
                   FROM assessment_tasks t
                   JOIN assessments a ON a.id = t.assessment_id
                   LEFT JOIN coding_task_evaluation_configs c ON c.task_id = t.id
                   WHERE t.id = %s AND t.task_type = 'coding' AND a.status = 'published'
                     AND EXISTS (
                       SELECT 1 FROM assessment_invitations i
                       JOIN candidates candidate ON candidate.id = i.candidate_id
                       WHERE i.assessment_id = t.assessment_id AND candidate.user_id = %s
                         AND i.accepted_at IS NOT NULL AND i.revoked_at IS NULL
                         AND i.expires_at > CURRENT_TIMESTAMP
                     )""",
                (task_id, user["id"]),
            )
            task = cursor.fetchone()
            if task is None:
                raise HTTPException(404, "Coding task not found")
            cursor.execute(
                """SELECT id, task_id, name, description, 'public' AS visibility,
                          input_json AS input, expected_output_json AS expected_output,
                          comparison_rule, weight, timeout_seconds, sort_order AS "order",
                          is_active
                   FROM coding_task_test_cases
                   WHERE task_id = %s AND visibility = 'public' AND is_active = TRUE
                   ORDER BY sort_order, id""",
                (task_id,),
            )
            public_tests = cursor.fetchall()
            cursor.execute(
                """SELECT path, content, sort_order AS "order"
                   FROM coding_task_starter_files
                   WHERE task_id = %s ORDER BY sort_order, id""",
                (task_id,),
            )
            starter_files = cursor.fetchall()
        return {
            "id": task["id"],
            "title": task["title"],
            "description": task["description"],
            "difficulty": task["difficulty"],
            "instructions": task["instructions"],
            "maximum_score": task["maximum_score"],
            "time_limit_seconds": task["time_limit_seconds"],
            "evaluation": {
                "programming_language": task["programming_language"],
                "runtime": task["runtime"],
                "entry_point": task["entry_point"],
                "time_limit_seconds": task["execution_time_limit_seconds"],
                "memory_limit_mb": task["memory_limit_mb"],
                "maximum_score": task["evaluation_maximum_score"],
                "rubric_version": task["rubric_version"],
            },
            "public_test_cases": public_tests,
            "starter_files": starter_files,
        }
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(500, "Could not retrieve coding task")
    finally:
        connection.close()


@router.get("/candidate/submissions/{submission_id}/evaluations")
def get_candidate_evaluation_summary(
    submission_id: int,
    user=Depends(candidate_user),
):
    connection = get_connection()
    try:
        with connection.cursor(row_factory=dict_row) as cursor:
            cursor.execute(
                """SELECT e.task_id, e.evaluation_status, e.rubric_version,
                          e.evaluated_at, latest_run.candidate_test_summary,
                          tr.test_case_id, tr.status, tr.earned_points, tr.maximum_points
                   FROM coding_evaluations e
                   JOIN submissions s ON s.id = e.submission_id
                   JOIN candidates c ON c.id = s.candidate_id
                   LEFT JOIN LATERAL (
                       SELECT run.id, run.candidate_test_summary
                       FROM coding_evaluation_evidence evidence
                       JOIN coding_execution_runs run ON run.id = evidence.execution_run_id
                       WHERE evidence.submission_id = e.submission_id
                         AND evidence.task_id = e.task_id
                       ORDER BY evidence.created_at DESC, evidence.execution_run_id DESC
                       LIMIT 1
                   ) latest_run ON TRUE
                   LEFT JOIN coding_test_results tr
                     ON tr.run_id = latest_run.id AND tr.visibility = 'public'
                   WHERE e.submission_id = %s AND c.user_id = %s
                   ORDER BY e.task_id, tr.test_case_id""",
                (submission_id, user["id"]),
            )
            rows = cursor.fetchall()
        grouped = {}
        for row in rows:
            evaluation = grouped.setdefault(row["task_id"], {
                "task_id": row["task_id"],
                "evaluation_status": row["evaluation_status"],
                "rubric_version": row["rubric_version"],
                "evaluated_at": row["evaluated_at"],
                "candidate_test_summary": row["candidate_test_summary"] or {},
                "public_test_results": [],
            })
            if row["test_case_id"] is not None:
                evaluation["public_test_results"].append({
                    "test_case_id": row["test_case_id"],
                    "status": row["status"],
                    "earned_points": row["earned_points"],
                    "maximum_points": row["maximum_points"],
                })
        evaluations = []
        for evaluation in grouped.values():
            public_summary = score_test_results(evaluation.pop("public_test_results"))
            # The accepted run froze the scoring scale. Current employer edits
            # must not regrade it, and legacy empty projections must never fall
            # back to the private deterministic/final score.
            public_score = evaluation.pop("candidate_test_summary").get("deterministic_score", 0)
            evaluations.append({
                **evaluation,
                "public_test_summary": public_summary,
                "public_deterministic_score": public_score,
            })
        return {
            "submission_id": submission_id,
            "evaluations": evaluations,
        }
    except Exception:
        raise HTTPException(500, "Could not retrieve evaluation summary")
    finally:
        connection.close()


@router.get("/assessments/{assessment_id}/evaluations")
def get_employer_evaluation_summary(
    assessment_id: int,
    user=Depends(employer_user),
):
    connection = get_connection()
    try:
        with connection.cursor(row_factory=dict_row) as cursor:
            cursor.execute(
                """SELECT e.* FROM coding_evaluations e
                   JOIN submissions s ON s.id = e.submission_id
                   JOIN assessment_tasks t ON t.id = e.task_id
                   JOIN assessments a ON a.id = t.assessment_id
                   WHERE a.id = %s AND a.created_by = %s
                   ORDER BY s.submitted_at DESC NULLS LAST, e.task_id""",
                (assessment_id, user["id"]),
            )
            rows = cursor.fetchall()
        return {"assessment_id": assessment_id, "evaluations": rows}
    except Exception:
        raise HTTPException(500, "Could not retrieve evaluation summaries")
    finally:
        connection.close()
