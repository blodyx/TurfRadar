import os
import time
from datetime import datetime, timezone

import httpx
import psycopg

from app.error_logging import record_error

ROUNDS_URL = "https://api.turfgame.com/v6/rounds"


def get_connection():
    return psycopg.connect(
        host=os.environ["POSTGRES_HOST"],
        dbname=os.environ["POSTGRES_DB"],
        user=os.environ["POSTGRES_USER"],
        password=os.environ["POSTGRES_PASSWORD"],
    )


def get_current_round():
    response = httpx.get(ROUNDS_URL, timeout=30.0)
    response.raise_for_status()

    rounds = response.json()
    if not isinstance(rounds, list):
        raise ValueError("Turf rounds response must be a list")
    now = datetime.now(timezone.utc)

    started = [
        round_
        for round_ in rounds
        if datetime.fromisoformat(round_["start"]) <= now
    ]

    return max(
        started,
        key=lambda round_: datetime.fromisoformat(round_["start"]),
        default=None,
    )


def get_stored_round_start(cur):
    cur.execute(
        "SELECT value FROM system_state WHERE key = 'current_round_start'"
    )
    row = cur.fetchone()
    return row[0] if row else None


def main():
    current_round = get_current_round()
    if current_round is None:
        print("Waiting for Turf: no started round available.", flush=True)
        return

    current_start = current_round["start"]
    current_name = current_round["name"]
    current_time = datetime.fromisoformat(current_start)

    with get_connection() as conn:
        with conn.cursor() as cur:
            stored_start = get_stored_round_start(cur)

            if stored_start is not None:
                stored_time = datetime.fromisoformat(stored_start)
                if current_time < stored_time:
                    print(
                        f"Waiting for Turf: API round {current_start} precedes stored round {stored_start}.",
                        flush=True,
                    )
                    return
                if stored_time == current_time:
                    print(f"Round unchanged: {current_name} ({current_start})", flush=True)
                    return

            print(
                f"Round changed: {stored_start} -> {current_start}",
                flush=True,
            )

            cur.execute(
                """
                UPDATE zones
                SET
                    current_owner_id = NULL,
                    current_owner_name = NULL,
                    date_last_taken = NULL
                """
            )

            cur.execute(
                """
                INSERT INTO system_state (key, value, updated_at)
                VALUES ('current_round_start', %s, NOW())
                ON CONFLICT (key)
                DO UPDATE SET
                    value = EXCLUDED.value,
                    updated_at = NOW()
                """,
                (current_start,),
            )

            cur.execute(
                """
                INSERT INTO system_state (key, value, updated_at)
                VALUES ('last_takeover_time', %s, NOW())
                ON CONFLICT (key)
                DO UPDATE SET
                    value = EXCLUDED.value,
                    updated_at = NOW()
                """,
                (current_start,),
            )

    print(f"Round reset completed: {current_name}", flush=True)


if __name__ == "__main__":
    while True:
        try:
            main()
        except Exception as exc:
            record_error(get_connection, "round-worker", exc)

        time.sleep(600)
