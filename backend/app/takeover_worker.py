from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
import json
import os
import time

import httpx
import psycopg

from app.error_logging import record_error


FEED_URL = "https://api.turfgame.com/v6/feeds/takeover+zone"
BACKOFF_MAX_SECONDS = 300


def positive_seconds(name, default):
    seconds = int(os.getenv(name) or default)
    if seconds < 1:
        raise ValueError(f"{name} must be a positive number of seconds")
    return seconds


POLL_INTERVAL_SECONDS = positive_seconds("TAKEOVER_POLL_INTERVAL_SECONDS", 5)
CURSOR_OVERLAP_SECONDS = positive_seconds("TAKEOVER_CURSOR_OVERLAP_SECONDS", 1)


def get_connection():
    return psycopg.connect(
        host=os.environ["POSTGRES_HOST"],
        dbname=os.environ["POSTGRES_DB"],
        user=os.environ["POSTGRES_USER"],
        password=os.environ["POSTGRES_PASSWORD"],
    )


def upsert_zone(cur, event):
    zone = event["zone"]
    event_type = event.get("type")
    owner = zone.get("currentOwner") or event.get("currentOwner")
    region = zone.get("region") or {}
    area = region.get("area") or {}
    zone_type = zone.get("type") or {}
    longitude = zone["longitude"]
    latitude = zone["latitude"]
    total_takeovers = zone.get("totalTakeovers")

    if event_type == "takeover" and (total_takeovers is None or total_takeovers <= 0):
        total_takeovers = 1

    is_ftt_candidate = total_takeovers == 0

    cur.execute(
        """
        INSERT INTO zones (
            id,
            name,
            latitude,
            longitude,
            location,
            current_owner_id,
            current_owner_name,
            region_id,
            region_name,
            area_id,
            area_name,
            country,
            zone_type_id,
            zone_type_name,
            points_per_hour,
            takeover_points,
            total_takeovers,
            date_created,
            date_last_taken,
            is_ftt_candidate,
            updated_at
        )
        VALUES (
            %(id)s,
            %(name)s,
            %(latitude)s,
            %(longitude)s,
            ST_SetSRID(
                ST_MakePoint(%(longitude)s, %(latitude)s),
                4326
            )::geography,
            %(owner_id)s,
            %(owner_name)s,
            %(region_id)s,
            %(region_name)s,
            %(area_id)s,
            %(area_name)s,
            %(country)s,
            %(zone_type_id)s,
            %(zone_type_name)s,
            %(points_per_hour)s,
            %(takeover_points)s,
            %(total_takeovers)s,
            %(date_created)s,
            %(date_last_taken)s,
            %(is_ftt_candidate)s,
            NOW()
        )
        ON CONFLICT (id)
        DO UPDATE SET
            name = EXCLUDED.name,
            latitude = EXCLUDED.latitude,
            longitude = EXCLUDED.longitude,
            location = EXCLUDED.location,
            current_owner_id = EXCLUDED.current_owner_id,
            current_owner_name = EXCLUDED.current_owner_name,
            region_id = EXCLUDED.region_id,
            region_name = EXCLUDED.region_name,
            area_id = EXCLUDED.area_id,
            area_name = EXCLUDED.area_name,
            country = EXCLUDED.country,
            zone_type_id = EXCLUDED.zone_type_id,
            zone_type_name = EXCLUDED.zone_type_name,
            points_per_hour = EXCLUDED.points_per_hour,
            takeover_points = EXCLUDED.takeover_points,
            total_takeovers = EXCLUDED.total_takeovers,
            date_created = EXCLUDED.date_created,
            date_last_taken = EXCLUDED.date_last_taken,
            is_ftt_candidate = EXCLUDED.is_ftt_candidate,
            updated_at = NOW()
        WHERE NOT %(zone_created_event)s
           OR zones.date_last_taken IS NULL
           OR zones.date_last_taken < %(event_time)s
        """,
        {
            "id": zone["id"],
            "name": zone["name"],
            "latitude": latitude,
            "longitude": longitude,
            "owner_id": owner.get("id") if owner else None,
            "owner_name": owner.get("name") if owner else None,
            "region_id": region.get("id"),
            "region_name": region.get("name"),
            "area_id": area.get("id"),
            "area_name": area.get("name"),
            "country": region.get("country"),
            "zone_type_id": zone_type.get("id"),
            "zone_type_name": zone_type.get("name"),
            "points_per_hour": zone.get("pointsPerHour"),
            "takeover_points": zone.get("takeoverPoints"),
            "total_takeovers": total_takeovers,
            "date_created": zone.get("dateCreated"),
            "date_last_taken": (
                parse_event_time(event) if event_type == "takeover"
                else zone.get("dateLastTaken")
            ),
            "is_ftt_candidate": is_ftt_candidate,
            "zone_created_event": event_type == "zone",
            "event_time": parse_event_time(event),
        },
    )


