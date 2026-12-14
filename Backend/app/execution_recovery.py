"""Reconcile durable execution receipts independently of candidate browsers.

The controller owns execution and its durable observations. Recovery only reads
those observations and ingests results; it must never create a new execution.
Each HTTP operation runs after the snapshot read connection has been closed and
before any SQL on the fresh result-ingestion connection.
"""

import asyncio
from contextlib import asynccontextmanager
import logging
import os
import threading

from psycopg.rows import dict_row

from app.database import get_connection
from app.execution_service import get_execution_service
from app.routers import workspaces as workspace_api


logger = logging.getLogger(__name__)
POLL_INTERVAL_SECONDS = 5


def _configured():
    return bool(os.getenv("EXECUTION_SERVICE_URL", "").strip()) and len(
        os.getenv("EXECUTION_SERVICE_TOKEN", "")
    ) >= 32


def _stopping(stop_event):
    return stop_event is not None and stop_event.is_set()


def reconcile_pending(stop_event=None, limit=10):
    """Observe up to ``limit`` durable receipts and return the success count.

    Workspace and receipt rows come exclusively from trusted internal database
    state. No candidate authentication or current invitation is required to
    finish grading that was previously admitted. Result ingestion retains the
    workspace API's receipt lock and frozen source/test manifest semantics.
    """
    if type(limit) is not int or not 1 <= limit <= 100:
        raise ValueError("Recovery batch limit must be between 1 and 100")
    if not _configured() or _stopping(stop_event):
        return 0

    try:
        snapshots = []
        with get_connection() as connection:
            with connection.cursor(row_factory=dict_row) as cursor:
                cursor.execute(
                    """SELECT * FROM coding_execution_receipts
                       WHERE state IN ('pending', 'cancelling')
                         AND request_payload IS NOT NULL AND grading_snapshot IS NOT NULL
                       ORDER BY updated_at, request_id LIMIT %s""",
                    (limit,),
                )
                receipts = cursor.fetchall()
                for receipt in receipts:
                    cursor.execute(
                        "SELECT * FROM workspace_sessions WHERE id = %s",
                        (receipt["workspace_id"],),
                    )
                    workspace = cursor.fetchone()
                    if workspace is not None:
                        snapshots.append((workspace, receipt))
                if receipts:
                    # Rotate the bounded batch before HTTP, including failures,
                    # so unreachable controllers cannot starve later receipts.
                    cursor.execute(
                        "UPDATE coding_execution_receipts SET updated_at = CURRENT_TIMESTAMP "
                        "WHERE request_id = ANY(%s) AND state IN ('pending', 'cancelling')",
                        ([receipt["request_id"] for receipt in receipts],),
                    )
                connection.commit()
    except Exception as exc:
        # PostgreSQL errors may include failing rows with hidden grading data.
        logger.warning("Execution recovery scan failed (%s)", type(exc).__name__)
        return 0

    execution = get_execution_service()
    completed = 0
    for workspace, receipt in snapshots:
        if _stopping(stop_event):
            break
        try:
            # Opening a connection/cursor starts no PostgreSQL transaction.
            # _retrieve_execution performs HTTP before beginning result SQL.
            with get_connection() as connection:
                with connection.cursor(row_factory=dict_row) as cursor:
                    workspace_api._retrieve_execution(
                        cursor, connection, workspace, receipt, execution,
                    )
                    # Rotate observed active receipts behind older work so a
                    # blocked cleanup cannot monopolize the bounded batch.
                    cursor.execute(
                        """UPDATE coding_execution_receipts
                           SET updated_at = CURRENT_TIMESTAMP
                           WHERE request_id = %s AND state IN ('pending', 'cancelling')""",
                        (receipt["request_id"],),
                    )
                    connection.commit()
            completed += 1
        except Exception as exc:
            logger.warning("Execution receipt recovery failed (%s)", type(exc).__name__)
    return completed


def _recovery_loop(stop_event):
    while not stop_event.is_set():
        try:
            reconcile_pending(stop_event)
        except Exception as exc:
            logger.warning("Execution recovery iteration failed (%s)", type(exc).__name__)
        if stop_event.wait(POLL_INTERVAL_SECONDS):
            break


@asynccontextmanager
async def recovery_lifespan(app):
    """Run configured-only recovery and stop it cooperatively at shutdown."""
    stop_event = threading.Event()
    worker = None
    if _configured():
        worker = threading.Thread(
            target=_recovery_loop,
            args=(stop_event,),
            name="talentforge-execution-recovery",
            daemon=True,
        )
        worker.start()
    try:
        yield
    finally:
        stop_event.set()
        if worker is not None:
            # A controller observation has a ten-second HTTP timeout; do not
            # block the ASGI event loop while the current operation finishes.
            await asyncio.to_thread(worker.join, timeout=15)
