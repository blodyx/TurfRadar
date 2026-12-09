from typing import Callable, Literal

from fastapi import HTTPException, Request, Response

from app.auth_funnel import AUTH_FUNNEL_EVENTS

ADMIN_TURF_USER_IDS = {28449}

ACTIVITY_SQL = """
    SELECT COUNT(*) AS users,
           COUNT(*) FILTER (WHERE EXISTS (
               SELECT 1 FROM user_sessions s
               WHERE s.user_id = u.id AND s.last_seen_at >= NOW() - INTERVAL '168 hours'
           )) AS active_7d,
           COUNT(*) FILTER (WHERE EXISTS (
               SELECT 1 FROM turfa_taken_players t WHERE t.user_id = u.id
           )) AS imported_ut,
           COUNT(*) FILTER (WHERE EXISTS (
               SELECT 1 FROM user_taken_zones z
               WHERE z.user_id = u.id AND z.source = 'imported'
           )) AS imported_zones,
           COUNT(*) FILTER (WHERE EXISTS (
               SELECT 1 FROM user_assisted_players a
               WHERE a.user_id = u.id AND a.source = 'manual'
           )) AS imported_assists
    FROM users u
"""

PLAYERS_SQL = """
    WITH player_history AS (
        SELECT user_id, opponent_turf_id, opponent_name_normalized AS normalized_name
        FROM turfa_taken_players
        UNION ALL
        SELECT user_id, opponent_turf_id,
               LOWER(REGEXP_REPLACE(BTRIM(opponent_name), '[[:space:]]+', ' ', 'g'))
        FROM user_taken_players
    ), player_keys AS (
        SELECT user_id, 'id:' || opponent_turf_id::TEXT AS player_key
        FROM player_history WHERE opponent_turf_id IS NOT NULL
        UNION
        SELECT names.user_id, 'name:' || names.normalized_name
        FROM player_history names
        WHERE names.opponent_turf_id IS NULL
          AND NULLIF(names.normalized_name, '') IS NOT NULL
          AND NOT EXISTS (
            SELECT 1 FROM player_history identified
            WHERE identified.user_id = names.user_id
              AND identified.opponent_turf_id IS NOT NULL
              AND identified.normalized_name = names.normalized_name
          )
    ), player_counts AS (
        SELECT user_id, COUNT(*) AS taken_players FROM player_keys GROUP BY user_id
    ), zone_counts AS (
        SELECT h.user_id, COUNT(*) AS taken_zones, COUNT(DISTINCT z.area_id) AS taken_areas,
               BOOL_OR(h.source = 'imported') AS imported_zones
        FROM user_taken_zones h LEFT JOIN zones z ON z.id = h.zone_id
        GROUP BY h.user_id
    ), assist_counts AS (
        SELECT user_id, COUNT(*) AS assists, BOOL_OR(source = 'manual') AS imported_assists
        FROM user_assisted_players GROUP BY user_id
    ), region_counts AS (
        SELECT user_id, COUNT(*) AS taken_regions FROM user_taken_regions GROUP BY user_id
    ), country_counts AS (
        SELECT user_id, COUNT(*) AS taken_countries FROM user_taken_countries GROUP BY user_id
    ), push_counts AS (
        SELECT user_id, COUNT(*) AS push_subscriptions FROM push_subscriptions GROUP BY user_id
    ), session_activity AS (
        SELECT user_id, MAX(last_seen_at) AS last_active_at FROM user_sessions GROUP BY user_id
    )
    SELECT u.id, u.turf_user_id, u.turf_name, u.radar_enabled, u.radar_mode, u.radius_m,
           u.radar_unique_players, u.radar_untaken_zones, u.radar_assists,
           EXTRACT(EPOCH FROM (NOW() - u.position_updated_at))::INTEGER AS position_age_seconds,
           COALESCE(pc.taken_players, 0) AS taken_players,
           COALESCE(zc.taken_zones, 0) AS taken_zones,
           COALESCE(zc.taken_areas, 0) AS taken_areas,
           COALESCE(rc.taken_regions, 0) AS taken_regions,
           COALESCE(cc.taken_countries, 0) AS taken_countries,
           COALESCE(ac.assists, 0) AS assists,
           COALESCE(push.push_subscriptions, 0) AS push_subscriptions,
           EXISTS (SELECT 1 FROM turfa_taken_players t WHERE t.user_id = u.id) AS imported_ut,
           COALESCE(zc.imported_zones, FALSE) AS imported_zones,
           COALESCE(ac.imported_assists, FALSE) AS imported_assists,
           sa.last_active_at,
           EXTRACT(EPOCH FROM (NOW() - sa.last_active_at))::INTEGER AS last_active_age_seconds
    FROM users u
    LEFT JOIN player_counts pc ON pc.user_id = u.id
    LEFT JOIN zone_counts zc ON zc.user_id = u.id
    LEFT JOIN assist_counts ac ON ac.user_id = u.id
    LEFT JOIN region_counts rc ON rc.user_id = u.id
    LEFT JOIN country_counts cc ON cc.user_id = u.id
    LEFT JOIN push_counts push ON push.user_id = u.id
    LEFT JOIN session_activity sa ON sa.user_id = u.id
    ORDER BY u.turf_name
"""