def record_recent_player_take(cur, event):
    if not isinstance(event, dict) or event.get("type") != "takeover":
        return

    zone = event.get("zone")
    if not isinstance(zone, dict):
        return
    current_owner = zone.get("currentOwner") or event.get("currentOwner")
    if not isinstance(current_owner, dict):
        return

    try:
        turf_user_id = int(current_owner["id"])
        zone_id = int(zone["id"])
        taken_at = datetime.fromisoformat(event["time"])
    except (KeyError, TypeError, ValueError):
        return
    if turf_user_id <= 0 or zone_id <= 0:
        return

    cur.execute(
        """
        INSERT INTO player_recent_takes (
            turf_user_id,
            latest_zone_id,
            latest_taken_at
        )
        VALUES (%s, %s, %s)
        ON CONFLICT (turf_user_id)
        DO UPDATE SET
            previous_zone_id = CASE
                WHEN (EXCLUDED.latest_taken_at, EXCLUDED.latest_zone_id)
                    > (player_recent_takes.latest_taken_at, player_recent_takes.latest_zone_id)
                THEN player_recent_takes.latest_zone_id
                WHEN (EXCLUDED.latest_taken_at, EXCLUDED.latest_zone_id)
                    < (player_recent_takes.latest_taken_at, player_recent_takes.latest_zone_id)
                 AND (
                    player_recent_takes.previous_taken_at IS NULL
                    OR (EXCLUDED.latest_taken_at, EXCLUDED.latest_zone_id)
                    > (player_recent_takes.previous_taken_at, player_recent_takes.previous_zone_id)
                 )
                THEN EXCLUDED.latest_zone_id
                ELSE player_recent_takes.previous_zone_id
            END,
            previous_taken_at = CASE
                WHEN (EXCLUDED.latest_taken_at, EXCLUDED.latest_zone_id)
                    > (player_recent_takes.latest_taken_at, player_recent_takes.latest_zone_id)
                THEN player_recent_takes.latest_taken_at
                WHEN (EXCLUDED.latest_taken_at, EXCLUDED.latest_zone_id)
                    < (player_recent_takes.latest_taken_at, player_recent_takes.latest_zone_id)
                 AND (
                    player_recent_takes.previous_taken_at IS NULL
                    OR (EXCLUDED.latest_taken_at, EXCLUDED.latest_zone_id)
                    > (player_recent_takes.previous_taken_at, player_recent_takes.previous_zone_id)
                 )
                THEN EXCLUDED.latest_taken_at
                ELSE player_recent_takes.previous_taken_at
            END,
            latest_zone_id = CASE
                WHEN (EXCLUDED.latest_taken_at, EXCLUDED.latest_zone_id)
                    > (player_recent_takes.latest_taken_at, player_recent_takes.latest_zone_id)
                THEN EXCLUDED.latest_zone_id
                ELSE player_recent_takes.latest_zone_id
            END,
            latest_taken_at = GREATEST(
                player_recent_takes.latest_taken_at,
                EXCLUDED.latest_taken_at
            )
        WHERE (EXCLUDED.latest_taken_at, EXCLUDED.latest_zone_id)
                > (player_recent_takes.latest_taken_at, player_recent_takes.latest_zone_id)
           OR (
                (EXCLUDED.latest_taken_at, EXCLUDED.latest_zone_id)
                    < (player_recent_takes.latest_taken_at, player_recent_takes.latest_zone_id)
                AND (
                    player_recent_takes.previous_taken_at IS NULL
                    OR (EXCLUDED.latest_taken_at, EXCLUDED.latest_zone_id)
                        > (player_recent_takes.previous_taken_at, player_recent_takes.previous_zone_id)
                )
           )
        """,
        (turf_user_id, zone_id, taken_at),
    )


