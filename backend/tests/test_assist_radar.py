import unittest
from unittest.mock import patch

from app.radar_worker import scan_assist_candidates, send_assist_batch
from app.takeover_worker import record_assists


class _AssistCursor:
    def __init__(self):
        self.local_users = {201: 1, 202: 2}
        self.events = set()
        self.relations = {}
        self.result = None
        self.rows = []

    def execute(self, query, params):
        if "SELECT id FROM zones" in query:
            self.result = (params[0],)
        elif "WHERE turf_user_id = ANY(%s)" in query:
            self.rows = [
                (self.local_users[turf_id],)
                for turf_id in params[0]
                if turf_id in self.local_users
            ]
        elif "INSERT INTO user_assists" in query:
            event_key = (
                params[0],
                params[1],
                params[2],
                params[4],
            )
            if event_key in self.events:
                self.result = None
            else:
                self.events.add(event_key)
                self.result = (len(self.events),)
        elif "INSERT INTO user_assisted_players" in query:
            user_id, other_turf_id, name, first_at, last_at, count = params
            key = (user_id, other_turf_id)
            relation = self.relations.get(key)
            if relation is None:
                self.relations[key] = {
                    "name": name,
                    "first": first_at,
                    "last": last_at,
                    "count": count,
                    "source": "observed",
                }
            else:
                relation["name"] = name or relation["name"]
                relation["first"] = min(relation["first"], first_at)
                relation["last"] = max(relation["last"], last_at)
                relation["count"] += count
        else:
            raise AssertionError(f"Unexpected SQL: {query}")

    def fetchone(self):
        result = self.result
        self.result = None
        return result

    def fetchall(self):
        rows = self.rows
        self.rows = []
        return rows


class _CandidateCursor:
    def __init__(self):
        self.candidates = []
        self.states = {}
        self.cooldown_elapsed = False
        self.result = None

    def execute(self, query, params):
        if "FROM visible_players vp" in query:
            self.result = None
        elif "SELECT currently_visible, notified_at" in query:
            state = self.states.get((params[0], params[1]))
            self.result = (
                (state["visible"], state["notified"])
                if state
                else None
            )
        elif "SELECT NOW() - %s" in query:
            self.result = (self.cooldown_elapsed,)
        elif "INSERT INTO radar_assist_state" in query:
            user_id, candidate_id, name = params
            state = self.states.setdefault(
                (user_id, candidate_id),
                {"visible": False, "notified": None},
            )
            state["visible"] = True
            state["name"] = name
        elif "SET notified_at = NOW()" in query:
            for candidate_id in params[1]:
                self.states[(params[0], candidate_id)]["notified"] = "notified"
        elif "SET currently_visible = FALSE" in query:
            user_id = params[0]
            visible_ids = params[1] if "NOT (candidate_turf_id = ANY(%s))" in query else []
            for (state_user_id, candidate_id), state in self.states.items():
                if state_user_id == user_id and candidate_id not in visible_ids:
                    state["visible"] = False
        else:
            raise AssertionError(f"Unexpected SQL: {query}")

        if "FROM visible_players vp" in query:
            self.result = self.candidates

    def fetchone(self):
        result = self.result
        self.result = None
        return result

    def fetchall(self):
        result = self.result or []
        self.result = None
        return result


class AssistRadarTests(unittest.TestCase):
    def setUp(self):
        self.cursor = _AssistCursor()
        self.event = {
            "type": "takeover",
            "time": "2026-01-02T03:04:05+00:00",
            "zone": {
                "id": 1234,
                "currentOwner": {"id": 301, "name": "Owner"},
            },
            "assists": [{"id": 201}, {"id": 202}],
        }

    def test_live_event_is_deduplicated_and_relations_point_to_owner(self):
        record_assists(self.cursor, self.event)
        record_assists(self.cursor, self.event)

        self.assertEqual(len(self.cursor.events), 2)
        self.assertEqual(
            set(self.cursor.relations),
            {(1, 301), (2, 301)},
        )
        self.assertEqual(
            {relation["count"] for relation in self.cursor.relations.values()},
            {1},
        )

    def test_self_assist_is_not_recorded(self):
        event = {
            **self.event,
            "assists": [{"id": 301}],
        }
        record_assists(self.cursor, event)
        self.assertEqual(self.cursor.events, set())
        self.assertEqual(self.cursor.relations, {})

    @patch("app.radar_worker.send_payload", return_value=True)
    def test_push_message_uses_assist_language_without_sending_real_push(self, send):
        candidates = [
            {"candidate_name": "HappyF", "distance_m": 1420},
        ]
        self.assertTrue(send_assist_batch(None, 7, candidates))
        payload = send.call_args.args[2]
        self.assertEqual(payload["title"], "Ny assistmöjlighet")
        self.assertIn("1,4 km", payload["body"])
        self.assertIn("saknas i din assisthistorik", payload["body"])

    @patch("app.radar_worker.send_assist_batch", return_value=True)
    def test_candidate_notifications_suppress_repeats_and_respect_reentry_cooldown(self, send):
        cursor = _CandidateCursor()
        cursor.candidates = [(901, "Candidate", 500)]

        self.assertEqual(scan_assist_candidates(cursor, 7, True), 1)
        self.assertEqual(scan_assist_candidates(cursor, 7, True), 0)
        self.assertEqual(send.call_count, 1)

        cursor.candidates = []
        self.assertEqual(scan_assist_candidates(cursor, 7, True), 0)
        cursor.candidates = [(901, "Candidate", 500)]
        cursor.cooldown_elapsed = False
        self.assertEqual(scan_assist_candidates(cursor, 7, True), 0)
        self.assertEqual(send.call_count, 1)

        cursor.candidates = []
        scan_assist_candidates(cursor, 7, True)
        cursor.candidates = [(901, "Candidate", 500)]
        cursor.cooldown_elapsed = True
        self.assertEqual(scan_assist_candidates(cursor, 7, True), 1)
        self.assertEqual(send.call_count, 2)

    @patch("app.radar_worker.send_assist_batch", return_value=True)
    def test_push_master_switch_suppresses_and_can_resume_assist_notifications(self, send):
        cursor = _CandidateCursor()
        cursor.candidates = [(901, "Candidate", 500)]

        self.assertEqual(scan_assist_candidates(cursor, 7, True, False), 0)
        send.assert_not_called()

        self.assertEqual(scan_assist_candidates(cursor, 7, True, True), 1)
        send.assert_called_once()

    @patch("app.radar_worker.send_assist_batch", return_value=True)
    def test_assist_push_switch_suppresses_only_assist_notifications(self, send):
        cursor = _CandidateCursor()
        cursor.candidates = [(901, "Candidate", 500)]

        self.assertEqual(
            scan_assist_candidates(cursor, 7, True, True, False),
            0,
        )
        send.assert_not_called()

        self.assertEqual(
            scan_assist_candidates(cursor, 7, True, True, True),
            1,
        )
        send.assert_called_once()


if __name__ == "__main__":
    unittest.main()
