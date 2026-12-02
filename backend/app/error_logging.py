import logging
from collections.abc import Callable

import psycopg


logger = logging.getLogger("turfradar.errors")
MAX_MESSAGE_LENGTH = 2000
MAX_LOG_ROWS = 5000


def record_error(
    get_connection: Callable,
    source: str,
    error: Exception,
    *,
    status_code: int | None = None,
    method: str | None = None,
    path: str | None = None,
    message: str | None = None,
) -> None:
    error_type = type(error).__name__[:120]
    error_message = (message if message is not None else str(error)).strip()
    if not error_message:
        error_message = error_type
    error_message = error_message[:MAX_MESSAGE_LENGTH]

    logger.error(
        "Application error source=%s status=%s method=%s path=%s type=%s message=%s",
        source,
        status_code,
        method,
        path,
        error_type,
        error_message,
        exc_info=(type(error), error, error.__traceback__),
    )

    try:
        with get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO error_logs (
                        source,
                        status_code,
                        http_method,
                        http_path,
                        error_type,
                        message
                    )
                    VALUES (%s, %s, %s, %s, %s, %s)
                    """,
                    (
                        source[:80],
                        status_code,
                        method[:16] if method else None,
                        path[:512] if path else None,
                        error_type,
                        error_message,
                    ),
                )
                cur.execute(
                    """
                    DELETE FROM error_logs
                    WHERE created_at < NOW() - INTERVAL '30 days'
                       OR id NOT IN (
                            SELECT id
                            FROM error_logs
                            ORDER BY created_at DESC, id DESC
                            LIMIT %s
                       )
                    """,
                    (MAX_LOG_ROWS,),
                )
    except psycopg.Error:
        logger.exception(
            "Could not persist application error source=%s",
            source,
        )