def record_taken_player(cur, event):
    if event.get("type") != "takeover":
        return

    zone = event["zone"]
    current_owner = (
        zone.get("currentOwner")
        or event.get("currentOwner")
    )
    previous_owner = zone.get("previousOwner")

    if not current_owner or not previous_owner:
        return

    if current_owner["id"] == previous_owner["id"]:
        return

    cur.execute(
        """
        SELECT id
        FROM users
        WHERE turf_user_id = %s
        """,
        (current_owner["id"],),
    )
    user = cur.fetchone()

    if not user:
        return

    user_id = user[0]

    cur.execute(
        """
        INSERT INTO user_taken_players (
            user_id,
            opponent_turf_id,
            opponent_name,
            first_observed_at,
            last_observed_at,
            observed_take_count
        )
        VALUES (
            %s,
            %s,
            %s,
            %s,
            %s,
            1
        )
        ON CONFLICT (
            user_id,
            opponent_turf_id
        )
        DO UPDATE SET
            opponent_name = EXCLUDED.opponent_name,
            last_observed_at = EXCLUDED.last_observed_at,
            observed_take_count =
                user_taken_players.observed_take_count + 1
        """,
        (
            user_id,
            previous_owner["id"],
            previous_owner["name"],
            event["time"],
            event["time"],
        ),
    )


def record_taken_geography(cur, event):
    """Record live zone/region/country history for registered takers."""
    if event.get("type") != "takeover":
        return

    zone = event["zone"]
    current_owner = zone.get("currentOwner") or event.get("currentOwner")
    if not current_owner:
        return

    cur.execute(
        "SELECT id FROM users WHERE turf_user_id = %s",
        (current_owner["id"],),
    )
    user = cur.fetchone()
    if not user:
        return

    user_id = user[0]
    zone_id = zone["id"]
    event_time = parse_event_time(event)
    region = zone.get("region") or {}
    region_id = region.get("id")
    region_name = region.get("name")
    country = region.get("country")
    if isinstance(country, str):
        country = country.strip() or None
    if country is None and isinstance(region_name, str):
        country = region_name.strip() or None

    cur.execute(
        """
        INSERT INTO user_taken_zones (
            user_id, zone_id, first_taken_at, last_taken_at,
            observed_take_count, source
        )
        VALUES (%s, %s, %s, %s, 1, 'observed')
        ON CONFLICT (user_id, zone_id)
        DO UPDATE SET
            first_taken_at = COALESCE(
                user_taken_zones.first_taken_at,
                EXCLUDED.first_taken_at
            ),
            last_taken_at = EXCLUDED.last_taken_at,
            observed_take_count = user_taken_zones.observed_take_count + 1,
            source = CASE
                WHEN user_taken_zones.source = 'manual' THEN 'manual'
                WHEN user_taken_zones.source = 'imported' THEN 'imported'
                ELSE 'observed'
            END
        WHERE user_taken_zones.last_taken_at IS NULL
           OR user_taken_zones.last_taken_at < EXCLUDED.last_taken_at
        """,
        (user_id, zone_id, event_time, event_time),
    )

    if region_id is not None:
        cur.execute(
            """
            INSERT INTO user_taken_regions (
                user_id, region_id, region_name, first_taken_at,
                last_taken_at, observed_take_count, source
            )
            VALUES (%s, %s, %s, %s, %s, 1, 'observed')
            ON CONFLICT (user_id, region_id)
            DO UPDATE SET
                region_name = COALESCE(EXCLUDED.region_name, user_taken_regions.region_name),
                first_taken_at = COALESCE(
                    user_taken_regions.first_taken_at,
                    EXCLUDED.first_taken_at
                ),
                last_taken_at = EXCLUDED.last_taken_at,
                observed_take_count = user_taken_regions.observed_take_count + 1
            """,
            (user_id, region_id, region_name, event_time, event_time),
        )

    if country:
        cur.execute(
            """
            INSERT INTO user_taken_countries (
                user_id, country, first_taken_at, last_taken_at,
                observed_take_count, source
            )
            VALUES (%s, %s, %s, %s, 1, 'observed')
            ON CONFLICT (user_id, country)
            DO UPDATE SET
                first_taken_at = COALESCE(
                    user_taken_countries.first_taken_at,
                    EXCLUDED.first_taken_at
                ),
                last_taken_at = EXCLUDED.last_taken_at,
                observed_take_count = user_taken_countries.observed_take_count + 1
            """,
            (user_id, country, event_time, event_time),
        )


