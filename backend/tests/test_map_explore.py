import re
import unittest
from unittest.mock import patch

from fastapi import HTTPException

from app import api


class _Cursor:
    def __init__(self, user, zone_rows, player_rows):
        self.user = user
        self.zone_rows = zone_rows
        self.player_rows = player_rows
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
        return self.user if self.fetchone_count == 1 else None

    def fetchall(self):
        query = self.queries[-1][0]
        return self.player_rows if "FROM visible_players vp" in query else self.zone_rows


class _Connection:
    def __init__(self, cursor):
        self.cursor_value = cursor

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def cursor(self):
        return self.cursor_value


def _zone_row(category, zone_id, rank, count, **overrides):
    row = {
        "category": category,
        "zone_id": zone_id,
        "name": f"Zone {zone_id}",
        "latitude": 10.1,
        "longitude": 179.5,
        "center_distance_m": 1200,
        "unique_owner": category == "unique",
        "area_name": "Area",
        "region_name": "Region",
        "effective_country": "SE",
        "untaken": category == "untaken",
        "ftt": category == "ftt",
        "new_area": False,
        "new_region": False,
        "new_country": False,
        "category_rank": rank,
        "category_count": count,
    }
    return {**row, **overrides}


def _player_row(category):
    return {
        "category": category,
        "turf_user_id": 88,
        "name": "Player",
        "latitude": 10.2,
        "longitude": -179.8,
        "last_seen_at": "2026-04-04T12:00:00+00:00",
        "center_distance_m": 2500,
        "unique_player": category == "uniquePlayer",
        "assist": category == "assist",
        "category_rank": 1,
        "category_count": 1,
    }


def _user():
    return {
        "id": 7,
        "turf_user_id": 42,
        "radar_enabled": True,
        "radar_unique_players": True,
        "radar_untaken_zones": True,
        "radar_assists": True,
        "radar_nearest": True,
    }


class MapExploreTests(unittest.TestCase):
    def test_bounds_validation_and_dateline_split(self):
        center = api._validate_explore_bounds(10, 179, 10.4, -179.9)
        self.assertAlmostEqual(center[0], 10.2)
        self.assertAlmostEqual(center[1], 179.55)

        predicate, params = api._explore_bbox_predicate(
            "z.location", 10, 179, 10.4, -179.9
        )
        self.assertIn("OR", predicate)
        self.assertEqual(params, (179, 10, 10.4, 10, -179.9, 10.4))

    def test_rejects_invalid_and_oversized_bounds(self):
        with self.assertRaises(HTTPException) as invalid:
            api._validate_explore_bounds(10, -180, 10, 180)
        self.assertEqual(invalid.exception.status_code, 400)

        with self.assertRaises(HTTPException) as oversized:
            api._validate_explore_bounds(10, 170, 10.2, -170)
        self.assertEqual(oversized.exception.status_code, 413)

    @patch("app.api.get_current_user", return_value={"user_id": 7})
    def test_read_only_endpoint_merges_categories_and_reports_caps(self, _get_user):
        zone_rows = [
            _zone_row("untaken", 12, 1, 81, untaken=True, ftt=True),
            _zone_row("untaken", 999, 81, 81),
            _zone_row("ftt", 12, 1, 1, untaken=True, ftt=True),
            _zone_row("unique", 13, 1, 1),
        ]
        player_rows = [_player_row("assist")]
        cursor = _Cursor(_user(), zone_rows, player_rows)

        with patch("app.api.get_connection", return_value=_Connection(cursor)):
            response = api.explore_map(
                object(),
                south=10,
                west=179,
                north=10.4,
                east=-179.9,
            )

        self.assertEqual(len(response["zones"]), 2)
        self.assertEqual(response["zones"][0]["zoneId"], 12)
        self.assertEqual(
            response["zones"][0]["properties"],
            {
                "unique": False,
                "untaken": True,
                "ftt": True,
                "newArea": False,
                "newRegion": False,
                "newCountry": False,
            },
        )
        self.assertEqual(response["zones"][1]["zoneId"], 13)
        self.assertTrue(response["zones"][1]["properties"]["unique"])
        self.assertEqual(response["summary"]["uniqueZones"], {"count": 1, "truncated": False})
        self.assertEqual(len(response["players"]), 1)
        self.assertTrue(response["players"][0]["properties"]["assist"])
        self.assertNotIn("uniquePlayer", response["players"][0]["properties"])
        self.assertEqual(response["summary"]["untaken"], {"count": 80, "truncated": True})
        self.assertTrue(response["truncated"])
        self.assertIn("untaken", response["truncatedCategories"])
        self.assertEqual(len(cursor.queries), 3)

        for query, params in cursor.queries:
            self.assertNotRegex(
                query.upper(),
                re.compile(r"\b(INSERT|UPDATE|DELETE|CREATE|ALTER|DROP)\b"),
            )
        zone_query, zone_params = cursor.queries[1]
        self.assertIn("ST_Intersects", zone_query)
        self.assertIn("user_taken_players", zone_query)
        self.assertIn("turfa_taken_players", zone_query)
        self.assertNotIn("visible_players", zone_query)
        self.assertEqual(zone_params[-1], api.EXPLORE_ZONE_CATEGORY_CAP + 1)
        self.assertEqual(zone_params[3:9], (179, 10, 10.4, 10, -179.9, 10.4))
        player_query, player_params = cursor.queries[2]
        self.assertIn("visible_players", player_query)
        self.assertIn("user_assisted_players", player_query)
        self.assertNotIn("unique_player", player_query)
        self.assertEqual(player_params[-1], api.EXPLORE_PLAYER_CATEGORY_CAP + 1)


if __name__ == "__main__":
    unittest.main()
