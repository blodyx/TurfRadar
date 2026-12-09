"""Optional real PostgreSQL integration test. Uses only per-connection TEMP tables."""
import os
import unittest

from app.profile import HISTORY_QUERIES, SUMMARY_QUERY


@unittest.skipUnless(os.environ.get("TURFRADAR_TEST_DSN"), "No disposable PostgreSQL DSN")
class ProfileSQLTests(unittest.TestCase):
    def test_summary_lists_identity_deduplication_and_user_isolation(self):
        import psycopg
        from psycopg.rows import dict_row

        with psycopg.connect(os.environ["TURFRADAR_TEST_DSN"], row_factory=dict_row) as conn:
            with conn.cursor() as cur:
                # TEMP tables shadow real tables and disappear on disconnect.
                cur.execute("""
                    CREATE TEMP TABLE zones (
                        id BIGINT, name TEXT, area_id BIGINT, area_name TEXT);
                    CREATE TEMP TABLE user_taken_zones (
                        user_id BIGINT, zone_id BIGINT, source TEXT,
                        first_taken_at TIMESTAMPTZ, last_taken_at TIMESTAMPTZ);
                    CREATE TEMP TABLE user_taken_regions (
                        user_id BIGINT, region_id BIGINT, region_name TEXT,
                        source TEXT, first_taken_at TIMESTAMPTZ, last_taken_at TIMESTAMPTZ);
                    CREATE TEMP TABLE user_taken_countries (
                        user_id BIGINT, country TEXT, source TEXT,
                        first_taken_at TIMESTAMPTZ, last_taken_at TIMESTAMPTZ);
                    CREATE TEMP TABLE user_assisted_players (
                        user_id BIGINT, other_turf_id BIGINT, other_turf_name TEXT,
                        source TEXT, first_assist_at TIMESTAMPTZ, last_assist_at TIMESTAMPTZ);
                    CREATE TEMP TABLE turfa_taken_players (
                        user_id BIGINT, opponent_turf_id BIGINT, opponent_name TEXT,
                        opponent_name_normalized TEXT);
                    CREATE TEMP TABLE user_taken_players (
                        user_id BIGINT, opponent_turf_id BIGINT, opponent_name TEXT);
                    INSERT INTO zones VALUES
                        (1, 'Alpha', 10, 'Area'), (2, 'Beta', 10, 'Area'),
                        (3, 'Other user zone', 20, 'Other area');
                    INSERT INTO user_taken_zones VALUES
                        (7, 1, 'imported', NULL, NULL),
                        (7, 2, 'observed', NOW(), NOW()),
                        (8, 3, 'observed', NOW(), NOW());
                    INSERT INTO user_taken_regions VALUES
                        (7, 1, 'Region', 'imported', NULL, NULL),
                        (8, 2, 'Other region', 'observed', NOW(), NOW());
                    INSERT INTO user_taken_countries VALUES
                        (7, 'SE', 'imported', NULL, NULL),
                        (8, 'NO', 'observed', NOW(), NOW());
                    INSERT INTO user_assisted_players VALUES
                        (7, 20, 'Assistant', 'observed', NOW(), NOW()),
                        (8, 21, 'Other assistant', 'observed', NOW(), NOW());
                    INSERT INTO turfa_taken_players VALUES
                        (7, 100, 'Known', 'known'),
                        (7, NULL, 'Unresolved', 'unresolved'),
                        (7, NULL, 'KNOWN', 'known'),
                        (8, 999, 'Other', 'other');
                    INSERT INTO user_taken_players VALUES
                        (7, 100, 'Known'), (7, 101, 'New'), (8, 999, 'Other');
                """)
                cur.execute(SUMMARY_QUERY, {"user_id": 7})
                self.assertEqual(cur.fetchone(), {
                    "zones": 2, "areas": 1, "regions": 1,
                    "countries": 1, "assists": 1, "players": 3,
                })
                expected = {
                    "zones": 2, "areas": 1, "regions": 1,
                    "countries": 1, "assists": 1, "players": 3,
                }
                for category, query in HISTORY_QUERIES.items():
                    cur.execute(query + " LIMIT %(limit)s OFFSET %(offset)s",
                                {"user_id": 7, "limit": 51, "offset": 0})
                    rows = cur.fetchall()
                    self.assertEqual(len(rows), expected[category])
                    self.assertFalse(any("Other" in row["name"] for row in rows))
                cur.execute(SUMMARY_QUERY, {"user_id": 12345})
                self.assertEqual(set(cur.fetchone().values()), {0})


if __name__ == "__main__":
    unittest.main()