def record_assists(cur, event):
    if not isinstance(event, dict) or event.get("type") != "takeover":
        return

    assists = event.get("assists")
    if not isinstance(assists, list) or not assists:
        return

    zone = event.get("zone")
    if not isinstance(zone, dict):
        return

    current_owner = zone.get("currentOwner")
    if not isinstance(current_owner, dict) or not current_owner:
        current_owner = event.get("currentOwner")
    if not isinstance(current_owner, dict):
        return

    try:
        zone_id = int(zone.get("id"))
        assisted_turfer_id = int(current_owner.get("id"))
        assisted_at = datetime.fromisoformat(event.get("time"))
    except (TypeError, ValueError):
        return

    if zone_id <= 0 or assisted_turfer_id <= 0:
        return

    cur.execute(
        "SELECT id FROM zones WHERE id = %s",
        (zone_id,),
    )
    if not cur.fetchone():
        return

    assistant_ids = set()
    for assist in assists:
        if not isinstance(assist, dict):
            continue
        try:
            assistant_id = int(assist.get("id"))
        except (TypeError, ValueError):
            continue
        if assistant_id > 0 and assistant_id != assisted_turfer_id:
            assistant_ids.add(assistant_id)

    if not assistant_ids:
        return

    cur.execute(
        """
        SELECT id
        FROM users
        WHERE turf_user_id = ANY(%s)
        """,
        (sorted(assistant_ids),),
    )

    assisted_turfer_name = current_owner.get("name")
    if not isinstance(assisted_turfer_name, str) or not assisted_turfer_name.strip():
        assisted_turfer_name = None

    for user in cur.fetchall():
        cur.execute(
            """
            INSERT INTO user_assists (
                user_id,
                zone_id,
                assisted_turfer_id,
                assisted_turfer_name,
                assisted_at,
                source
            )
            VALUES (%s, %s, %s, %s, %s, 'observed')
            ON CONFLICT (
                user_id,
                zone_id,
                assisted_turfer_id,
                assisted_at
            )
            DO NOTHING
            RETURNING id
            """,
            (
                user[0],
                zone_id,
                assisted_turfer_id,
                assisted_turfer_name,
                assisted_at,
            ),
        )
        new_event = cur.fetchone() is not None

        cur.execute(
            """
            INSERT INTO user_assisted_players (
                user_id,
                other_turf_id,
                other_turf_name,
                first_assist_at,
                last_assist_at,
                assist_count,
                source
            )
            VALUES (%s, %s, %s, %s, %s, %s, 'observed')
            ON CONFLICT (user_id, other_turf_id)
            DO UPDATE SET
                other_turf_name = COALESCE(
                    EXCLUDED.other_turf_name,
                    user_assisted_players.other_turf_name
                ),
                first_assist_at = CASE
                    WHEN EXCLUDED.assist_count > 0
                    THEN LEAST(
                        COALESCE(
                            user_assisted_players.first_assist_at,
                            EXCLUDED.first_assist_at
                        ),
                        EXCLUDED.first_assist_at
                    )
                    ELSE user_assisted_players.first_assist_at
                END,
                last_assist_at = CASE
                    WHEN EXCLUDED.assist_count > 0
                    THEN GREATEST(
                        COALESCE(
                            user_assisted_players.last_assist_at,
                            EXCLUDED.last_assist_at
                        ),
                        EXCLUDED.last_assist_at
                    )
                    ELSE user_assisted_players.last_assist_at
                END,
                assist_count = user_assisted_players.assist_count
                    + EXCLUDED.assist_count,
                source = CASE
                    WHEN user_assisted_players.source = 'manual'
                    THEN 'manual'
                    ELSE 'observed'
                END,
                updated_at = NOW()
            """,
            (
                user[0],
                assisted_turfer_id,
                assisted_turfer_name,
                assisted_at,
                assisted_at,
                1 if new_event else 0,
            ),
        )


