"""Browser-independent recovery; fake PostgreSQL and controller only."""

import os
import threading
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

from fastapi import HTTPException

from app import execution_recovery as recovery


CONFIGURED = {
    "EXECUTION_SERVICE_URL": "https://controller.invalid",
    "EXECUTION_SERVICE_TOKEN": "test-service-token-" + "x" * 32,
}


class FakeCursor:
    def __init__(self, connection, receipts=(), workspaces=()):
        self.connection = connection
        self.receipts = list(receipts)
        self.workspaces = iter(workspaces)

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def execute(self, query, params=None):
        self.connection.in_transaction = True
        self.connection.queries.append((query, params))

    def fetchall(self):
        return self.receipts

    def fetchone(self):
        return next(self.workspaces)


class FakeConnection:
    def __init__(self, receipts=(), workspaces=()):
        self.closed = False
        self.committed = False
        self.in_transaction = False
        self.queries = []
        self.current_cursor = FakeCursor(self, receipts, workspaces)

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.closed = True
        self.in_transaction = False
        return False

    def cursor(self, **_):
        return self.current_cursor

    def commit(self):
        self.committed = True
        self.in_transaction = False


def fixture(state="pending"):
    workspace = {"id": uuid4(), "status": "expired", "task_id": 7, "submission_id": 9}
    receipt = {
        "request_id": uuid4(), "workspace_id": workspace["id"], "state": state,
        "request_payload": {"source": "immutable-fixture"},
        "grading_snapshot": {"expected": "PRIVATE_GRADING_FIXTURE"},
    }
    return workspace, receipt


