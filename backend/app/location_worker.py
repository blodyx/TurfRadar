import os
import time

import httpx
import psycopg

from app.error_logging import record_error


LOCATION_URL = "https://api.turfgame.com/v6/users/location"


def get_connection():
    return psycopg.connect(
        host=os.environ["POSTGRES_HOST"],
        dbname=os.environ["POSTGRES_DB"],
        user=os.environ["POSTGRES_USER"],
        password=os.environ["POSTGRES_PASSWORD"],
    )


def main():
    response = httpx.get(
        LOCATION_URL,
        timeout=30.0,
    )
    response.raise_for_status()

    locations = response.json()
    if not isinstance(locations, list):
        raise RuntimeError("Turf location feed returned an invalid player list")

    visible_players = []
    for player in locations:
        if not isinstance(player, dict):
            continue
        try:
            turf_user_id = int(player.get("id"))
            latitude = float(player.get("latitude"))
            longitude = float(player.get("longitude"))
        except (TypeError, ValueError):
            continue

        turf_name = player.get("name")
        if (
            turf_user_id <= 0
            or not -90 <= latitude <= 90
            or not -180 <= longitude <= 180
        ):
            continue

        visible_players.append(
            {
                "id": turf_user_id,
                "name": (
                    " ".join(turf_name.strip().split())
                    if isinstance(turf_name, str) and turf_name.strip()
                    else str(turf_user_id)
                ),
                "latitude": latitude,
                "longitude": longitude,
            }
        )

    by_id = {
        player["id"]: player
        for player in visible_players
    }

    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.executemany(
                """
                INSERT INTO visible_players (
                    turf_user_id,
                    turf_name,
                    latitude,
                    longitude,
                    location,
                    last_seen_at
                )
                VALUES (
                    %s,
                    %s,
                    %s,
                    %s,
                    ST_SetSRID(
                        ST_MakePoint(%s, %s),
                        4326
                    )::geography,
                    NOW()
                )
                ON CONFLICT (turf_user_id)
                DO UPDATE SET
                    turf_name = EXCLUDED.turf_name,
                    latitude = EXCLUDED.latitude,
                    longitude = EXCLUDED.longitude,
                    location = EXCLUDED.location,
                    last_seen_at = NOW()
                """,
                [
                    (
                        player["id"],
                        player["name"],
                        player["latitude"],
                        player["longitude"],
                        player["longitude"],
                        player["latitude"],
                    )
                    for player in visible_players
                ],
            )
            cur.execute(
                """
                DELETE FROM visible_players
                WHERE last_seen_at < NOW() - INTERVAL '90 seconds'
                """
            )

            cur.execute(
                """
                SELECT turf_user_id
                FROM users
                """
            )

            watched_users = [
                row[0]
                for row in cur.fetchall()
            ]

            updated = 0

            for turf_user_id in watched_users:
                player = by_id.get(turf_user_id)

                if not player:
                    continue

                latitude = player["latitude"]
                longitude = player["longitude"]

                cur.execute(
                    """
                    UPDATE users
                    SET
                        previous_latitude = CASE
                            WHEN latitude IS NOT NULL
                             AND longitude IS NOT NULL
                             AND (latitude IS DISTINCT FROM %s OR longitude IS DISTINCT FROM %s)
                            THEN latitude ELSE previous_latitude END,
                        previous_longitude = CASE
                            WHEN latitude IS NOT NULL
                             AND longitude IS NOT NULL
                             AND (latitude IS DISTINCT FROM %s OR longitude IS DISTINCT FROM %s)
                            THEN longitude ELSE previous_longitude END,
                        previous_location = CASE
                            WHEN location IS NOT NULL
                             AND (latitude IS DISTINCT FROM %s OR longitude IS DISTINCT FROM %s)
                            THEN location ELSE previous_location END,
                        previous_position_updated_at = CASE
                            WHEN position_updated_at IS NOT NULL
                             AND (latitude IS DISTINCT FROM %s OR longitude IS DISTINCT FROM %s)
                            THEN position_updated_at ELSE previous_position_updated_at END,
                        latitude = %s,
                        longitude = %s,
                        location = ST_SetSRID(
                            ST_MakePoint(%s, %s),
                            4326
                        )::geography,
                        position_updated_at = NOW(),
                        updated_at = NOW()
                    WHERE turf_user_id = %s
                    """,
                    (
                        latitude, longitude,
                        latitude, longitude,
                        latitude, longitude,
                        latitude, longitude,
                        latitude,
                        longitude,
                        longitude,
                        latitude,
                        turf_user_id,
                    ),
                )

                updated += 1

    print(
        f"Location feed: {len(visible_players)} visible players, "
        f"updated {updated} watched users",
        flush=True,
    )


if __name__ == "__main__":
    while True:
        try:
            main()
        except Exception as exc:
            record_error(get_connection, "location-worker", exc)

        time.sleep(30)
