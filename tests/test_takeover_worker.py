import contextlib
from datetime import datetime, timezone
import io
import os
from pathlib import Path
import sqlite3
import unittest
from unittest.mock import patch

import httpx

from app import takeover_worker as worker


def event(seconds=0, zone_id=10, owner=7, previous=8, event_type="takeover"):
    return {
        "type": event_type,
        "time": f"2026-12-11T14:00:{seconds:02}+0000",
        "zone": {
            "id": zone_id, "name": f"Zone {zone_id}",
            "latitude": 59, "longitude": 18,
            "region": {"id": 1, "name": "Region", "country": "se"},
            "totalTakeovers": 1 if event_type == "takeover" else 0,
            **({"currentOwner": {"id": owner, "name": str(owner)},
                "previousOwner": {"id": previous, "name": str(previous)}}
               if event_type == "takeover" else {}),
        },
    }


def timestamp(seconds):
    return datetime(2026, 12, 11, 14, 0, seconds, tzinfo=timezone.utc)


class SqliteCursor:
    """Run the worker's DML locally, omitting Postgres-only locking and casts."""

    def __init__(self, conn):
        self.cursor = conn.cursor()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.cursor.close()

    def execute(self, query, args):
        query = query.replace(" FOR UPDATE", "").replace("::geography", "")
        if isinstance(args, dict):
            for key in args:
                query = query.replace(f"%({key})s", f":{key}")
        else:
            query = query.replace("%s", "?")
        # PostgreSQL coerces the feed strings into TIMESTAMPTZ.
        def encode(value):
            if isinstance(value, str) and value.startswith("2026-12-11T"):
                return worker.parse_timestamp(value).isoformat()
            return value.isoformat() if isinstance(value, datetime) else value
        args = ({key: encode(value) for key, value in args.items()}
                if isinstance(args, dict) else tuple(map(encode, args)))
        return self.cursor.execute(query, args)

    def fetchone(self):
        return self.cursor.fetchone()

    @property
    def rowcount(self):
        return self.cursor.rowcount


class FeedTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.create_function("NOW", 0, lambda: "now")
        self.db.create_function("ST_MakePoint", 2, lambda x, y: f"{x},{y}")
        self.db.create_function("ST_SetSRID", 2, lambda p, _srid: p)
        self.db.create_function("GREATEST", 2, max)
        self.db.executescript("""
            CREATE TABLE system_state (key TEXT PRIMARY KEY, value TEXT, updated_at TEXT);
            CREATE TABLE users (id INTEGER PRIMARY KEY, turf_user_id INTEGER);
            INSERT INTO users VALUES (100, 7), (101, 8);
            CREATE TABLE zones (
                id INTEGER PRIMARY KEY, name TEXT, latitude REAL, longitude REAL,
                location TEXT, current_owner_id INTEGER, current_owner_name TEXT,
                region_id INTEGER, region_name TEXT, area_id INTEGER, area_name TEXT,
                country TEXT, zone_type_id INTEGER, zone_type_name TEXT,
                points_per_hour INTEGER, takeover_points INTEGER, total_takeovers INTEGER,
                date_created TEXT, date_last_taken TEXT, is_ftt_candidate INTEGER, updated_at TEXT
            );
            CREATE TABLE user_taken_zones (
                user_id INTEGER, zone_id INTEGER, first_taken_at TEXT, last_taken_at TEXT,
                observed_take_count INTEGER DEFAULT 0, source TEXT,
                PRIMARY KEY (user_id, zone_id)
            );
            CREATE TABLE user_taken_players (
                user_id INTEGER, opponent_turf_id INTEGER, opponent_name TEXT,
                first_observed_at TEXT, last_observed_at TEXT, observed_take_count INTEGER,
                PRIMARY KEY (user_id, opponent_turf_id)
            );
            CREATE TABLE user_taken_regions (
                user_id INTEGER, region_id INTEGER, region_name TEXT,
                first_taken_at TEXT, last_taken_at TEXT, observed_take_count INTEGER,
                source TEXT, PRIMARY KEY (user_id, region_id)
            );
            CREATE TABLE user_taken_countries (
                user_id INTEGER, country TEXT, first_taken_at TEXT, last_taken_at TEXT,
                observed_take_count INTEGER, source TEXT, PRIMARY KEY (user_id, country)
            );
            CREATE TABLE player_recent_takes (
                turf_user_id INTEGER PRIMARY KEY, latest_zone_id INTEGER,
                latest_taken_at TEXT, previous_zone_id INTEGER, previous_taken_at TEXT
            );
        """)
        self.stack = contextlib.ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(patch.object(worker, "get_connection", self.connection))
        self.get = self.stack.enter_context(patch.object(worker.httpx, "get"))
        self.stack.enter_context(contextlib.redirect_stdout(io.StringIO()))

    @contextlib.contextmanager
    def connection(self):
        with self.db:
            yield self

    def cursor(self):
        return SqliteCursor(self.db)

    def poll(self, *events):
        self.get.return_value = httpx.Response(
            200, json=list(events), request=httpx.Request("GET", worker.FEED_URL),
        )
        worker.main()

    def query(self, query):
        return self.db.execute(query).fetchall()

    def state(self):
        return self.query("SELECT * FROM system_state ORDER BY key")

    def takes(self):
        return self.query(
            "SELECT zone_id, last_taken_at, observed_take_count, source "
            "FROM user_taken_zones WHERE user_id = 100 ORDER BY zone_id"
        )

    def test_new_take_replay_and_real_retake(self):
        self.poll(event(), event())
        self.assertEqual(self.takes(), [(10, timestamp(0).isoformat(), 1, "observed")])
        first_state = self.state()
        self.poll(event())
        self.assertEqual(self.state(), first_state)
        for table in ("user_taken_players", "user_taken_regions", "user_taken_countries"):
            self.assertEqual(self.query(
                f"SELECT observed_take_count FROM {table} WHERE user_id = 100"), [(1,)])
        self.assertEqual(self.get.call_args.kwargs["params"]["afterDate"],
                         "2026-12-11T13:59:59+0000")
        self.poll(event(10), event(5, owner=8, previous=7), event())
        self.assertEqual(self.takes(), [(10, timestamp(10).isoformat(), 2, "observed")])

    def test_last_taken_never_regresses_or_updates_on_equal(self):
        self.poll(event(10))
        self.db.executescript("""
            CREATE TRIGGER no_zone_date_update BEFORE UPDATE ON user_taken_zones
            BEGIN SELECT RAISE(FAIL, 'unexpected update'); END;
        """)
        with self.connection() as conn, conn.cursor() as cur:
            worker.record_taken_geography(cur, event(5))
            worker.record_taken_geography(cur, event(10))
        self.assertEqual(self.takes(), [(10, timestamp(10).isoformat(), 1, "observed")])

    def test_empty_feed_does_not_write_state(self):
        self.poll()
        self.assertEqual(self.state(), [])
        self.poll(event())
        state = self.state()
        self.poll()
        self.assertEqual(self.state(), state)

    def test_api_failure_leaves_cursor_unchanged(self):
        self.poll(event())
        state = self.state()
        self.get.return_value = httpx.Response(
            429, headers={"Retry-After": "120"},
            request=httpx.Request("GET", worker.FEED_URL),
        )
        with self.assertRaises(httpx.HTTPStatusError):
            worker.main()
        self.assertEqual(self.state(), state)

    def test_failed_boundary_write_rolls_back_events_and_cursor(self):
        self.poll(event())
        state = self.state()
        self.db.executescript("""
            CREATE TRIGGER fail_boundary BEFORE UPDATE ON system_state
            WHEN NEW.key = 'last_takeover_time_events'
            BEGIN SELECT RAISE(FAIL, 'boundary write failed'); END;
        """)
        with self.assertRaises(sqlite3.IntegrityError):
            self.poll(event(5, zone_id=12))
        self.assertEqual(self.state(), state)
        self.assertEqual(self.takes(), [(10, timestamp(0).isoformat(), 1, "observed")])
        self.assertEqual(self.query("SELECT id FROM zones"), [(10,)])

    def test_same_timestamp_across_responses_and_new_zone(self):
        self.poll(event())
        # A fresh worker has no local state; all boundary identities are in the DB.
        self.poll(event(zone_id=11), event(), event(zone_id=12, event_type="zone"))
        self.poll(event(zone_id=12, event_type="zone"), event(), event(zone_id=11))
        self.assertEqual(self.takes(), [(10, timestamp(0).isoformat(), 1, "observed"),
                                        (11, timestamp(0).isoformat(), 1, "observed")])
        self.assertEqual(self.query("SELECT id, is_ftt_candidate FROM zones ORDER BY id"),
                         [(10, 0), (11, 0), (12, 1)])

    def test_late_zone_creation_does_not_undo_takeover_at_same_time(self):
        self.poll(event())
        self.poll(event(event_type="zone"))
        self.assertEqual(self.query("SELECT current_owner_id, is_ftt_candidate FROM zones"),
                         [(7, 0)])

    def test_legacy_cursor_does_not_replay_already_applied_event(self):
        self.poll(event())
        self.db.execute("DELETE FROM system_state WHERE key = 'last_takeover_time_events'")
        self.db.commit()
        self.poll(event(), event(zone_id=11))
        self.assertEqual(self.takes(), [(10, timestamp(0).isoformat(), 1, "observed"),
                                        (11, timestamp(0).isoformat(), 1, "observed")])

    def test_import_can_leave_date_null_and_preserves_source(self):
        self.db.execute(
            "INSERT INTO user_taken_zones (user_id, zone_id, observed_take_count, source) "
            "VALUES (100, 10, 0, 'imported') ON CONFLICT DO NOTHING"
        )
        self.db.commit()
        self.assertEqual(self.takes(), [(10, None, 0, "imported")])
        self.poll(event())
        self.assertEqual(self.takes(), [(10, timestamp(0).isoformat(), 1, "imported")])


