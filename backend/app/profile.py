"""On-demand, session-scoped profile history. No schema or worker changes."""

from fastapi import HTTPException, Request, Response


PAGE_SIZE = 50

# Same identity rule as admin: stable Turf IDs first; unresolved names count
# separately only when no identified history row has that normalized name.
# Never add imported and observed take counts: their periods can overlap.
PLAYER_HISTORY_CTE = """
    WITH player_history AS (
        SELECT opponent_turf_id, opponent_name,
               opponent_name_normalized AS normalized_name, 'imported' AS source
        FROM turfa_taken_players
        WHERE user_id = %(user_id)s
        UNION ALL
        SELECT opponent_turf_id, opponent_name,
               LOWER(REGEXP_REPLACE(BTRIM(opponent_name),
                     '[[:space:]]+', ' ', 'g')) AS normalized_name,
               'observed' AS source
        FROM user_taken_players
        WHERE user_id = %(user_id)s
    ), keyed_players AS (
        SELECT 'id:' || opponent_turf_id::TEXT AS id, opponent_name, source
        FROM player_history
        WHERE opponent_turf_id IS NOT NULL
        UNION ALL
        SELECT 'name:' || names.normalized_name, names.opponent_name, names.source
        FROM player_history names
        WHERE names.opponent_turf_id IS NULL
          AND NULLIF(names.normalized_name, '') IS NOT NULL
          AND NOT EXISTS (
              SELECT 1 FROM player_history identified
              WHERE identified.opponent_turf_id IS NOT NULL
                AND identified.normalized_name = names.normalized_name
          )
    ), players AS (
        SELECT id, COALESCE(MAX(opponent_name), id) AS name,
               STRING_AGG(DISTINCT source, ', ' ORDER BY source) AS source
        FROM keyed_players
        GROUP BY id
    )
"""

HISTORY_QUERIES = {
    "zones": """
        SELECT z.id, z.name, h.source,
               h.first_taken_at AS first_seen, h.last_taken_at AS last_seen
        FROM user_taken_zones h JOIN zones z ON z.id = h.zone_id
        WHERE h.user_id = %(user_id)s
        ORDER BY LOWER(z.name), z.id
    """,
    "areas": """
        SELECT z.area_id AS id, MAX(z.area_name) AS name,
               'derived' AS source
        FROM user_taken_zones h JOIN zones z ON z.id = h.zone_id
        WHERE h.user_id = %(user_id)s AND z.area_id IS NOT NULL
        GROUP BY z.area_id
        ORDER BY LOWER(MAX(z.area_name)) NULLS LAST, z.area_id
    """,
    "regions": """
        SELECT region_id AS id, COALESCE(region_name, region_id::TEXT) AS name,
               source, first_taken_at AS first_seen, last_taken_at AS last_seen
        FROM user_taken_regions WHERE user_id = %(user_id)s
        ORDER BY LOWER(COALESCE(region_name, region_id::TEXT)), region_id
    """,
    "countries": """
        SELECT country AS id, country AS name, source,
               first_taken_at AS first_seen, last_taken_at AS last_seen
        FROM user_taken_countries WHERE user_id = %(user_id)s
        ORDER BY LOWER(country), country
    """,
    "assists": """
        SELECT other_turf_id AS id,
               COALESCE(other_turf_name, other_turf_id::TEXT) AS name,
               source, first_assist_at AS first_seen, last_assist_at AS last_seen
        FROM user_assisted_players WHERE user_id = %(user_id)s
        ORDER BY LOWER(COALESCE(other_turf_name, other_turf_id::TEXT)), other_turf_id
    """,
    "players": PLAYER_HISTORY_CTE + """
        SELECT id, name, source FROM players ORDER BY LOWER(name), id
    """,
}

SUMMARY_QUERY = PLAYER_HISTORY_CTE + """
    SELECT
        (SELECT COUNT(*) FROM user_taken_zones
         WHERE user_id = %(user_id)s) AS zones,
        (SELECT COUNT(DISTINCT z.area_id) FROM user_taken_zones h
         JOIN zones z ON z.id = h.zone_id
         WHERE h.user_id = %(user_id)s) AS areas,
        (SELECT COUNT(*) FROM user_taken_regions
         WHERE user_id = %(user_id)s) AS regions,
        (SELECT COUNT(*) FROM user_taken_countries
         WHERE user_id = %(user_id)s) AS countries,
        (SELECT COUNT(*) FROM user_assisted_players
         WHERE user_id = %(user_id)s) AS assists,
        (SELECT COUNT(*) FROM players) AS players
"""


def register_profile_routes(app, get_connection, get_current_user, load_nearest):
    @app.get("/api/profile")
    def profile(request: Request, response: Response):
        user = get_current_user(request)
        response.headers["Cache-Control"] = "no-store"
        with get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(SUMMARY_QUERY, {"user_id": user["user_id"]})
                counts = cur.fetchone()
        return {
            "user": {
                "turfUserId": user["turf_user_id"],
                "name": user["turf_name"],
            },
            "counts": counts,
            "pageSize": PAGE_SIZE,
        }

    @app.get("/api/profile/history/{category}")
    def history(category: str, request: Request, response: Response, offset: int = 0):
        user = get_current_user(request)
        response.headers["Cache-Control"] = "no-store"
        if category not in HISTORY_QUERIES:
            raise HTTPException(status_code=404, detail="Unknown history category")
        if offset < 0 or offset > 2147483647:
            raise HTTPException(status_code=400, detail="Invalid history offset")
        # Only a server-owned, allowlisted query is interpolated.
        query = HISTORY_QUERIES[category] + " LIMIT %(limit)s OFFSET %(offset)s"
        with get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(query, {
                    "user_id": user["user_id"],
                    "limit": PAGE_SIZE + 1,
                    "offset": offset,
                })
                rows = cur.fetchall()
        return {
            "items": rows[:PAGE_SIZE],
            "nextOffset": offset + PAGE_SIZE if len(rows) > PAGE_SIZE else None,
        }

    @app.get("/api/profile/nearest")
    def nearest(request: Request, response: Response):
        response.headers["Cache-Control"] = "no-store"
        # The existing radar reader authenticates, checks the position and
        # performs the unchanged global KNN queries, but skips local categories.
        data = load_nearest(request)
        return {"user": data["user"], "nearest": data["nearest"]}