def get_state(cur, key, *, lock=False):
    cur.execute(
        "SELECT value FROM system_state WHERE key = %s"
        + (" FOR UPDATE" if lock else ""),
        (key,),
    )
    row = cur.fetchone()
    return row[0] if row else None


def save_state(cur, key, value, *, insert_only=False):
    cur.execute(
        """
        INSERT INTO system_state (key, value, updated_at)
        VALUES (%s, %s, NOW())
        ON CONFLICT (key) DO
        """
        + (" NOTHING" if insert_only else
           " UPDATE SET value = EXCLUDED.value, updated_at = NOW()"),
        (key, value),
    )
    if insert_only and cur.rowcount != 1:
        raise RuntimeError("Takeover cursor was initialized by another worker")


CURSOR_KEY = "last_takeover_time"
# Only the identities at the current cursor, never a history of events.
BOUNDARY_KEY = "last_takeover_time_events"


def parse_timestamp(value):
    timestamp = datetime.fromisoformat(value)
    if timestamp.tzinfo is None:
        raise ValueError("Turf feed timestamp must include a timezone")
    return timestamp.astimezone(timezone.utc)


def parse_event_time(event):
    return parse_timestamp(event["time"])


def boundary_event_key(event):
    zone = event["zone"]
    owner = zone.get("currentOwner") or event.get("currentOwner") or {}
    # A zone cannot have another takeover by the same owner without a
    # takeover by another player in between. Later times are new keys.
    return (event["type"], int(zone["id"]),
            int(owner.get("id") or 0) if event["type"] == "takeover" else 0)


def already_applied_at_legacy_cursor(cur, key, event_time):
    event_type, zone_id, owner_id = key
    if event_type == "zone":
        cur.execute(
            "SELECT 1 FROM zones WHERE id = %s AND date_created = %s",
            (zone_id, event_time),
        )
    else:
        cur.execute(
            """
            SELECT 1 FROM zones
            WHERE id = %s AND current_owner_id = %s AND date_last_taken = %s
            UNION ALL
            SELECT 1 FROM user_taken_zones AS take
            JOIN users ON users.id = take.user_id
            WHERE take.zone_id = %s AND users.turf_user_id = %s
              AND take.last_taken_at = %s
            LIMIT 1
            """,
            (zone_id, owner_id, event_time, zone_id, owner_id, event_time),
        )
    return cur.fetchone() is not None