class PollingTests(unittest.TestCase):
    def test_429_retry_after_5xx_network_and_recovery(self):
        request = httpx.Request("GET", worker.FEED_URL)

        def http_error(status, headers=None):
            response = httpx.Response(status, headers=headers, request=request)
            return httpx.HTTPStatusError("test", request=request, response=response)

        with (patch.object(worker, "POLL_INTERVAL_SECONDS", 5),
              patch.object(worker, "main", side_effect=[
                  http_error(429, {"Retry-After": "120"}), http_error(429),
                  http_error(503), httpx.ConnectError("offline"), None,
              ]),
              patch.object(worker, "record_error"),
              patch.object(worker.time, "sleep", side_effect=[
                  None, None, None, None, KeyboardInterrupt(),
              ]) as sleep):
            with self.assertRaises(KeyboardInterrupt):
                worker.run_forever()
        self.assertEqual([call.args[0] for call in sleep.call_args_list],
                         [120, 120, 40, 80, 5])

    def test_http_date_retry_after(self):
        response = httpx.Response(429, headers={"Retry-After": "Fri, 11 Dec 2026 14:01:00 GMT"})
        with patch.object(worker, "datetime", wraps=datetime) as clock:
            clock.now.return_value = timestamp(0)
            self.assertEqual(worker.retry_after_seconds(response), 60)

    def test_interval_config_read_from_environment(self):
        with patch.dict(os.environ, {"TAKEOVER_POLL_INTERVAL_SECONDS": "9"}):
            self.assertEqual(worker.positive_seconds("TAKEOVER_POLL_INTERVAL_SECONDS", 5), 9)
        compose = (Path(__file__).resolve().parents[1] / "compose.yaml").read_text()
        self.assertEqual(compose.count("\n      TAKEOVER_POLL_INTERVAL_SECONDS:"), 1)
        self.assertIn("${TAKEOVER_POLL_INTERVAL_SECONDS:-5}", compose)


if __name__ == "__main__":
    unittest.main()
