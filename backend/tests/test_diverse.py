import ast
import json
import re
import sqlite3
import unittest
from pathlib import Path

root = Path(__file__).resolve().parents[1]


def load_api(path):
    tree = ast.parse(path.read_text())
    names = {"radar", "_radar_response", "explore_map", "ROUND_UNIQUE_SQL", "ROUND_START_SQL",
             "EFFECTIVE_COUNTRY_SQL", "AUTO_RADIUS_M", "EXPLORE_ZONE_CATEGORY_CAP",
             "EXPLORE_PLAYER_CATEGORY_CAP"}
    nodes = []
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name in names:
            node.decorator_list.clear()
            nodes.append(node)
        if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name) and node.targets[0].id in names:
            nodes.append(node)
    scope = {
        "Request": object, "json": json, "_build_auto_search_area": lambda user: user.get("shape"),
        "get_current_user": lambda request: {"user_id": 7},
        "_validate_explore_bounds": lambda *args: (60, 18),
        "_explore_bbox_predicate": lambda column, *_: (f"ST_Intersects({column}, %s)", ("bounds",)),
    }
    exec(compile(ast.Module(body=nodes, type_ignores=[]), str(path), "exec"), scope)
    return scope


class Cursor:
    def __init__(self, user, rows=()):
        self.user, self.rows = user, rows
        self.calls = []

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def cursor(self):
        return self

    def execute(self, query, params):
        assert query.count("%s") == len(params)
        self.calls.append((query, params))

    def fetchone(self):
        return self.user

    def fetchall(self):
        return list(self.rows)


USER = dict(id=7, turf_user_id=42, turf_name="Test", radar_enabled=True, radius_m=500,
            radar_mode="radius", radar_unique_players=False, radar_untaken_zones=False,
            radar_assists=False, radar_nearest=False, push_enabled=False, push_assists=False,
            push_unique_players=False, push_ftt=False, push_untaken_zones=False,
            latitude=59, longitude=18, position_updated_at=None, position_age_seconds=None)


class Diverse(unittest.TestCase):
    def setUp(self):
        self.scope = load_api(root / "app/api.py")

    def cursor(self, user, rows=()):
        cursor = Cursor(user, rows)
        self.scope["get_connection"] = lambda: cursor
        return cursor

    def test_round_rule_distinguishes_never_taken_from_unknown_date(self):
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        condition = self.scope["ROUND_UNIQUE_SQL"]
        for zone, date, expected in ((None, None, 1), (10, "2026-12-01", 1),
                                     (10, "2026-12-06", 0), (10, "2026-12-10", 0),
                                     (10, None, 0)):
            row = db.execute(f"""
                SELECT COALESCE(({condition}), FALSE)
                FROM (SELECT ? AS zone_id, ? AS last_taken_at) history
                CROSS JOIN (SELECT '2026-12-06' AS started_at) round_info
            """, (zone, date)).fetchone()
            self.assertEqual(row, (expected,))

    def test_radar_default_response_is_unchanged_and_skips_global_nearest(self):
        cursor = self.cursor(USER)
        result = self.scope["radar"](None)
        self.assertNotIn("diverseZones", result)
        self.assertEqual(result["zones"], [])
        self.assertEqual(result["untakenZones"], [])
        self.assertEqual(len(cursor.calls), 1)
        self.assertNotIn("nearest", result)

    def test_radar_combines_scoped_categories_and_keeps_settings_independent(self):
        for shape in (None, {"type": "Polygon", "coordinates": [[[18, 59], [19, 59], [19, 60], [18, 59]]]}):
            cursor = self.cursor({**USER, "shape": shape},
                                 [{"category": "diverse", "id": 3, "is_untaken": False}])
            result = self.scope["radar"](None, includeDiverse=True)
            self.assertEqual(result["diverseZones"], [{"id": 3, "is_untaken": False}])
            self.assertEqual(result["untakenZones"], [])
            sql, params = cursor.calls[1]
            self.assertIn("JOIN zones z ON ST_DWithin", sql)
            self.assertIn("ST_Covers(u.area, z.location::geometry)", sql)
            self.assertIn("last_taken_at < round_info.started_at", sql)
            self.assertEqual((json.loads(params[0]) if params[0] else None, *params[1:]),
                             (shape, 7, self.scope["AUTO_RADIUS_M"] * 1.01, False))
            self.assertNotIn("nearest", result)

    def test_explore_bounds_only_and_existing_caps(self):
        cursor = self.cursor(USER)
        previous = self.scope["explore_map"](None, 59, 17, 61, 19)
        self.assertEqual(len(cursor.calls), 1)
        cursor = self.cursor(USER)
        result = self.scope["explore_map"](None, 59, 17, 61, 19, includeDiverse=True)
        sql, params = cursor.calls[1]
        self.assertIn("WHERE ST_Intersects(z.location, %s)", sql)
        self.assertIn("('diverse', zd.diverse)", sql)
        self.assertNotIn("ST_DWithin", sql)
        cap = self.scope["EXPLORE_ZONE_CATEGORY_CAP"]
        self.assertEqual(params[-1], cap + 1)
        self.assertEqual(result["maxFeatures"], previous["maxFeatures"] + cap)
        self.assertEqual(result["summary"]["diverse"], {"count": 0, "truncated": False})


if __name__ == "__main__":
    unittest.main()
