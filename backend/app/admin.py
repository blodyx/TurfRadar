from typing import Callable
from fastapi import HTTPException, Request
from app.auth_funnel import AUTH_FUNNEL_EVENTS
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
                cur.execute("""
                    SELECT
                        COUNT(*) AS users,
                        COUNT(*) FILTER (
                            WHERE radar_enabled = TRUE
                        ) AS radar_on_users,
                        COUNT(*) FILTER (
                            WHERE radar_enabled = TRUE
                              AND radar_mode = 'auto'
                        ) AS auto_users,
                        (
                            SELECT COUNT(DISTINCT user_id)
                            FROM push_subscriptions
                        ) AS push_users
                    FROM users
                """)
                system_counts = cur.fetchone()
                # Aggregate each one-to-many relationship separately to avoid
                # multiplying rows when several history sources exist for a user.
                cur.execute("""
                    WITH push_counts AS (
                        SELECT user_id, COUNT(*) AS push_subscriptions
                        FROM push_subscriptions GROUP BY user_id
                    ), player_history AS (
                        SELECT
                            user_id,
                            opponent_turf_id,
                            opponent_name_normalized AS normalized_name
                        FROM turfa_taken_players
                        UNION ALL
                        SELECT
                            user_id,
                            opponent_turf_id,
                            LOWER(
                                REGEXP_REPLACE(
                                    BTRIM(opponent_name),
                                    '[[:space:]]+',
                                    ' ',
                                    'g'
                                )
                            ) AS normalized_name
                        FROM user_taken_players
                        WHERE opponent_turf_id IS NOT NULL
                           OR NULLIF(BTRIM(opponent_name), '') IS NOT NULL
                    ), player_keys AS (
                        SELECT DISTINCT
                            user_id,
                            'id:' || opponent_turf_id::TEXT AS player_key
                        FROM player_history
                        WHERE opponent_turf_id IS NOT NULL
                        UNION
                        SELECT DISTINCT
                            names.user_id,
                            'name:' || names.normalized_name AS player_key
                        FROM player_history names
                        WHERE names.opponent_turf_id IS NULL
                          AND NULLIF(names.normalized_name, '') IS NOT NULL
                          AND NOT EXISTS (
                              SELECT 1
                              FROM player_history identified
                              WHERE identified.user_id = names.user_id
                                AND identified.opponent_turf_id IS NOT NULL
                                AND identified.normalized_name = names.normalized_name
                          )
                    ), player_counts AS (
                        SELECT user_id, COUNT(*) AS taken_players
                        FROM player_keys
                        GROUP BY user_id
                    ), assist_counts AS (
                        SELECT user_id, COUNT(*) AS assists
                        FROM user_assisted_players GROUP BY user_id
                    ), zone_counts AS (
                        SELECT user_id, COUNT(*) AS taken_zones
                        FROM user_taken_zones GROUP BY user_id
                    ), area_counts AS (
                        SELECT utz.user_id, COUNT(DISTINCT z.area_id) AS taken_areas
                        FROM user_taken_zones utz
                        JOIN zones z ON z.id = utz.zone_id
                        WHERE z.area_id IS NOT NULL
                        GROUP BY utz.user_id
                    ), region_counts AS (
                        SELECT user_id, COUNT(*) AS taken_regions
                        FROM user_taken_regions GROUP BY user_id
                    ), country_counts AS (
                        SELECT user_id, COUNT(*) AS taken_countries
                        FROM user_taken_countries GROUP BY user_id
                    ), session_activity AS (
                        SELECT user_id, MAX(last_seen_at) AS last_active_at
                        FROM user_sessions
                        GROUP BY user_id
                    )
                    SELECT
                        u.id,
                        u.turf_user_id,
                        u.turf_name,
                        u.radar_enabled,
                        u.radar_mode,
                        u.radius_m,
                        u.radar_unique_players,
                        u.radar_untaken_zones,
                        u.radar_assists,
                        CASE
                            WHEN u.position_updated_at IS NULL THEN NULL
                            ELSE EXTRACT(
                                EPOCH FROM (NOW() - u.position_updated_at)
                            )::INTEGER
                        END AS position_age_seconds,
                        COALESCE(pc.taken_players, 0) AS taken_players,
                        COALESCE(push.push_subscriptions, 0) AS push_subscriptions,
                        COALESCE(ac.assists, 0) AS assists,
                        COALESCE(zc.taken_zones, 0) AS taken_zones,
                        COALESCE(ar.taken_areas, 0) AS taken_areas,
                        COALESCE(rc.taken_regions, 0) AS taken_regions,
                        COALESCE(cc.taken_countries, 0) AS taken_countries,
                        sa.last_active_at,
                        CASE
                            WHEN sa.last_active_at IS NULL THEN NULL
                            ELSE EXTRACT(
                                EPOCH FROM (NOW() - sa.last_active_at)
                            )::INTEGER
                        END AS last_active_age_seconds
                    FROM users u
                    LEFT JOIN push_counts push ON push.user_id = u.id
                    LEFT JOIN player_counts pc ON pc.user_id = u.id
                    LEFT JOIN assist_counts ac ON ac.user_id = u.id
                    LEFT JOIN zone_counts zc ON zc.user_id = u.id
                    LEFT JOIN area_counts ar ON ar.user_id = u.id
                    LEFT JOIN region_counts rc ON rc.user_id = u.id
                    LEFT JOIN country_counts cc ON cc.user_id = u.id
                    LEFT JOIN session_activity sa ON sa.user_id = u.id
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
                    SELECT id, created_at, source, status_code,
                           http_method, http_path, error_type, message
                    FROM error_logs
                    WHERE created_at >= NOW() - INTERVAL '30 days'
                    ORDER BY created_at DESC, id DESC
                    LIMIT 20
                """)
                recent_errors = cur.fetchall()
                cur.execute("""
                    SELECT event_name, SUM(event_count)::BIGINT AS event_count
                    FROM auth_funnel_daily
                    WHERE event_date >= CURRENT_DATE - 29
                    GROUP BY event_name
                """)
                auth_funnel = {
                    event_name: 0
                    for event_name in AUTH_FUNNEL_EVENTS
                }
                for event in cur.fetchall():
                    auth_funnel[event["event_name"]] = event["event_count"]
                cur.execute("""
                    SELECT COUNT(*) AS zones,
                           COUNT(*) FILTER (WHERE current_owner_id IS NOT NULL) AS owned_zones,
                           COUNT(*) FILTER (WHERE is_ftt_candidate = TRUE) AS ftt_candidates,
                           MAX(date_last_taken)
                               FILTER (WHERE total_takeovers > 0)
                               AS latest_takeover_at,
                           CASE
                               WHEN MAX(date_last_taken)
                                   FILTER (WHERE total_takeovers > 0)
                                   IS NULL THEN NULL
                               ELSE GREATEST(
                                   0,
                                   EXTRACT(
                                       EPOCH FROM (
                                           NOW() - MAX(date_last_taken)
                                               FILTER (WHERE total_takeovers > 0)
                                       )
                                   )::INTEGER
                               )
                           END AS latest_takeover_age_seconds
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
            "errors": recent_errors,
            "authFunnel": auth_funnel,
            "system": system_counts,
            "radar": {
                "visibleUniquePlayers": visible_players["count"],
                "trackedFttZones": ftt_state["count"],
            },
        }