def fetch_overview(cur):
    cur.execute("""
        SELECT pg_database_size(current_database()) AS database_bytes,
               pg_size_pretty(pg_database_size(current_database())) AS database_size
    """)
    database = cur.fetchone()
    cur.execute("""
        SELECT relname AS table_name, n_live_tup AS estimated_rows,
               pg_total_relation_size(relid) AS total_bytes,
               pg_size_pretty(pg_total_relation_size(relid)) AS total_size
        FROM pg_stat_user_tables ORDER BY total_bytes DESC
    """)
    tables = cur.fetchall()
    cur.execute("""
        SELECT COUNT(*) AS users,
               COUNT(*) FILTER (WHERE radar_enabled) AS radar_on_users,
               COUNT(*) FILTER (WHERE radar_enabled AND radar_mode = 'auto') AS auto_users,
               (SELECT COUNT(DISTINCT user_id) FROM push_subscriptions) AS push_users
        FROM users
    """)
    system = cur.fetchone()
    cur.execute(ACTIVITY_SQL)
    activity = cur.fetchone()
    cur.execute("""
        SELECT key, value, updated_at,
               EXTRACT(EPOCH FROM (NOW() - updated_at))::INTEGER AS age_seconds
        FROM system_state ORDER BY key
    """)
    system_state = cur.fetchall()
    cur.execute("""
        SELECT id, created_at, source, status_code, http_method, http_path, error_type, message
        FROM error_logs WHERE created_at >= NOW() - INTERVAL '30 days'
        ORDER BY created_at DESC, id DESC LIMIT 20
    """)
    errors = cur.fetchall()
    cur.execute("""
        SELECT event_name, SUM(event_count)::BIGINT AS event_count
        FROM auth_funnel_daily WHERE event_date >= CURRENT_DATE - 29 GROUP BY event_name
    """)
    funnel = dict.fromkeys(AUTH_FUNNEL_EVENTS, 0)
    funnel.update((row['event_name'], row['event_count']) for row in cur.fetchall())
    cur.execute("""
        SELECT zones, owned_zones, ftt_candidates, latest_takeover_at,
               CASE WHEN latest_takeover_at IS NOT NULL THEN GREATEST(
                   0, EXTRACT(EPOCH FROM (NOW() - latest_takeover_at))::INTEGER
               ) END AS latest_takeover_age_seconds
        FROM (
            SELECT COUNT(*) AS zones,
                   COUNT(*) FILTER (WHERE current_owner_id IS NOT NULL) AS owned_zones,
                   COUNT(*) FILTER (WHERE is_ftt_candidate) AS ftt_candidates,
                   MAX(date_last_taken) FILTER (WHERE total_takeovers > 0) AS latest_takeover_at
            FROM zones
        ) totals
    """)
    zones = cur.fetchone()
    cur.execute("""
        SELECT (SELECT COUNT(*) FROM radar_player_state WHERE currently_visible) AS ut,
               (SELECT COUNT(*) FROM radar_ftt_state) AS ftt
    """)
    radar = cur.fetchone()
    return {
        'database': database, 'tables': tables, 'system': system, 'activity': activity,
        'systemState': system_state, 'errors': errors, 'authFunnel': funnel, 'zones': zones,
        'radar': {'visibleUniquePlayers': radar['ut'], 'trackedFttZones': radar['ftt']},
    }


def register_admin_routes(app, get_connection: Callable, get_current_user: Callable):
    @app.get('/api/admin/status')
    def admin_status(request: Request, response: Response,
                     view: Literal['all', 'overview', 'players'] = 'all'):
        user = get_current_user(request)
        if user['turf_user_id'] not in ADMIN_TURF_USER_IDS:
            raise HTTPException(status_code=403, detail='Admin access required')
        response.headers['Cache-Control'] = 'no-store'
        with get_connection() as conn:
            with conn.cursor() as cur:
                data = fetch_overview(cur) if view != 'players' else {}
                if view != 'overview':
                    cur.execute(PLAYERS_SQL)
                    data['users'] = cur.fetchall()
        return data