class ExecutionRecoveryTests(unittest.TestCase):
    def test_missing_or_short_service_configuration_never_opens_database(self):
        for env in ({}, {**CONFIGURED, "EXECUTION_SERVICE_TOKEN": "x" * 31}):
            with self.subTest(env=bool(env)), patch.dict(os.environ, env, clear=True), \
                 patch.object(recovery, "get_connection") as connect, \
                 patch.object(recovery, "get_execution_service") as service:
                self.assertEqual(recovery.reconcile_pending(), 0)
                connect.assert_not_called()
                service.assert_not_called()

    def test_browser_closed_result_is_ingested_after_read_connection_closes(self):
        workspace, receipt = fixture()
        reader = FakeConnection([receipt], [workspace])
        writer = FakeConnection()
        controller = Mock()

        def ingest(cursor, connection, row, frozen, execution):
            self.assertTrue(reader.closed)
            self.assertTrue(reader.committed)
            self.assertFalse(reader.in_transaction)
            self.assertIs(connection, writer)
            self.assertFalse(connection.in_transaction)
            self.assertIs(row, workspace)
            self.assertIs(frozen, receipt)
            self.assertIs(execution, controller)
            execution.observe(row["id"], frozen["request_payload"])
            cursor.execute("INSERT RESULT EVIDENCE")
            connection.commit()

        with patch.dict(os.environ, CONFIGURED, clear=True), \
             patch.object(recovery, "get_connection", side_effect=[reader, writer]), \
             patch.object(recovery, "get_execution_service", return_value=controller), \
             patch.object(recovery.workspace_api, "_retrieve_execution", side_effect=ingest) as retrieve:
            self.assertEqual(recovery.reconcile_pending(), 1)
        retrieve.assert_called_once()
        controller.observe.assert_called_once_with(workspace["id"], receipt["request_payload"])
        controller.execute.assert_not_called()
        self.assertTrue(writer.closed)
        self.assertTrue(writer.committed)

    def test_restart_scan_recovers_pending_and_cancelling_from_database(self):
        first_workspace, first_receipt = fixture("pending")
        second_workspace, second_receipt = fixture("cancelling")
        reader = FakeConnection(
            [first_receipt, second_receipt], [first_workspace, second_workspace],
        )
        writers = [FakeConnection(), FakeConnection()]
        with patch.dict(os.environ, CONFIGURED, clear=True), \
             patch.object(recovery, "get_connection", side_effect=[reader, *writers]), \
             patch.object(recovery, "get_execution_service"), \
             patch.object(recovery.workspace_api, "_retrieve_execution") as retrieve:
            self.assertEqual(recovery.reconcile_pending(limit=2), 2)
        query, params = reader.queries[0]
        self.assertIn("state IN ('pending', 'cancelling')", query)
        self.assertEqual(params, (2,))
        self.assertEqual([call.args[3] for call in retrieve.call_args_list], [first_receipt, second_receipt])
        self.assertTrue(all(connection.closed for connection in [reader, *writers]))

    def test_active_receipt_poll_timestamp_rotates_only_after_controller_observation(self):
        workspace, receipt = fixture("cancelling")
        reader = FakeConnection([receipt], [workspace])
        writer = FakeConnection()

        def observe_before_sql(cursor, connection, *_):
            self.assertTrue(reader.closed)
            self.assertFalse(connection.in_transaction)
            self.assertEqual(connection.queries, [])
            return {"status": "cancelling"}

        with patch.dict(os.environ, CONFIGURED, clear=True), \
             patch.object(recovery, "get_connection", side_effect=[reader, writer]), \
             patch.object(recovery, "get_execution_service"), \
             patch.object(recovery.workspace_api, "_retrieve_execution", side_effect=observe_before_sql):
            self.assertEqual(recovery.reconcile_pending(limit=1), 1)
        self.assertEqual(len(writer.queries), 1)
        query, params = writer.queries[0]
        self.assertIn("SET updated_at = CURRENT_TIMESTAMP", query)
        self.assertIn("state IN ('pending', 'cancelling')", query)
        self.assertEqual(params, (receipt["request_id"],))
        self.assertTrue(writer.committed)

    def test_one_unavailable_run_does_not_prevent_other_receipt_recovery(self):
        first_workspace, first_receipt = fixture()
        second_workspace, second_receipt = fixture()
        reader = FakeConnection([first_receipt, second_receipt], [first_workspace, second_workspace])
        with patch.dict(os.environ, CONFIGURED, clear=True), \
             patch.object(recovery, "get_connection", side_effect=[reader, FakeConnection(), FakeConnection()]), \
             patch.object(recovery, "get_execution_service"), \
             patch.object(recovery.workspace_api, "_retrieve_execution", side_effect=[
                 HTTPException(503, "PRIVATE_GRADING_FIXTURE"), {},
             ]), self.assertLogs(recovery.logger, level="WARNING") as logs:
            self.assertEqual(recovery.reconcile_pending(), 1)
        self.assertIn("HTTPException", " ".join(logs.output))
        self.assertNotIn("PRIVATE_GRADING_FIXTURE", " ".join(logs.output))

    def test_scan_errors_log_only_exception_type(self):
        with patch.dict(os.environ, CONFIGURED, clear=True), \
             patch.object(recovery, "get_connection", side_effect=RuntimeError("PRIVATE_GRADING_FIXTURE")), \
             patch.object(recovery, "get_execution_service") as service, \
             self.assertLogs(recovery.logger, level="WARNING") as logs:
            self.assertEqual(recovery.reconcile_pending(), 0)
        service.assert_not_called()
        self.assertIn("RuntimeError", " ".join(logs.output))
        self.assertNotIn("PRIVATE_GRADING_FIXTURE", " ".join(logs.output))

    def test_shutdown_stops_between_receipts(self):
        workspace, receipt = fixture()
        stop = threading.Event()
        reader = FakeConnection([receipt, receipt], [workspace, workspace])

        def stop_after_first(*_):
            stop.set()

        with patch.dict(os.environ, CONFIGURED, clear=True), \
             patch.object(recovery, "get_connection", side_effect=[reader, FakeConnection()]) as connect, \
             patch.object(recovery, "get_execution_service"), \
             patch.object(recovery.workspace_api, "_retrieve_execution", side_effect=stop_after_first) as retrieve:
            self.assertEqual(recovery.reconcile_pending(stop), 1)
        self.assertEqual(connect.call_count, 2)
        retrieve.assert_called_once()

    def test_stopped_recovery_never_opens_database(self):
        stop = threading.Event()
        stop.set()
        with patch.dict(os.environ, CONFIGURED, clear=True), \
             patch.object(recovery, "get_connection") as connect:
            self.assertEqual(recovery.reconcile_pending(stop), 0)
        connect.assert_not_called()

    def test_batch_limit_rejects_unbounded_or_invalid_values(self):
        for limit in (0, -1, 101, True, "10"):
            with self.subTest(limit=limit), self.assertRaises(ValueError):
                recovery.reconcile_pending(limit=limit)


class RecoveryLifespanTests(unittest.IsolatedAsyncioTestCase):
    async def test_unconfigured_lifespan_does_not_start_thread(self):
        with patch.dict(os.environ, {}, clear=True), patch.object(recovery.threading, "Thread") as thread:
            async with recovery.recovery_lifespan(None):
                thread.assert_not_called()
        thread.assert_not_called()

    async def test_configured_lifespan_starts_and_cooperatively_stops_recovery(self):
        started = threading.Event()
        stopped = threading.Event()

        def loop(stop_event):
            started.set()
            stop_event.wait(5)
            stopped.set()

        with patch.dict(os.environ, CONFIGURED, clear=True), patch.object(recovery, "_recovery_loop", side_effect=loop):
            async with recovery.recovery_lifespan(None):
                self.assertTrue(started.wait(1))
        self.assertTrue(stopped.is_set())


if __name__ == "__main__":
    unittest.main()
