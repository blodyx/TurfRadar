from datetime import datetime, timedelta, timezone
import unittest
from unittest.mock import patch

from fastapi import HTTPException

from app import api
from app import takeover_worker


class _Cursor:
    def __init__(self, row=None):
        self.row = row
        self.query = None
        self.params = None

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def execute(self, query, params):
        self.query = query
        self.params = params

    def fetchone(self):
        return self.row


class _Connection:
    def __init__(self, cursor):
        self.cursor_value = cursor

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def cursor(self):
        return self.cursor_value


class GhostTrailTests(unittest.TestCase):
    def test_api_returns_recent_takeovers_in_chronological_order(self):
        now = datetime.now(timezone.utc)
        row = {
            "turf_user_id": 88,
            "turf_name": "Player",
            "position_latitude": 10.3,
            "position_longitude": 20.4,
            "position_updated_at": now - timedelta(seconds=20),
            "previous_zone_id": 2,
            "previous_zone_name": "Older",
            "previous_zone_latitude": 10.1,
            "previous_zone_longitude": 20.1,
            "previous_taken_at": now - timedelta(minutes=7),
            "latest_zone_id": 3,
            "latest_zone_name": "Newer",
            "latest_zone_latitude": 10.2,
            "latest_zone_longitude": 20.2,
            "latest_taken_at": now - timedelta(minutes=2),
        }
        cursor = _Cursor(row)

        with (
            patch("app.api.get_current_user", return_value={"user_id": 7}),
            patch("app.api.get_connection", return_value=_Connection(cursor)),
        ):
            result = api.radar_assist_trail(88, object())

        self.assertEqual(cursor.params, (88, 88, 7, 88, 88))
        self.assertIn("INTERVAL '30 minutes'", cursor.query)
        self.assertIn("INTERVAL '5 minutes'", cursor.query)
        self.assertEqual([take["zoneId"] for take in result["takeovers"]], [2, 3])
        self.assertEqual(result["position"]["latitude"], 10.3)

    def test_api_returns_no_available_trail_for_non_candidate(self):
        cursor = _Cursor(None)
        with (
            patch("app.api.get_current_user", return_value={"user_id": 7}),
            patch("app.api.get_connection", return_value=_Connection(cursor)),
        ):
            with self.assertRaises(HTTPException) as raised:
                api.radar_assist_trail(88, object())
        self.assertEqual(raised.exception.status_code, 404)

    def test_api_allows_recent_takes_without_a_fresh_position(self):
        now = datetime.now(timezone.utc)
        row = {
            "turf_user_id": 88,
            "turf_name": "Player",
            "position_latitude": None,
            "position_longitude": None,
            "position_updated_at": None,
            "previous_zone_id": None,
            "previous_zone_name": None,
            "previous_zone_latitude": None,
            "previous_zone_longitude": None,
            "previous_taken_at": None,
            "latest_zone_id": 3,
            "latest_zone_name": "Recent zone",
            "latest_zone_latitude": 10.2,
            "latest_zone_longitude": 20.2,
            "latest_taken_at": now - timedelta(minutes=2),
        }
        cursor = _Cursor(row)
        with (
            patch("app.api.get_current_user", return_value={"user_id": 7}),
            patch("app.api.get_connection", return_value=_Connection(cursor)),
        ):
            result = api.radar_assist_trail(88, object())
        self.assertIn(
            "COALESCE(vp.turf_user_id, ras.candidate_turf_id) AS turf_user_id",
            cursor.query,
        )
        self.assertIn(
            "COALESCE(vp.turf_name, ras.candidate_name) AS turf_name",
            cursor.query,
        )
        self.assertIn(
            "ON rt.turf_user_id = COALESCE(\n"
            "                        vp.turf_user_id,\n"
            "                        ras.candidate_turf_id",
            cursor.query,
        )
        self.assertIn("uap.other_turf_id = %s", cursor.query)
        self.assertEqual(cursor.params, (88, 88, 7, 88, 88))
        self.assertEqual(result["player"], {"turfId": 88, "name": "Player"})
        self.assertIsNone(result["position"])
        self.assertEqual([take["zoneId"] for take in result["takeovers"]], [3])

    def test_api_returns_empty_trail_when_candidate_has_no_recent_observations(self):
        cursor = _Cursor({"turf_user_id": 88, "turf_name": "Player"})
        with (
            patch("app.api.get_current_user", return_value={"user_id": 7}),
            patch("app.api.get_connection", return_value=_Connection(cursor)),
        ):
            result = api.radar_assist_trail(88, object())
        self.assertEqual(result["takeovers"], [])
        self.assertIsNone(result["position"])

    def test_takeover_worker_records_valid_take_by_turf_id(self):
        cursor = _Cursor()
        takeover_worker.record_recent_player_take(
            cursor,
            {
                "type": "takeover",
                "time": "2026-12-02T12:10:00+00:00",
                "zone": {
                    "id": 123,
                    "currentOwner": {"id": 88, "name": "Player"},
                },
            },
        )
        self.assertIn("INSERT INTO player_recent_takes", cursor.query)
        self.assertIn("ON CONFLICT (turf_user_id)", cursor.query)
        self.assertEqual(cursor.params[:2], (88, 123))

    def test_takeover_worker_ignores_non_takeovers(self):
        cursor = _Cursor()
        takeover_worker.record_recent_player_take(
            cursor,
            {"type": "zone", "time": "2026-12-02T12:10:00+00:00", "zone": {"id": 123}},
        )
        self.assertIsNone(cursor.query)


if __name__ == "__main__":
    unittest.main()
