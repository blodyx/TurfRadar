import unittest
from datetime import datetime, timezone
from unittest.mock import Mock, patch

import httpx

from app import round_worker as worker


OLD = {"name": "Old", "start": "2026-11-01T11:00:00+0000"}
NEW = {"name": "New", "start": "2026-12-06T11:00:00+0000"}
NOW = datetime(2026, 12, 6, 11, 0, tzinfo=timezone.utc)
FUTURE = {"name": "Future", "start": "2030-01-01T11:00:00+0000"}


def api_response(payload, status=200):
    return httpx.Response(status, json=payload, request=httpx.Request("GET", worker.ROUNDS_URL))


class RoundWorkerTests(unittest.TestCase):
    def setUp(self):
        clock = patch.object(worker, "datetime")
        self.addCleanup(clock.stop)
        fake_datetime = clock.start()
        fake_datetime.now.return_value = NOW
        fake_datetime.fromisoformat.side_effect = datetime.fromisoformat
        printing = patch("builtins.print")
        self.addCleanup(printing.stop)
        printing.start()

    def test_empty_and_future_only_leave_database_untouched(self):
        with (
            patch.object(worker.httpx, "get", side_effect=[api_response([]), api_response([FUTURE])]),
            patch.object(worker, "get_connection") as connect,
        ):
            worker.main()
            worker.main()
        connect.assert_not_called()

    def test_recovers_and_resets_once_even_if_timestamp_format_changes(self):
        equivalent = {**NEW, "start": "2026-12-06T12:00:00+01:00"}
        cursor = Mock()
        cursor.fetchone.side_effect = [(OLD["start"],), (OLD["start"],), (NEW["start"],)]
        with (
            patch.object(worker.httpx, "get", side_effect=[
                api_response([OLD, FUTURE]), api_response([]),
                api_response([FUTURE, NEW, OLD]), api_response([equivalent]),
            ]),
            patch.object(worker, "get_connection") as connect,
        ):
            connect.return_value.__enter__.return_value.cursor.return_value.__enter__.return_value = cursor
            for _ in range(4):
                worker.main()
        writes = [call.args for call in cursor.execute.call_args_list
                  if "SELECT value" not in call.args[0]]
        self.assertEqual(len(writes), 3)
        self.assertIn("UPDATE zones", writes[0][0])
        self.assertIn("'current_round_start'", writes[1][0])
        self.assertIn("'last_takeover_time'", writes[2][0])
        self.assertEqual(writes[1][1], (NEW["start"],))
        self.assertEqual(writes[2][1], (NEW["start"],))

    def test_stale_round_does_not_reset(self):
        cursor = Mock()
        cursor.fetchone.return_value = (NEW["start"],)
        with (
            patch.object(worker.httpx, "get", return_value=api_response([OLD])),
            patch.object(worker, "get_connection") as connect,
        ):
            connect.return_value.__enter__.return_value.cursor.return_value.__enter__.return_value = cursor
            worker.main()
        self.assertEqual(cursor.execute.call_count, 1)
        self.assertIn("SELECT value", cursor.execute.call_args.args[0])

    def test_http_and_format_errors_still_propagate(self):
        for response, error_type in (
            (api_response([], 503), httpx.HTTPStatusError),
            (api_response({}), ValueError),
            (api_response([{"start": "invalid"}]), ValueError),
        ):
            with (
                patch.object(worker.httpx, "get", return_value=response),
                patch.object(worker, "get_connection") as connect,
                self.assertRaises(error_type),
            ):
                worker.main()
            connect.assert_not_called()
