import unittest
from unittest.mock import patch

from app import api


class _Cursor:
    def __init__(self, user):
        self.user = user
        self.queries = []
        self.fetchone_count = 0

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def execute(self, query, params):
        self.queries.append((query, params))

    def fetchone(self):
        self.fetchone_count += 1
        if self.fetchone_count == 1:
            return self.user
        return None

    def fetchall(self):
        return []


class _Connection:
    def __init__(self, cursor):
        self.cursor_value = cursor

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def cursor(self):
        return self.cursor_value


def _radar_user(radar_nearest):
    return {
        "id": 7,
        "turf_user_id": 42,
        "turf_name": "TestUser",
        "radius_m": 2000,
        "radar_enabled": True,
        "radar_mode": "radius",
        "radar_unique_players": False,
        "radar_untaken_zones": False,
        "radar_assists": False,
        "radar_nearest": radar_nearest,
        "push_enabled": True,
        "push_assists": True,
        "push_unique_players": True,
        "push_ftt": True,
        "push_untaken_zones": True,
        "latitude": 59.0,
        "longitude": 18.0,
        "position_updated_at": None,
        "position_age_seconds": None,
    }


class RadarNearestTests(unittest.TestCase):
    @patch("app.api.get_current_user", return_value={"user_id": 7})
    def test_disabled_setting_skips_nearest_queries_and_response_data(self, _get_user):
        cursor = _Cursor(_radar_user(False))

        with patch("app.api.get_connection", return_value=_Connection(cursor)):
            response = api.radar(object())

        self.assertNotIn("nearest", response)
        self.assertFalse(response["user"]["radarNearest"])
        self.assertEqual(len(cursor.queries), 1)

    @patch("app.api.get_current_user", return_value={"user_id": 7})
    def test_settings_endpoint_persists_nearest_toggle(self, _get_user):
        returned_settings = {
            "radius_m": 2000,
            "radar_enabled": True,
            "radar_mode": "radius",
            "radar_unique_players": True,
            "radar_untaken_zones": False,
            "radar_assists": False,
            "radar_nearest": False,
            "push_enabled": True,
            "push_assists": True,
            "push_unique_players": True,
            "push_ftt": True,
            "push_untaken_zones": True,
        }
        cursor = _Cursor(returned_settings)

        with patch("app.api.get_connection", return_value=_Connection(cursor)):
            response = api.update_settings(
                api.RadarSettings(radarNearest=False),
                object(),
            )

        self.assertFalse(response["radarNearest"])
        query, params = cursor.queries[0]
        self.assertIn("radar_nearest = COALESCE", query)
        self.assertFalse(params["radar_nearest"])

    @patch("app.api.get_current_user", return_value={"user_id": 7})
    def test_enabled_setting_runs_unbounded_knn_queries_without_push_state(self, _get_user):
        cursor = _Cursor(_radar_user(True))

        with patch("app.api.get_connection", return_value=_Connection(cursor)):
            response = api.radar(object())

        self.assertEqual(
            set(response["nearest"]),
            {
                "uniquePlayer",
                "assist",
                "untakenZone",
                "ftt",
                "newArea",
                "newRegion",
                "newCountry",
            },
        )
        nearest_queries = [query for query, _params in cursor.queries[1:]]
        self.assertEqual(len(nearest_queries), 7)
        for query in nearest_queries:
            self.assertIn("CROSS JOIN LATERAL", query)
            self.assertIn("<->", query)
            self.assertNotIn("ST_DWithin", query)
            self.assertNotIn("u.radius_m", query)
            self.assertNotIn("UPDATE ", query)
            self.assertFalse(
                any(
                    state_table in query
                    for state_table in (
                        "radar_player_state",
                        "radar_untaken_zone_state",
                        "radar_assist_state",
                        "radar_ftt_state",
                    )
                )
            )
        unique_player_query = nearest_queries[5]
        self.assertIn("FROM zones z", unique_player_query)
        self.assertIn("z.current_owner_id IS NOT NULL", unique_player_query)
        self.assertIn("z.name AS zone_name", unique_player_query)
        self.assertIn("user_taken_players", unique_player_query)
        self.assertIn("turfa_taken_players", unique_player_query)
        self.assertIn("LEFT JOIN visible_players vp", unique_player_query)
        self.assertIn("vp.last_seen_at >= NOW() - INTERVAL '90 seconds'", unique_player_query)
        self.assertIn("candidate.player_latitude", unique_player_query)


if __name__ == "__main__":
    unittest.main()