def main():
    with get_connection() as conn:
        with conn.cursor() as cur:
            cursor_value = get_state(cur, CURSOR_KEY)
            last_time = parse_timestamp(cursor_value) if cursor_value else None
            params = {}

            if last_time:
                # The API is exclusive and uses whole seconds. Ask for
                # the previous second to include the cursor's second.
                after_time = last_time.replace(microsecond=0) - timedelta(
                    seconds=CURSOR_OVERLAP_SECONDS)
                params["afterDate"] = after_time.strftime(
                    "%Y-%m-%dT%H:%M:%S+0000"
                )

            response = httpx.get(
                FEED_URL,
                params=params,
                timeout=30.0,
            )
            response.raise_for_status()
            events = response.json()
            if not isinstance(events, list):
                raise ValueError("Turf feed did not return an event list")

            takeover_events = 0
            zone_events = 0
            ignored_events = 0
            newest_time = last_time
            boundary = set()
            boundary_changed = False
            legacy_cursor = last_time is not None
            if last_time and events:
                marker = get_state(cur, BOUNDARY_KEY)
                if marker:
                    marker_cursor, keys = json.loads(marker)
                    if marker_cursor == cursor_value:
                        legacy_cursor = False
                        boundary = {tuple(key) for key in keys}

            # Oldest first, and create zones before handling a takeover
            # at the same time. Reverse the feed for other timestamp ties.
            ordered_events = sorted(
                ((parse_event_time(event), event.get("type") != "zone", event)
                 for event in reversed(events)
                 if event.get("type") in ("takeover", "zone")),
                key=lambda item: item[:2],
            )
            ignored_events += len(events) - len(ordered_events)
            for event_time, is_takeover, event in ordered_events:
                if last_time and event_time < last_time:
                    ignored_events += 1
                    continue

                key = boundary_event_key(event)
                if event_time == newest_time and key in boundary:
                    ignored_events += 1
                    continue
                if legacy_cursor and event_time == last_time:
                    if already_applied_at_legacy_cursor(cur, key, event_time):
                        boundary.add(key)
                        boundary_changed = True
                        ignored_events += 1
                        continue

                upsert_zone(cur, event)

                if is_takeover:
                    takeover_events += 1
                    record_recent_player_take(cur, event)
                    record_taken_player(cur, event)
                    record_taken_geography(cur, event)
                    record_assists(cur, event)
                else:
                    zone_events += 1

                if newest_time is None or event_time > newest_time:
                    newest_time = event_time
                    boundary.clear()
                boundary.add(key)
                boundary_changed = True

            if boundary_changed:
                # The round worker may reset the cursor during a fetch.
                # Lock after the zone writes, in the round worker's order.
                if get_state(cur, CURSOR_KEY, lock=True) != cursor_value:
                    raise RuntimeError("Takeover cursor changed during polling")
                if newest_time != last_time:
                    value = newest_time.isoformat()
                    save_state(cur, CURSOR_KEY, value, insert_only=cursor_value is None)
                else:
                    value = cursor_value
                save_state(cur, BOUNDARY_KEY, json.dumps([value, sorted(boundary)]))

    print(
        f"Feed: {takeover_events} takeover, "
        f"{zone_events} zone, "
        f"{ignored_events} ignored events "
        f"after {params.get('afterDate', 'initial feed')}",
        flush=True,
    )


def retry_after_seconds(response):
    value = response.headers.get("Retry-After", "").strip()
    if value.isascii() and value.isdecimal():
        return int(value)
    if value:
        try:
            retry_at = parsedate_to_datetime(value)
            return max(0, (retry_at - datetime.now(timezone.utc)).total_seconds())
        except (ValueError, TypeError, OverflowError):
            pass
    return 0


def run_forever():
    failures = 0
    while True:
        try:
            main()
        except Exception as exc:
            failures = min(failures + 1, 10)
            response = exc.response if isinstance(exc, httpx.HTTPStatusError) else None
            status = response.status_code if response is not None else None
            base = max(POLL_INTERVAL_SECONDS, 30) if status == 429 else POLL_INTERVAL_SECONDS
            delay = min(max(BACKOFF_MAX_SECONDS, base), base * 2 ** failures)
            if status == 429:
                delay = max(delay, retry_after_seconds(response))
            record_error(get_connection, "takeover-worker", exc, status_code=status)
        else:
            failures = 0
            delay = POLL_INTERVAL_SECONDS

        time.sleep(delay)


if __name__ == "__main__":
    run_forever()
