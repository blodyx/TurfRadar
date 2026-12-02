import json
import os
import time
from collections import defaultdict

import psycopg
from pywebpush import WebPushException, webpush

from app.error_logging import record_error

VAPID_PRIVATE_KEY = "/run/secrets/vapid_private.pem"
VAPID_SUBJECT = "mailto:kapten@farstad.se"


def get_connection():
    return psycopg.connect(
        host=os.environ["POSTGRES_HOST"],
        dbname=os.environ["POSTGRES_DB"],
        user=os.environ["POSTGRES_USER"],
        password=os.environ["POSTGRES_PASSWORD"],
    )


def _subscriptions(cur, user_id):
    cur.execute(
        """
        SELECT id, endpoint, p256dh, auth
        FROM push_subscriptions
        WHERE user_id = %s
        ORDER BY updated_at DESC
        """,
        (user_id,),
    )
    return cur.fetchall()


def send_payload(cur, user_id, payload, log_prefix):
    subscriptions = _subscriptions(cur, user_id)
    if not subscriptions:
        print(f"  {log_prefix} skipped: no subscription for user {user_id}", flush=True)
        return False

    delivered = False
    for subscription_id, endpoint, p256dh, auth in subscriptions:
        try:
            webpush(
                subscription_info={
                    "endpoint": endpoint,
                    "keys": {"p256dh": p256dh, "auth": auth},
                },
                data=json.dumps(payload),
                vapid_private_key=VAPID_PRIVATE_KEY,
                vapid_claims={"sub": VAPID_SUBJECT},
            )
            delivered = True
        except WebPushException as exc:
            status_code = exc.response.status_code if exc.response is not None else None
            if status_code not in (404, 410):
                message = (
                    f"Push provider returned HTTP {status_code}"
                    if status_code is not None
                    else "Push delivery failed without an HTTP response"
                )
                record_error(
                    get_connection,
                    "radar-worker.push",
                    exc,
                    status_code=status_code,
                    message=message,
                )
            print(
                f"  {log_prefix} failed | subscription {subscription_id} | HTTP {status_code} | {exc}",
                flush=True,
            )
            if status_code in (404, 410):
                cur.execute("DELETE FROM push_subscriptions WHERE id = %s", (subscription_id,))

    return delivered


def distance_text(distance_m):
    return f"{distance_m / 1000:.1f} km" if distance_m >= 1000 else f"{distance_m} m"


def send_unique_batch(cur, user_id, new_players):
    nearest = min(new_players, key=lambda item: item["distance_m"])
    if len(new_players) == 1:
        title = "📡 Unik turfare i närheten"
        body = (
            f"{nearest['owner_name']} vid {nearest['zone_name']}, "
            f"{distance_text(nearest['distance_m'])} bort."
        )
    else:
        title = f"📡 {len(new_players)} unika turfare i närheten"
        body = (
            f"Närmast: {nearest['owner_name']} vid {nearest['zone_name']}, "
            f"{distance_text(nearest['distance_m'])} bort."
        )

    delivered = send_payload(
        cur,
        user_id,
        {"title": title, "body": body, "url": "/turfradar/"},
        "PUSH",
    )
    if delivered:
        print(f"  PUSH sent | {len(new_players)} unique players | nearest {nearest['owner_name']}", flush=True)
    return delivered


def send_ftt_batch(cur, user_id, new_ftt):
    nearest = min(new_ftt, key=lambda item: item["distance_m"])
    if len(new_ftt) == 1:
        title = "🏁 FTT i närheten"
        suffix = f" · {nearest['takeover_points']} TP" if nearest["takeover_points"] is not None else ""
        body = f"{nearest['zone_name']} · {distance_text(nearest['distance_m'])}{suffix}"
    else:
        title = f"🏁 {len(new_ftt)} FTT i närheten"
        body = f"Närmast: {nearest['zone_name']}, {distance_text(nearest['distance_m'])} bort."

    delivered = send_payload(
        cur,
        user_id,
        {"title": title, "body": body, "url": "/turfradar/"},
        "FTT PUSH",
    )
    if delivered:
        print(f"  FTT PUSH sent | {len(new_ftt)} zones | nearest {nearest['zone_name']}", flush=True)
    return delivered


