from typing import Callable
from fastapi import HTTPException, Request
ADMIN_TURF_USER_IDS = {28449}
def register_admin_routes(app, get_connection: Callable, get_current_user: Callable):
    def require_admin(request: Request):
        current_user = get_current_user(request)
        if current_user["turf_user_id"] not in ADMIN_TURF_USER_IDS:
            raise HTTPException(status_code=403, detail="Admin access required")
        return current_user
    @app.get("/api/admin/status")
    def admin_status(request: Request):
        require_admin(request)
        with get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute("""
                    SELECT pg_database_size(current_database()) AS database_bytes,
                           pg_size_pretty(pg_database_size(current_database())) AS database_size
                """)
                database = cur.fetchone()
                cur.execute("""
                    SELECT relname AS table_name, n_live_tup AS estimated_rows,
                           pg_total_relation_size(relid) AS total_bytes,
                           pg_size_pretty(pg_total_relation_size(relid)) AS total_size
                    FROM pg_stat_user_tables
                    ORDER BY pg_total_relation_size(relid) DESC
                """)
                tables = cur.fetchall()
                # Aggregate each one-to-many relationship separately to avoid
                # multiplying rows when several history sources exist for a user.
                cur.execute("""
                    WITH push_counts AS (
                        SELECT user_id, COUNT(*) AS push_subscriptions
                        FROM push_subscriptions GROUP BY user_id
                    ), player_counts AS (
                        SELECT user_id, COUNT(*) AS imported_players,
                               MAX(imported_at) AS history_imported_at
                        FROM turfa_taken_players GROUP BY user_id
                    ), assist_counts AS (
                        SELECT user_id, COUNT(*) AS assists
                        FROM user_assists GROUP BY user_id
                    ), zone_counts AS (
                        SELECT user_id, COUNT(*) AS taken_zones
                        FROM user_taken_zones GROUP BY user_id
                    ), region_counts AS (
                        SELECT user_id, COUNT(*) AS taken_regions
                        FROM user_taken_regions GROUP BY user_id
                    ), country_counts AS (
                        SELECT user_id, COUNT(*) AS taken_countries
                        FROM user_taken_countries GROUP BY user_id
                    )
                    SELECT u.id, u.turf_user_id, u.turf_name, u.radar_enabled,
                           u.radar_mode, u.radius_m, u.position_updated_at,
                           CASE WHEN u.position_updated_at IS NULL THEN NULL
                                ELSE EXTRACT(EPOCH FROM (NOW() - u.position_updated_at))::INTEGER
                           END AS position_age_seconds,
                           COALESCE(pc.push_subscriptions, 0) AS push_subscriptions,
                           COALESCE(pl.imported_players, 0) AS imported_players,
                           pl.history_imported_at,
                           COALESCE(ac.assists, 0) AS assists,
                           COALESCE(zc.taken_zones, 0) AS taken_zones,
                           COALESCE(rc.taken_regions, 0) AS taken_regions,
                           COALESCE(cc.taken_countries, 0) AS taken_countries
                    FROM users u
                    LEFT JOIN push_counts pc ON pc.user_id = u.id
                    LEFT JOIN player_counts pl ON pl.user_id = u.id
                    LEFT JOIN assist_counts ac ON ac.user_id = u.id
                    LEFT JOIN zone_counts zc ON zc.user_id = u.id
                    LEFT JOIN region_counts rc ON rc.user_id = u.id
                    LEFT JOIN country_counts cc ON cc.user_id = u.id
                    ORDER BY u.turf_name
                """)
                users = cur.fetchall()
                cur.execute("""
                    SELECT key, value, updated_at,
                           EXTRACT(EPOCH FROM (NOW() - updated_at))::INTEGER AS age_seconds
                    FROM system_state ORDER BY key
                """)
                worker_state = cur.fetchall()
                cur.execute("""
                    SELECT COUNT(*) AS zones,
                           COUNT(*) FILTER (WHERE current_owner_id IS NOT NULL) AS owned_zones,
                           COUNT(*) FILTER (WHERE is_ftt_candidate = TRUE) AS ftt_candidates
                    FROM zones
                """)
                zones = cur.fetchone()
                cur.execute("SELECT COUNT(*) AS count FROM radar_player_state WHERE currently_visible = TRUE")
                visible_players = cur.fetchone()
                cur.execute("SELECT COUNT(*) AS count FROM radar_ftt_state")
                ftt_state = cur.fetchone()
        return {
            "database": database, "tables": tables, "users": users,
            "systemState": worker_state, "zones": zones,
            "radar": {
                "visibleUniquePlayers": visible_players["count"],
                "trackedFttZones": ftt_state["count"],
            },
        }
