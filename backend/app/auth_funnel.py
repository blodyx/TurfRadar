import logging
from collections.abc import Callable

import psycopg


logger = logging.getLogger("turfradar.auth_funnel")
AUTH_FUNNEL_EVENTS = (
    "registration_attempt",
    "turf_account_found",
    "turf_account_not_found",
    "turf_lookup_failed",
    "magic_link_sent",
    "magic_link_verified",
)


def record_auth_funnel_event(
    get_connection: Callable,
    event_name: str,
) -> None:
    if event_name not in AUTH_FUNNEL_EVENTS:
        raise ValueError(f"Unknown auth funnel event: {event_name}")

    try:
        with get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO auth_funnel_daily (
                        event_date,
                        event_name,
                        event_count
                    )
                    VALUES (CURRENT_DATE, %s, 1)
                    ON CONFLICT (event_date, event_name)
                    DO UPDATE SET
                        event_count = auth_funnel_daily.event_count + 1
                    """,
                    (event_name,),
                )
                cur.execute(
                    """
                    DELETE FROM auth_funnel_daily
                    WHERE event_date < CURRENT_DATE - 29
                    """
                )
    except psycopg.Error:
        logger.exception(
            "Could not persist auth funnel event=%s",
            event_name,
        )