def send_untaken_zone_batch(cur, user_id, new_zones):
    nearest = min(new_zones, key=lambda item: item["distance_m"])
    if len(new_zones) == 1:
        title = "📍 Otagen zon i närheten"
        body = f"{nearest['zone_name']} · {distance_text(nearest['distance_m'])}"
    else:
        title = f"📍 {len(new_zones)} otagna zoner i närheten"
        body = f"Närmast: {nearest['zone_name']}, {distance_text(nearest['distance_m'])} bort."

    delivered = send_payload(
        cur,
        user_id,
        {"title": title, "body": body, "url": "/turfradar/"},
        "ZONE PUSH",
    )
    if delivered:
        print(f"  ZONE PUSH sent | {len(new_zones)} zones | nearest {nearest['zone_name']}", flush=True)
    return delivered


def _assist_distance_text(distance_m):
    if distance_m < 1000:
        return f"{distance_m} m"
    return f"{distance_m / 1000:.1f}".replace(".", ",") + " km"


def send_assist_batch(cur, user_id, candidates):
    nearest = candidates[0]
    if len(candidates) == 1:
        title = "Ny assistmöjlighet"
        body = (
            f"{nearest['candidate_name']} finns "
            f"{_assist_distance_text(nearest['distance_m'])} bort "
            "och saknas i din assisthistorik."
        )
    else:
        title = f"{len(candidates)} assistmöjligheter i närheten"
        names = [candidate["candidate_name"] for candidate in candidates[:3]]
        if len(names) == 2:
            name_text = " och ".join(names)
        else:
            name_text = ", ".join(names[:-1]) + f" och {names[-1]}"
        body = name_text

    delivered = send_payload(
        cur,
        user_id,
        {"title": title, "body": body, "url": "/turfradar/"},
        "ASSIST PUSH",
    )
    if delivered:
        print(
            f"  ASSIST PUSH sent | {len(candidates)} candidates | "
            f"nearest {nearest['candidate_name']}",
            flush=True,
        )
    return delivered


def scan_assist_candidates(
    cur,
    user_id,
    radar_assists,
    push_enabled=True,
    push_assists=True,
):
    if not radar_assists:
        cur.execute(
            """
            UPDATE radar_assist_state
            SET currently_visible = FALSE
            WHERE user_id = %s
              AND currently_visible = TRUE
            """,
            (user_id,),
        )
        return 0

    cur.execute(
        """
        SELECT
            vp.turf_user_id,
            vp.turf_name,
            ROUND(
                ST_Distance(vp.location, u.location)
            )::INTEGER AS distance_m
        FROM visible_players vp
        JOIN users u
            ON u.id = %s
        WHERE
            u.location IS NOT NULL
            AND u.radar_enabled = TRUE
            AND u.radar_assists = TRUE
            AND vp.turf_user_id <> u.turf_user_id
            AND vp.last_seen_at >= NOW() - INTERVAL '90 seconds'
            AND ST_DWithin(vp.location, u.location, u.radius_m)
            AND NOT EXISTS (
                SELECT 1
                FROM user_assisted_players uap
                WHERE uap.user_id = u.id
                  AND uap.other_turf_id = vp.turf_user_id
            )
        ORDER BY distance_m
        LIMIT 50
        """,
        (user_id,),
    )
    assist_candidates = cur.fetchall()
    visible_assist_ids = [candidate[0] for candidate in assist_candidates]

    if visible_assist_ids:
        cur.execute(
            """
            UPDATE radar_assist_state
            SET currently_visible = FALSE
            WHERE user_id = %s
              AND currently_visible = TRUE
              AND NOT (candidate_turf_id = ANY(%s))
            """,
            (user_id, visible_assist_ids),
        )
    else:
        cur.execute(
            """
            UPDATE radar_assist_state
            SET currently_visible = FALSE
            WHERE user_id = %s
              AND currently_visible = TRUE
            """,
            (user_id,),
        )

    new_assist_candidates = []
    for candidate_turf_id, candidate_name, distance_m in assist_candidates:
        cur.execute(
            """
            SELECT currently_visible, notified_at
            FROM radar_assist_state
            WHERE user_id = %s
              AND candidate_turf_id = %s
            """,
            (user_id, candidate_turf_id),
        )
        state = cur.fetchone()
        was_visible = bool(state and state[0])
        notified_at = state[1] if state else None

        cur.execute(
            """
            INSERT INTO radar_assist_state (
                user_id,
                candidate_turf_id,
                candidate_name,
                currently_visible,
                first_seen_at,
                last_seen_at
            )
            VALUES (%s, %s, %s, TRUE, NOW(), NOW())
            ON CONFLICT (user_id, candidate_turf_id)
            DO UPDATE SET
                candidate_name = EXCLUDED.candidate_name,
                currently_visible = TRUE,
                last_seen_at = NOW()
            """,
            (user_id, candidate_turf_id, candidate_name),
        )

        eligible = not was_visible or notified_at is None
        if eligible and notified_at is not None:
            cur.execute(
                "SELECT NOW() - %s >= INTERVAL '30 minutes'",
                (notified_at,),
            )
            eligible = cur.fetchone()[0]

        if eligible:
            new_assist_candidates.append(
                {
                    "candidate_turf_id": candidate_turf_id,
                    "candidate_name": candidate_name,
                    "distance_m": distance_m,
                }
            )

    if (
        push_enabled
        and push_assists
        and new_assist_candidates
        and send_assist_batch(cur, user_id, new_assist_candidates)
    ):
        candidate_ids = [
            item["candidate_turf_id"]
            for item in new_assist_candidates
        ]
        cur.execute(
            """
            UPDATE radar_assist_state
            SET notified_at = NOW()
            WHERE user_id = %s
              AND candidate_turf_id = ANY(%s)
            """,
            (user_id, candidate_ids),
        )
        return 1

    return 0


def scan_user(cur, user):
    (
        user_id,
        turf_user_id,
        turf_name,
        radius_m,
        radar_mode,
        push_unique_players,
        push_ftt,
        push_untaken_zones,
        radar_assists,
        push_enabled,
        push_assists,
    ) = user

    cur.execute(
        """
        UPDATE turfa_taken_players ttp
        SET opponent_turf_id = matches.owner_id
        FROM (
            SELECT DISTINCT
                LOWER(z.current_owner_name) AS owner_name_normalized,
                z.current_owner_id AS owner_id
            FROM zones z
            WHERE z.current_owner_id IS NOT NULL
              AND z.current_owner_name IS NOT NULL
        ) matches
        WHERE ttp.user_id = %s
          AND ttp.opponent_turf_id IS NULL
          AND ttp.opponent_name_normalized = matches.owner_name_normalized
        """,
        (user_id,),
    )

    cur.execute(
        """
        SELECT
            z.id,
            z.name,
            z.current_owner_id,
            z.current_owner_name,
            ROUND(ST_Distance(z.location, u.location))::INTEGER AS distance_m
        FROM zones z
        JOIN users u ON u.id = %s
        LEFT JOIN user_taken_players utp
            ON utp.user_id = u.id
            AND utp.opponent_turf_id = z.current_owner_id
        LEFT JOIN turfa_taken_players ttp
            ON ttp.user_id = u.id
            AND (
                ttp.opponent_turf_id = z.current_owner_id
                OR (
                    ttp.opponent_turf_id IS NULL
                    AND ttp.opponent_name_normalized = LOWER(z.current_owner_name)
                )
            )
        WHERE u.location IS NOT NULL
          AND z.current_owner_id IS NOT NULL
          AND z.current_owner_id <> u.turf_user_id
          AND utp.opponent_turf_id IS NULL
          AND ttp.id IS NULL
          AND (
              (
              u.radar_mode <> 'auto'
              OR u.previous_location IS NULL
              OR u.previous_position_updated_at IS NULL
              OR EXTRACT(EPOCH FROM (u.position_updated_at - u.previous_position_updated_at)) <= 0
              OR (
                  ST_Distance(u.previous_location, u.location)
                  / EXTRACT(EPOCH FROM (u.position_updated_at - u.previous_position_updated_at))
              ) < 6.944
          ) AND ST_DWithin(z.location, u.location, u.radius_m)
          OR (
              u.radar_mode = 'auto'
              AND u.previous_location IS NOT NULL
              AND u.previous_position_updated_at IS NOT NULL
              AND EXTRACT(EPOCH FROM (u.position_updated_at - u.previous_position_updated_at)) > 0
              AND (
                  ST_Distance(u.previous_location, u.location)
                  / EXTRACT(EPOCH FROM (u.position_updated_at - u.previous_position_updated_at))
              ) >= 6.944
              AND ST_DWithin(z.location, u.location, 20000)
              AND ABS(
                  ATAN2(
                      SIN(ST_Azimuth(u.previous_location, u.location) - ST_Azimuth(u.location, z.location)),
                      COS(ST_Azimuth(u.previous_location, u.location) - ST_Azimuth(u.location, z.location))
                  )
              ) <= RADIANS(15)
          )
          )
        ORDER BY distance_m
        """,
        (user_id,),
    )
    zones = cur.fetchall()

    players = defaultdict(list)
    for zone_id, zone_name, owner_id, owner_name, distance_m in zones:
        players[owner_id].append({
            "zone_id": zone_id,
            "zone_name": zone_name,
            "owner_name": owner_name,
            "distance_m": distance_m,
        })

    visible_ids = list(players.keys())
    if visible_ids:
        cur.execute(
            """
            UPDATE radar_player_state
            SET currently_visible = FALSE
            WHERE user_id = %s
              AND currently_visible = TRUE
              AND NOT (opponent_turf_id = ANY(%s))
            """,
            (user_id, visible_ids),
        )
    else:
        cur.execute(
            """
            UPDATE radar_player_state
            SET currently_visible = FALSE
            WHERE user_id = %s AND currently_visible = TRUE
            """,
            (user_id,),
        )

    new_players = []
    for opponent_turf_id, player_zones in players.items():
        nearest = min(player_zones, key=lambda z: z["distance_m"])
        owner_name = nearest["owner_name"] or str(opponent_turf_id)
        cur.execute(
            """
            SELECT currently_visible, notified_at
            FROM radar_player_state
            WHERE user_id = %s AND opponent_turf_id = %s
            """,
            (user_id, opponent_turf_id),
        )
        state = cur.fetchone()
        was_visible = bool(state and state[0])
        notified_at = state[1] if state else None

        cur.execute(
            """
            INSERT INTO radar_player_state (
                user_id, opponent_turf_id, opponent_name,
                currently_visible, first_seen_at, last_seen_at
            )
            VALUES (%s, %s, %s, TRUE, NOW(), NOW())
            ON CONFLICT (user_id, opponent_turf_id)
            DO UPDATE SET
                opponent_name = EXCLUDED.opponent_name,
                currently_visible = TRUE,
                last_seen_at = NOW()
            """,
            (user_id, opponent_turf_id, owner_name),
        )

        eligible = not was_visible or notified_at is None
        if eligible and notified_at is not None:
            cur.execute("SELECT NOW() - %s >= INTERVAL '30 minutes'", (notified_at,))
            eligible = cur.fetchone()[0]
        if eligible:
            new_players.append({
                "opponent_turf_id": opponent_turf_id,
                "owner_name": owner_name,
                "zone_name": nearest["zone_name"],
                "distance_m": nearest["distance_m"],
            })

    unique_notification_sent = 0
    if push_enabled and push_unique_players and new_players and send_unique_batch(cur, user_id, new_players):
        ids = [item["opponent_turf_id"] for item in new_players]
        cur.execute(
            """
            UPDATE radar_player_state
            SET notified_at = NOW()
            WHERE user_id = %s
              AND opponent_turf_id = ANY(%s)
            """,
            (user_id, ids),
        )
        unique_notification_sent = 1

    cur.execute(
        """
        SELECT
            z.id,
            z.name,
            z.takeover_points,
            z.points_per_hour,
            ROUND(ST_Distance(z.location, u.location))::INTEGER AS distance_m
        FROM zones z
        JOIN users u ON u.id = %s
        WHERE z.is_ftt_candidate = TRUE
          AND u.location IS NOT NULL
          AND (
              (
              u.radar_mode <> 'auto'
              OR u.previous_location IS NULL
              OR u.previous_position_updated_at IS NULL
              OR EXTRACT(EPOCH FROM (u.position_updated_at - u.previous_position_updated_at)) <= 0
              OR (
                  ST_Distance(u.previous_location, u.location)
                  / EXTRACT(EPOCH FROM (u.position_updated_at - u.previous_position_updated_at))
              ) < 6.944
          ) AND ST_DWithin(z.location, u.location, u.radius_m)
          OR (
              u.radar_mode = 'auto'
              AND u.previous_location IS NOT NULL
              AND u.previous_position_updated_at IS NOT NULL
              AND EXTRACT(EPOCH FROM (u.position_updated_at - u.previous_position_updated_at)) > 0
              AND (
                  ST_Distance(u.previous_location, u.location)
                  / EXTRACT(EPOCH FROM (u.position_updated_at - u.previous_position_updated_at))
              ) >= 6.944
              AND ST_DWithin(z.location, u.location, 20000)
              AND ABS(
                  ATAN2(
                      SIN(ST_Azimuth(u.previous_location, u.location) - ST_Azimuth(u.location, z.location)),
                      COS(ST_Azimuth(u.previous_location, u.location) - ST_Azimuth(u.location, z.location))
                  )
              ) <= RADIANS(15)
          )
          )
        ORDER BY distance_m
        """,
        (user_id,),
    )
    ftt_zones = cur.fetchall()

    new_ftt = []
    for zone_id, zone_name, takeover_points, points_per_hour, distance_m in ftt_zones:
        cur.execute(
            """
            SELECT notified_at
            FROM radar_ftt_state
            WHERE user_id = %s AND zone_id = %s
            """,
            (user_id, zone_id),
        )
        state = cur.fetchone()
        cur.execute(
            """
            INSERT INTO radar_ftt_state (user_id, zone_id, first_seen_at, last_seen_at)
            VALUES (%s, %s, NOW(), NOW())
            ON CONFLICT (user_id, zone_id)
            DO UPDATE SET last_seen_at = NOW()
            """,
            (user_id, zone_id),
        )
        if state is None or state[0] is None:
            new_ftt.append({
                "zone_id": zone_id,
                "zone_name": zone_name,
                "takeover_points": takeover_points,
                "points_per_hour": points_per_hour,
                "distance_m": distance_m,
            })

    ftt_notification_sent = 0
    if (
        push_enabled
        and push_ftt
        and new_ftt
        and send_ftt_batch(cur, user_id, new_ftt)
    ):
        ids = [item["zone_id"] for item in new_ftt]
        cur.execute(
            """
            UPDATE radar_ftt_state
            SET notified_at = NOW()
            WHERE user_id = %s
              AND zone_id = ANY(%s)
            """,
            (user_id, ids),
        )
        ftt_notification_sent = 1

    new_zone_notifications = []
    if push_untaken_zones:
        cur.execute(
            """
            SELECT
                z.id,
                z.name,
                ROUND(ST_Distance(z.location, u.location))::INTEGER AS distance_m
            FROM zones z
            JOIN users u ON u.id = %s
            WHERE
                u.location IS NOT NULL
                AND NOT EXISTS (
                    SELECT 1
                    FROM user_taken_zones utz
                    WHERE utz.user_id = u.id
                      AND utz.zone_id = z.id
                )
                AND (
                    (
                        (
                            u.radar_mode <> 'auto'
                            OR u.previous_location IS NULL
                            OR u.previous_position_updated_at IS NULL
                            OR EXTRACT(EPOCH FROM (u.position_updated_at - u.previous_position_updated_at)) <= 0
                            OR (
                                ST_Distance(u.previous_location, u.location)
                                / EXTRACT(EPOCH FROM (u.position_updated_at - u.previous_position_updated_at))
                            ) < 6.944
                        )
                        AND ST_DWithin(z.location, u.location, u.radius_m)
                    )
                    OR (
                        u.radar_mode = 'auto'
                        AND u.previous_location IS NOT NULL
                        AND u.previous_position_updated_at IS NOT NULL
                        AND EXTRACT(EPOCH FROM (u.position_updated_at - u.previous_position_updated_at)) > 0
                        AND (
                            ST_Distance(u.previous_location, u.location)
                            / EXTRACT(EPOCH FROM (u.position_updated_at - u.previous_position_updated_at))
                        ) >= 6.944
                        AND ST_DWithin(z.location, u.location, 20000)
                        AND ABS(
                            ATAN2(
                                SIN(ST_Azimuth(u.previous_location, u.location) - ST_Azimuth(u.location, z.location)),
                                COS(ST_Azimuth(u.previous_location, u.location) - ST_Azimuth(u.location, z.location))
                            )
                        ) <= RADIANS(15)
                    )
                )
            ORDER BY distance_m
            LIMIT 50
            """,
            (user_id,),
        )
        untaken_zones = cur.fetchall()
        visible_zone_ids = [zone[0] for zone in untaken_zones]

        if visible_zone_ids:
            cur.execute(
                """
                UPDATE radar_untaken_zone_state
                SET currently_visible = FALSE
                WHERE user_id = %s
                  AND currently_visible = TRUE
                  AND NOT (zone_id = ANY(%s))
                """,
                (user_id, visible_zone_ids),
            )
        else:
            cur.execute(
                """
                UPDATE radar_untaken_zone_state
                SET currently_visible = FALSE
                WHERE user_id = %s AND currently_visible = TRUE
                """,
                (user_id,),
            )

        for zone_id, zone_name, distance_m in untaken_zones:
            cur.execute(
                """
                SELECT currently_visible, notified_at
                FROM radar_untaken_zone_state
                WHERE user_id = %s AND zone_id = %s
                """,
                (user_id, zone_id),
            )
            state = cur.fetchone()
            was_visible = bool(state and state[0])
            notified_at = state[1] if state else None

            cur.execute(
                """
                INSERT INTO radar_untaken_zone_state (
                    user_id, zone_id, currently_visible, first_seen_at, last_seen_at
                )
                VALUES (%s, %s, TRUE, NOW(), NOW())
                ON CONFLICT (user_id, zone_id)
                DO UPDATE SET
                    currently_visible = TRUE,
                    last_seen_at = NOW()
                """,
                (user_id, zone_id),
            )

            eligible = state is None or notified_at is None
            if not eligible and not was_visible:
                cur.execute(
                    "SELECT NOW() - %s >= INTERVAL '30 minutes'",
                    (notified_at,),
                )
                eligible = cur.fetchone()[0]

            if eligible:
                new_zone_notifications.append({
                    "zone_id": zone_id,
                    "zone_name": zone_name,
                    "distance_m": distance_m,
                })
    else:
        cur.execute(
            """
            UPDATE radar_untaken_zone_state
            SET currently_visible = FALSE
            WHERE user_id = %s AND currently_visible = TRUE
            """,
            (user_id,),
        )

    zone_notification_sent = 0
    if (
        push_enabled
        and push_untaken_zones
        and new_zone_notifications
        and send_untaken_zone_batch(cur, user_id, new_zone_notifications)
    ):
        ids = [item["zone_id"] for item in new_zone_notifications]
        cur.execute(
            """
            UPDATE radar_untaken_zone_state
            SET notified_at = NOW()
            WHERE user_id = %s
              AND zone_id = ANY(%s)
            """,
            (user_id, ids),
        )
        zone_notification_sent = 1

    assist_notification_sent = scan_assist_candidates(
        cur,
        user_id,
        radar_assists,
        push_enabled,
        push_assists,
    )

    print(
        f"Radar {turf_name}: {len(zones)} unique-player zones, "
        f"{len(players)} unique players, {len(ftt_zones)} FTT candidates, "
        f"{unique_notification_sent} unique push, {ftt_notification_sent} FTT push, "
        f"{zone_notification_sent} zone push, "
        f"{assist_notification_sent} assist push",
        flush=True,
    )

    for opponent_turf_id, player_zones in players.items():
        nearest = min(player_zones, key=lambda z: z["distance_m"])
        print(
            f"  UNIQUE | {nearest['distance_m']:4d} m | {nearest['zone_name']} | "
            f"{nearest['owner_name']} ({opponent_turf_id}) | {len(player_zones)} zones",
            flush=True,
        )

    for zone_id, zone_name, takeover_points, points_per_hour, distance_m in ftt_zones:
        print(
            f"  FTT | {distance_m:4d} m | {zone_name} | "
            f"{takeover_points or '-'} TP | {points_per_hour or '-'} PPH | zone {zone_id}",
            flush=True,
        )


def main():
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE radar_assist_state ras
                SET currently_visible = FALSE
                FROM users u
                WHERE ras.user_id = u.id
                  AND ras.currently_visible = TRUE
                  AND (
                      u.radar_enabled = FALSE
                      OR u.radar_assists = FALSE
                  )
                """
            )
            cur.execute(
                """
                SELECT
                    id,
                    turf_user_id,
                    turf_name,
                    radius_m,
                    radar_mode,
                    push_unique_players,
                    push_ftt,
                    push_untaken_zones,
                    radar_assists,
                    push_enabled,
                    push_assists
                FROM users
                WHERE radar_enabled = TRUE
                """
            )
            for user in cur.fetchall():
                scan_user(cur, user)


if __name__ == "__main__":
    while True:
        try:
            main()
        except Exception as exc:
            record_error(get_connection, "radar-worker", exc)
        time.sleep(30)

