import base64
import os

import httpx
import psycopg
import hashlib
import secrets
from app.turfa_import import register_turfa_import_routes
from app.untaken_import import register_untaken_import_routes
from app.assist_import import register_assist_import_routes
from app.admin import register_admin_routes
from datetime import datetime, timedelta, timezone
from cryptography.hazmat.primitives import serialization
from fastapi import FastAPI, HTTPException, Request, Response
from psycopg.rows import dict_row
from pydantic import BaseModel
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.responses import JSONResponse, PlainTextResponse

from app.error_logging import record_error
from app.auth_funnel import record_auth_funnel_event


# ---------------------------------------------------------------------------
# Application
# ---------------------------------------------------------------------------

app = FastAPI(
    title="TurfRadar",
    version="0.1.0",
)

@app.exception_handler(StarletteHTTPException)
def log_http_server_error(request: Request, exc: StarletteHTTPException):
    if exc.status_code >= 500:
        record_error(
            get_connection,
            "api",
            exc,
            status_code=exc.status_code,
            method=request.method,
            path=request.url.path,
        )
    return JSONResponse(
        {"detail": exc.detail},
        status_code=exc.status_code,
        headers=exc.headers,
    )


@app.exception_handler(Exception)
def log_unhandled_error(request: Request, exc: Exception):
    record_error(
        get_connection,
        "api",
        exc,
        status_code=500,
        method=request.method,
        path=request.url.path,
    )
    return PlainTextResponse("Internal Server Error", status_code=500)


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

TURF_USERS_URL = "https://api.turfgame.com/v6/users"

VAPID_PUBLIC_KEY_PATH = "/run/secrets/vapid_public.pem"

ALLOWED_RADII = {
    500,
    1000,
    2000,
    5000,
}

EFFECTIVE_COUNTRY_SQL = """
    COALESCE(
        NULLIF(BTRIM(z.country), ''),
        NULLIF(BTRIM(z.region_name), '')
    )
"""

NEAREST_ZONE_QUERY = f"""
    WITH selected_user AS MATERIALIZED (
        SELECT id, location
        FROM users
        WHERE id = %s
    ),
    taken_areas AS MATERIALIZED (
        SELECT DISTINCT taken_zone.area_id
        FROM user_taken_zones utz
        JOIN zones taken_zone
            ON taken_zone.id = utz.zone_id
        JOIN selected_user u
            ON u.id = utz.user_id
        WHERE taken_zone.area_id IS NOT NULL
    )
    SELECT
        z.id AS zone_id,
        z.name,
        z.is_ftt_candidate,
        z.area_name,
        z.region_name,
        {EFFECTIVE_COUNTRY_SQL} AS effective_country,
        EXISTS (
            SELECT 1
            FROM taken_areas ta
            WHERE ta.area_id = z.area_id
        ) AS area_taken,
        EXISTS (
            SELECT 1
            FROM user_taken_regions utr
            WHERE utr.user_id = u.id
              AND utr.region_id = z.region_id
        ) AS region_taken,
        EXISTS (
            SELECT 1
            FROM user_taken_countries utc
            WHERE utc.user_id = u.id
              AND utc.country = {EFFECTIVE_COUNTRY_SQL}
        ) AS country_taken,
        ROUND(ST_Distance(z.location, u.location))::INTEGER AS distance_m
    FROM selected_user u
    CROSS JOIN LATERAL (
        SELECT z.id AS zone_id
        FROM zones z
        WHERE u.location IS NOT NULL
          AND ({{predicate}})
        ORDER BY z.location <-> u.location
        LIMIT 1
    ) nearest_zone
    JOIN zones z
        ON z.id = nearest_zone.zone_id
"""


def _fetch_nearest_zone(cur, user_id, predicate):
    cur.execute(
        NEAREST_ZONE_QUERY.format(predicate=predicate),
        (user_id,),
    )
    row = cur.fetchone()
    if row is None:
        return None

    return {
        "zoneId": row["zone_id"],
        "name": row["name"],
        "distanceM": row["distance_m"],
        "isFttCandidate": row["is_ftt_candidate"],
        "areaName": row["area_name"],
        "regionName": row["region_name"],
        "effectiveCountry": row["effective_country"],
        "areaTaken": row["area_taken"],
        "regionTaken": row["region_taken"],
        "countryTaken": row["country_taken"],
    }


# ---------------------------------------------------------------------------
# Request models
# ---------------------------------------------------------------------------

class RadarSettings(BaseModel):
    radiusM: int | None = None
    radarEnabled: bool | None = None
    radarMode: str | None = None
    radarUniquePlayers: bool | None = None
    radarUntakenZones: bool | None = None
    radarAssists: bool | None = None
    radarNearest: bool | None = None
    pushEnabled: bool | None = None
    pushUniquePlayers: bool | None = None
    pushFtt: bool | None = None
    pushUntakenZones: bool | None = None
    pushAssists: bool | None = None


class PushKeys(BaseModel):
    p256dh: str
    auth: str


class PushSubscription(BaseModel):
    endpoint: str
    keys: PushKeys

class RegisterRequest(BaseModel):
    email: str
    challenge: str


class ClaimRequest(BaseModel):
    challenge: str

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def get_current_user(request: Request):
    session_token = request.cookies.get("turfradar_session")

    if not session_token:
        raise HTTPException(
            status_code=401,
            detail="Not authenticated",
        )

    session_hash = hashlib.sha256(
        session_token.encode()
    ).hexdigest()

    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT
                    s.id AS session_id,
                    u.id AS user_id,
                    u.turf_user_id,
                    u.turf_name,
                    u.radius_m,
                    u.radar_enabled,
                    a.email
                FROM user_sessions s
                JOIN users u
                    ON u.id = s.user_id
                JOIN user_auth a
                    ON a.user_id = u.id
                WHERE s.session_hash = %s
                  AND s.expires_at > NOW()
                  AND a.email_verified_at IS NOT NULL
                """,
                (session_hash,),
            )

            user = cur.fetchone()

            if user is None:
                raise HTTPException(
                    status_code=401,
                    detail="Invalid or expired session",
                )

            cur.execute(
                """
                UPDATE user_sessions
                SET last_seen_at = NOW()
                WHERE id = %s
                """,
                (user["session_id"],),
            )

    return user



def send_verification_email(email: str, turf_name: str, token: str):
    verify_url = (
        "https://farstad.se/turfradar/"
        f"?verify={token}"
    )

    response = httpx.post(
        "https://api.resend.com/emails",
        headers={
            "Authorization": f"Bearer {os.environ['RESEND_API_KEY']}",
            "Content-Type": "application/json",
        },
        json={
            "from": os.environ["RESEND_FROM"],
            "to": [email],
            "subject": "Verifiera ditt TurfRadar-konto",
            "html": f"""
                <h2>TurfRadar 📡</h2>
                <p>Hej {turf_name}!</p>
                <p>
                    Klicka på länken nedan för att verifiera
                    ditt TurfRadar-konto.
                </p>
                <p>
                    <a href="{verify_url}">
                        Verifiera TurfRadar
                    </a>
                </p>
                <p>Länken är giltig i 15 minuter.</p>
                <p>
                    Om du inte försökte registrera dig på
                    TurfRadar kan du ignorera detta mail.
                </p>
            """,
        },
        timeout=30.0,
    )

    if response.status_code >= 400:
        raise HTTPException(
            status_code=502,
            detail="Verification email could not be sent",
        )

def get_connection():
    return psycopg.connect(
        host=os.environ["POSTGRES_HOST"],
        dbname=os.environ["POSTGRES_DB"],
        user=os.environ["POSTGRES_USER"],
        password=os.environ["POSTGRES_PASSWORD"],
        row_factory=dict_row,
    )

register_admin_routes(app, get_connection, get_current_user)


def get_vapid_public_key():
    with open(VAPID_PUBLIC_KEY_PATH, "rb") as key_file:
        public_key = serialization.load_pem_public_key(
            key_file.read()
        )

    raw_key = public_key.public_bytes(
        encoding=serialization.Encoding.X962,
        format=serialization.PublicFormat.UncompressedPoint,
    )

    return (
        base64.urlsafe_b64encode(raw_key)
        .rstrip(b"=")
        .decode("ascii")
    )


def lookup_turf_user_by_email(email: str):
    try:
        response = httpx.post(
            TURF_USERS_URL,
            json=[{"email": email}],
            timeout=30.0,
        )
        response.raise_for_status()
    except httpx.HTTPError as exc:
        raise HTTPException(
            status_code=502,
            detail="Turf API request failed",
        ) from exc

    users = response.json()

    if not users:
        return None

    return users[0]


def lookup_turf_users_by_name(names: list[str]):
    normalized_names = {
        " ".join(name.strip().split()).casefold()
        for name in names
    }
    try:
        response = httpx.post(
            TURF_USERS_URL,
            json=[{"name": name} for name in names],
            timeout=30.0,
        )
        response.raise_for_status()
        users = response.json()
    except httpx.HTTPStatusError as exc:
        raise HTTPException(
            status_code=502,
            detail=(
                "Turf API request failed: upstream returned HTTP "
                f"{exc.response.status_code}"
            ),
        ) from exc
    except httpx.TimeoutException as exc:
        raise HTTPException(
            status_code=502,
            detail="Turf API request failed: request timed out",
        ) from exc
    except httpx.HTTPError as exc:
        raise HTTPException(
            status_code=502,
            detail="Turf API request failed: connection error",
        ) from exc
    except ValueError as exc:
        raise HTTPException(
            status_code=502,
            detail="Turf API request failed: invalid JSON response",
        ) from exc

    if not isinstance(users, list):
        raise HTTPException(
            status_code=502,
            detail="Turf API returned an invalid user list",
        )

    matches_by_name = {name: [] for name in normalized_names}
    for user in users:
        if not isinstance(user, dict) or not isinstance(user.get("name"), str):
            continue

        normalized_name = " ".join(
            user["name"].strip().split()
        ).casefold()
        if normalized_name in matches_by_name:
            matches_by_name[normalized_name].append(user)

    resolved_players = {}
    for normalized_name, matches in matches_by_name.items():
        if len(matches) != 1:
            continue

        try:
            turf_id = int(matches[0].get("id"))
        except (TypeError, ValueError):
            continue

        if turf_id > 0:
            resolved_players[normalized_name] = {
                "id": turf_id,
                "name": matches[0]["name"],
            }

    return resolved_players


register_assist_import_routes(
    app,
    get_connection,
    get_current_user,
    lookup_turf_users_by_name,
)

register_turfa_import_routes(
    app,
    get_connection,
    get_current_user,
)
register_untaken_import_routes(
    app,
    get_connection,
    get_current_user,
)

# ---------------------------------------------------------------------------
# Health
# ---------------------------------------------------------------------------

@app.get("/api/health")
def health():
    return {
        "status": "ok",
        "service": "TurfRadar",
    }


# ---------------------------------------------------------------------------
# Registration
# ---------------------------------------------------------------------------

@app.post("/api/register")
def register(request: RegisterRequest):
    email = request.email.strip().lower()
    challenge = request.challenge.strip()

    record_auth_funnel_event(get_connection, "registration_attempt")

    if not email:
        raise HTTPException(
            status_code=400,
            detail="Email is required",
        )

    if len(challenge) < 32:
        raise HTTPException(
            status_code=400,
            detail="Invalid login challenge",
        )

    try:
        turf_user = lookup_turf_user_by_email(email)
    except HTTPException:
        record_auth_funnel_event(get_connection, "turf_lookup_failed")
        raise

    if turf_user is None:
        record_auth_funnel_event(get_connection, "turf_account_not_found")
        raise HTTPException(
            status_code=404,
            detail="No Turf user found for this email",
        )

    record_auth_funnel_event(get_connection, "turf_account_found")
    turf_user_id = turf_user["id"]
    turf_name = turf_user["name"]

    token = secrets.token_urlsafe(32)

    token_hash = hashlib.sha256(
        token.encode()
    ).hexdigest()

    challenge_hash = hashlib.sha256(
        challenge.encode()
    ).hexdigest()

    expires_at = (
        datetime.now(timezone.utc)
        + timedelta(minutes=15)
    )

    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO users (
                    turf_user_id,
                    turf_name
                )
                VALUES (%s, %s)
                ON CONFLICT (turf_user_id)
                DO UPDATE SET
                    turf_name = EXCLUDED.turf_name
                RETURNING id
                """,
                (
                    turf_user_id,
                    turf_name,
                ),
            )

            user = cur.fetchone()
            user_id = user["id"]

            cur.execute(
                """
                INSERT INTO user_auth (
                    user_id,
                    email
                )
                VALUES (%s, %s)
                ON CONFLICT (user_id)
                DO UPDATE SET
                    email = EXCLUDED.email,
                    updated_at = NOW()
                """,
                (
                    user_id,
                    email,
                ),
            )

            cur.execute(
                """
                UPDATE auth_tokens
                SET used_at = NOW()
                WHERE user_id = %s
                  AND used_at IS NULL
                """,
                (user_id,),
            )

            cur.execute(
                """
                INSERT INTO auth_tokens (
                    user_id,
                    token_hash,
                    expires_at
                )
                VALUES (%s, %s, %s)
                """,
                (
                    user_id,
                    token_hash,
                    expires_at,
                ),
            )

            cur.execute(
                """
                INSERT INTO auth_challenges (
                    user_id,
                    challenge_hash,
                    expires_at
                )
                VALUES (%s, %s, %s)
                """,
                (
                    user_id,
                    challenge_hash,
                    expires_at,
                ),
            )

    send_verification_email(
        email=email,
        turf_name=turf_name,
        token=token,
    )
    record_auth_funnel_event(get_connection, "magic_link_sent")

    return {
        "status": "verification_sent",
        "turfUserId": turf_user_id,
        "turfName": turf_name,
    }

@app.get("/api/auth/verify")
def verify_email(token: str):
    token_hash = hashlib.sha256(
        token.encode()
    ).hexdigest()

    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT
                    t.id,
                    t.user_id,
                    t.expires_at,
                    t.used_at,
                    u.turf_user_id,
                    u.turf_name
                FROM auth_tokens t
                JOIN users u
                    ON u.id = t.user_id
                WHERE t.token_hash = %s
                """,
                (token_hash,),
            )

            auth_token = cur.fetchone()

            if auth_token is None:
                raise HTTPException(
                    status_code=404,
                    detail="Invalid verification token",
                )

            if auth_token["used_at"] is not None:
                raise HTTPException(
                    status_code=410,
                    detail="Verification token has already been used",
                )

            if (
                auth_token["expires_at"]
                <= datetime.now(timezone.utc)
            ):
                raise HTTPException(
                    status_code=410,
                    detail="Verification token has expired",
                )

            cur.execute(
                """
                UPDATE user_auth
                SET
                    email_verified_at = NOW(),
                    updated_at = NOW()
                WHERE user_id = %s
                """,
                (auth_token["user_id"],),
            )

            cur.execute(
                """
                UPDATE auth_tokens
                SET used_at = NOW()
                WHERE id = %s
                """,
                (auth_token["id"],),
            )

            cur.execute(
                """
                UPDATE auth_challenges
                SET verified_at = NOW()
                WHERE user_id = %s
                  AND verified_at IS NULL
                  AND claimed_at IS NULL
                  AND expires_at > NOW()
                """,
                (auth_token["user_id"],),
            )

    record_auth_funnel_event(get_connection, "magic_link_verified")

    return {
        "verified": True,
        "turfUserId": auth_token["turf_user_id"],
        "turfName": auth_token["turf_name"],
    }

@app.post("/api/auth/claim")
def claim_auth(
    request: ClaimRequest,
    response: Response,
):
    challenge = request.challenge.strip()

    if len(challenge) < 32:
        raise HTTPException(
            status_code=400,
            detail="Invalid login challenge",
        )

    challenge_hash = hashlib.sha256(
        challenge.encode()
    ).hexdigest()

    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT
                    c.id,
                    c.user_id,
                    c.verified_at,
                    c.claimed_at,
                    c.expires_at,
                    u.turf_user_id,
                    u.turf_name
                FROM auth_challenges c
                JOIN users u
                    ON u.id = c.user_id
                WHERE c.challenge_hash = %s
                """,
                (challenge_hash,),
            )

            auth_challenge = cur.fetchone()

            if auth_challenge is None:
                raise HTTPException(
                    status_code=404,
                    detail="Login challenge not found",
                )

            if auth_challenge["claimed_at"] is not None:
                raise HTTPException(
                    status_code=410,
                    detail="Login challenge already claimed",
                )

            if (
                auth_challenge["expires_at"]
                <= datetime.now(timezone.utc)
            ):
                raise HTTPException(
                    status_code=410,
                    detail="Login challenge expired",
                )

            if auth_challenge["verified_at"] is None:
                return {
                    "authenticated": False,
                    "status": "waiting_for_verification",
                }

            session_token = secrets.token_urlsafe(32)

            session_hash = hashlib.sha256(
                session_token.encode()
            ).hexdigest()

            session_expires_at = (
                datetime.now(timezone.utc)
                + timedelta(days=30)
            )

            cur.execute(
                """
                INSERT INTO user_sessions (
                    user_id,
                    session_hash,
                    expires_at
                )
                VALUES (%s, %s, %s)
                """,
                (
                    auth_challenge["user_id"],
                    session_hash,
                    session_expires_at,
                ),
            )

            cur.execute(
                """
                UPDATE auth_challenges
                SET claimed_at = NOW()
                WHERE id = %s
                """,
                (auth_challenge["id"],),
            )

    response.set_cookie(
        key="turfradar_session",
        value=session_token,
        max_age=30 * 24 * 60 * 60,
        httponly=True,
        secure=True,
        samesite="lax",
        path="/turfradar",
    )

    return {
        "authenticated": True,
        "turfUserId": auth_challenge["turf_user_id"],
        "turfName": auth_challenge["turf_name"],
    }


# ---------------------------------------------------------------------------
# Radar
# ---------------------------------------------------------------------------

@app.get("/api/radar")
def radar(request: Request):
    current_user = get_current_user(request)

    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT
                    id,
                    turf_user_id,
                    turf_name,
                    radius_m,
                    radar_enabled,
                    radar_mode,
                    radar_unique_players,
                    radar_untaken_zones,
                    radar_assists,
                    radar_nearest,
                    push_enabled,
                    push_assists,
                    push_unique_players,
                    push_ftt,
                    push_untaken_zones,
                    latitude,
                    longitude,
                    position_updated_at,
                    EXTRACT(
                        EPOCH FROM (
                            NOW() - position_updated_at
                        )
                    )::INTEGER AS position_age_seconds
                FROM users
                WHERE id = %s
                """,
                (current_user["user_id"],),
            )

            user = cur.fetchone()

            if not user:
                raise HTTPException(
                    status_code=404,
                    detail="Radar user not found",
                )

            if (
                user["latitude"] is None
                or user["longitude"] is None
            ):
                raise HTTPException(
                    status_code=409,
                    detail="No known position",
                )

            zones = []
            if user["radar_unique_players"]:
                cur.execute(
                    """
                    SELECT
                        z.id,
                        z.name,
                        z.current_owner_id,
                        z.current_owner_name,
                        z.region_id,
                        z.region_name,

                        ROUND(
                            ST_Distance(
                                z.location,
                                u.location
                            )
                        )::INTEGER AS distance_m

                    FROM zones z

                    JOIN users u
                        ON u.id = %s

                    LEFT JOIN user_taken_players utp
                        ON utp.user_id = u.id
                        AND utp.opponent_turf_id =
                            z.current_owner_id

                    LEFT JOIN turfa_taken_players ttp
                        ON ttp.user_id = u.id
                        AND (
                            ttp.opponent_turf_id =
                                z.current_owner_id

                            OR (
                                ttp.opponent_turf_id IS NULL
                                AND
                                ttp.opponent_name_normalized =
                                    LOWER(
                                        z.current_owner_name
                                    )
                            )
                        )

                    WHERE
                        u.location IS NOT NULL

                        AND z.current_owner_id
                            IS NOT NULL

                        AND z.current_owner_id
                            <> u.turf_user_id

                        AND utp.opponent_turf_id
                            IS NULL

                        AND ttp.id
                            IS NULL

                        AND ST_DWithin(
                            z.location,
                            u.location,
                            u.radius_m
                        )

                    ORDER BY distance_m
                    """,
                    (user["id"],),
                )

                zones = cur.fetchall()

            untaken_zones = []
            if user["radar_untaken_zones"]:
                cur.execute(
                    f"""
                    SELECT
                        z.id,
                        z.name,
                        z.is_ftt_candidate,
                        z.area_name,
                        z.region_name,
                        {EFFECTIVE_COUNTRY_SQL} AS effective_country,
                        EXISTS (
                            SELECT 1
                            FROM user_taken_zones utz
                            JOIN zones taken_zone
                                ON taken_zone.id = utz.zone_id
                            WHERE utz.user_id = u.id
                              AND taken_zone.area_id = z.area_id
                        ) AS area_taken,
                        EXISTS (
                            SELECT 1
                            FROM user_taken_regions utr
                            WHERE utr.user_id = u.id
                              AND utr.region_id = z.region_id
                        ) AS region_taken,
                        EXISTS (
                            SELECT 1
                            FROM user_taken_countries utc
                            WHERE utc.user_id = u.id
                              AND utc.country = {EFFECTIVE_COUNTRY_SQL}
                        ) AS country_taken,
                        z.current_owner_id,
                        z.current_owner_name,
                        ROUND(
                            ST_Distance(
                                z.location,
                                u.location
                            )
                        )::INTEGER AS distance_m
                    FROM zones z
                    JOIN users u
                        ON u.id = %s
                    WHERE
                        u.location IS NOT NULL
                        AND ST_DWithin(
                            z.location,
                            u.location,
                            u.radius_m
                        )
                        AND NOT EXISTS (
                            SELECT 1
                            FROM user_taken_zones utz
                            WHERE utz.user_id = u.id
                              AND utz.zone_id = z.id
                        )
                    ORDER BY distance_m
                    LIMIT 50
                    """,
                    (user["id"],),
                )

                untaken_zones = cur.fetchall()

            assist_candidates = []
            if user["radar_assists"] and user["radar_enabled"]:
                cur.execute(
                    """
                    SELECT
                        vp.turf_user_id AS turf_id,
                        vp.turf_name AS name,
                        ROUND(
                            ST_Distance(
                                vp.location,
                                u.location
                            )
                        )::INTEGER AS distance_m
                    FROM visible_players vp
                    JOIN users u
                        ON u.id = %s
                    LEFT JOIN user_assisted_players uap
                        ON uap.user_id = u.id
                        AND uap.other_turf_id = vp.turf_user_id
                    WHERE
                        u.location IS NOT NULL
                        AND u.radar_enabled = TRUE
                        AND u.radar_assists = TRUE
                        AND vp.turf_user_id <> u.turf_user_id
                        AND vp.last_seen_at >= NOW() - INTERVAL '90 seconds'
                        AND uap.other_turf_id IS NULL
                        AND ST_DWithin(
                            vp.location,
                            u.location,
                            u.radius_m
                        )
                    ORDER BY distance_m
                    LIMIT 50
                    """,
                    (user["id"],),
                )
                assist_candidates = cur.fetchall()

            nearest = None
            if user["radar_nearest"]:
                nearest = {
                    "uniquePlayer": None,
                    "assist": None,
                    "untakenZone": _fetch_nearest_zone(
                        cur,
                        user["id"],
                        """
                        NOT EXISTS (
                            SELECT 1
                            FROM user_taken_zones utz
                            WHERE utz.user_id = u.id
                              AND utz.zone_id = z.id
                        )
                        """,
                    ),
                    "ftt": _fetch_nearest_zone(
                        cur,
                        user["id"],
                        "z.is_ftt_candidate = TRUE",
                    ),
                    "newArea": _fetch_nearest_zone(
                        cur,
                        user["id"],
                        """
                        z.area_id IS NOT NULL
                        AND z.area_name IS NOT NULL
                        AND NOT EXISTS (
                            SELECT 1
                            FROM taken_areas ta
                            WHERE ta.area_id = z.area_id
                        )
                        """,
                    ),
                    "newRegion": _fetch_nearest_zone(
                        cur,
                        user["id"],
                        """
                        z.region_id IS NOT NULL
                        AND z.region_name IS NOT NULL
                        AND NOT EXISTS (
                            SELECT 1
                            FROM user_taken_regions utr
                            WHERE utr.user_id = u.id
                              AND utr.region_id = z.region_id
                        )
                        """,
                    ),
                    "newCountry": _fetch_nearest_zone(
                        cur,
                        user["id"],
                        f"""
                        {EFFECTIVE_COUNTRY_SQL} IS NOT NULL
                        AND NOT EXISTS (
                            SELECT 1
                            FROM user_taken_countries utc
                            WHERE utc.user_id = u.id
                              AND utc.country = {EFFECTIVE_COUNTRY_SQL}
                        )
                        """,
                    ),
                }

                cur.execute(
                    """
                    SELECT
                        candidate.current_owner_id AS turf_id,
                        COALESCE(
                          candidate.current_owner_name,
                          candidate.current_owner_id::TEXT
                        ) AS name,
                        candidate.zone_name,
                        ROUND(ST_Distance(candidate.location, u.location))::INTEGER
                            AS distance_m
                    FROM users u
                    CROSS JOIN LATERAL (
                        SELECT
                          z.current_owner_id,
                          z.current_owner_name,
                          z.name AS zone_name,
                          z.location
                        FROM zones z
                        WHERE u.location IS NOT NULL
                          AND z.current_owner_id IS NOT NULL
                          AND z.current_owner_id <> u.turf_user_id
                          AND NOT EXISTS (
                              SELECT 1
                              FROM user_taken_players utp
                              WHERE utp.user_id = u.id
                              AND utp.opponent_turf_id = z.current_owner_id
                            )
                          AND NOT EXISTS (
                              SELECT 1
                              FROM turfa_taken_players ttp
                              WHERE ttp.user_id = u.id
                                AND (
                                  ttp.opponent_turf_id = z.current_owner_id
                                    OR (
                                        ttp.opponent_turf_id IS NULL
                                        AND ttp.opponent_name_normalized =
                                          LOWER(z.current_owner_name)
                                    )
                                )
                          )
                        ORDER BY z.location <-> u.location
                        LIMIT 1
                    ) candidate
                    WHERE u.id = %s
                    """,
                    (user["id"],),
                )
                unique_player = cur.fetchone()
                if unique_player:
                    nearest["uniquePlayer"] = {
                        "turfId": unique_player["turf_id"],
                        "name": unique_player["name"],
                        "zoneName": unique_player["zone_name"],
                        "distanceM": unique_player["distance_m"],
                    }

                cur.execute(
                    """
                    SELECT
                        candidate.turf_user_id AS turf_id,
                        candidate.turf_name AS name,
                        ROUND(ST_Distance(candidate.location, u.location))::INTEGER
                            AS distance_m
                    FROM users u
                    CROSS JOIN LATERAL (
                        SELECT
                            vp.turf_user_id,
                            vp.turf_name,
                            vp.location
                        FROM visible_players vp
                        WHERE u.location IS NOT NULL
                          AND vp.turf_user_id <> u.turf_user_id
                          AND vp.last_seen_at >= NOW() - INTERVAL '90 seconds'
                          AND NOT EXISTS (
                              SELECT 1
                              FROM user_assisted_players uap
                              WHERE uap.user_id = u.id
                                AND uap.other_turf_id = vp.turf_user_id
                          )
                        ORDER BY vp.location <-> u.location
                        LIMIT 1
                    ) candidate
                    WHERE u.id = %s
                    """,
                    (user["id"],),
                )
                assist = cur.fetchone()
                if assist:
                    nearest["assist"] = {
                        "turfId": assist["turf_id"],
                        "name": assist["name"],
                        "distanceM": assist["distance_m"],
                    }

    response = {
        "user": {
            "turfUserId":
                user["turf_user_id"],

            "name":
                user["turf_name"],

            "radiusM":
                user["radius_m"],

            "radarEnabled":
                user["radar_enabled"],

            "radarMode":
                user["radar_mode"],

            "radarUniquePlayers":
                user["radar_unique_players"],

            "radarUntakenZones":
                user["radar_untaken_zones"],

            "radarAssists":
                user["radar_assists"],

            "radarNearest":
                user["radar_nearest"],

            "pushEnabled":
                user["push_enabled"],

            "pushAssists":
                user["push_assists"],

            "pushUniquePlayers":
                user["push_unique_players"],

            "pushFtt":
                user["push_ftt"],

            "pushUntakenZones":
                user["push_untaken_zones"],

            "latitude":
                user["latitude"],

            "longitude":
                user["longitude"],

            "positionUpdatedAt":
                user["position_updated_at"],

            "positionAgeSeconds":
                user["position_age_seconds"],
        },

        "summary": {
            "uniquePlayers": len(zones),
            "assistCandidates": len(assist_candidates),
        },

        "zones": zones[:20],
        "untakenZones": untaken_zones,
        "assistCandidates": [
            {
                "turfId": row["turf_id"],
                "name": row["name"],
                "distanceM": row["distance_m"],
            }
            for row in assist_candidates
        ],
    }
    if nearest is not None:
        response["nearest"] = nearest
    return response


# ---------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------

@app.patch("/api/settings")
def update_settings(
    settings: RadarSettings,
    request: Request,
):
    current_user = get_current_user(request)

    if (
        settings.radiusM is None
        and settings.radarEnabled is None
        and settings.radarMode is None
        and settings.radarUniquePlayers is None
        and settings.radarUntakenZones is None
        and settings.radarAssists is None
        and settings.radarNearest is None
        and settings.pushEnabled is None
        and settings.pushUniquePlayers is None
        and settings.pushFtt is None
        and settings.pushUntakenZones is None
        and settings.pushAssists is None
    ):
        raise HTTPException(
            status_code=400,
            detail="No settings supplied",
        )

    if (
        settings.radiusM is not None
        and settings.radiusM not in ALLOWED_RADII
    ):
        raise HTTPException(
            status_code=400,
            detail="Invalid radar radius",
        )

    if (
        settings.radarMode is not None
        and settings.radarMode not in {"radius", "auto"}
    ):
        raise HTTPException(
            status_code=400,
            detail="Invalid radar mode",
        )

    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE users
                SET
                    radius_m = COALESCE(
                        %(radius_m)s,
                        radius_m
                    ),
                    radar_enabled = COALESCE(
                        %(radar_enabled)s,
                        radar_enabled
                    ),
                    radar_mode = COALESCE(
                        %(radar_mode)s,
                        radar_mode
                    ),
                    radar_unique_players = COALESCE(
                        %(radar_unique_players)s,
                        radar_unique_players
                    ),
                    radar_untaken_zones = COALESCE(
                        %(radar_untaken_zones)s,
                        radar_untaken_zones
                    ),
                    radar_assists = COALESCE(
                        %(radar_assists)s,
                        radar_assists
                    ),
                    radar_nearest = COALESCE(
                        %(radar_nearest)s,
                        radar_nearest
                    ),
                    push_enabled = COALESCE(
                        %(push_enabled)s,
                        push_enabled
                    ),
                    push_assists = COALESCE(
                        %(push_assists)s,
                        push_assists
                    ),
                    push_unique_players = COALESCE(
                        %(push_unique_players)s,
                        push_unique_players
                    ),
                    push_ftt = COALESCE(
                        %(push_ftt)s,
                        push_ftt
                    ),
                    push_untaken_zones = COALESCE(
                        %(push_untaken_zones)s,
                        push_untaken_zones
                    ),
                    updated_at = NOW()
                WHERE id = %(user_id)s
                RETURNING
                    radius_m,
                    radar_enabled,
                    radar_mode,
                    radar_unique_players,
                    radar_untaken_zones,
                    radar_assists,
                    radar_nearest,
                    push_enabled,
                    push_assists,
                    push_unique_players,
                    push_ftt,
                    push_untaken_zones
                """,
                {
                    "radius_m": settings.radiusM,
                    "radar_enabled": settings.radarEnabled,
                    "radar_mode": settings.radarMode,
                    "radar_unique_players": settings.radarUniquePlayers,
                    "radar_untaken_zones": settings.radarUntakenZones,
                    "radar_assists": settings.radarAssists,
                    "radar_nearest": settings.radarNearest,
                    "push_enabled": settings.pushEnabled,
                    "push_assists": settings.pushAssists,
                    "push_unique_players": settings.pushUniquePlayers,
                    "push_ftt": settings.pushFtt,
                    "push_untaken_zones": settings.pushUntakenZones,
                    "user_id": current_user["user_id"],
                },
            )

            row = cur.fetchone()

            if not row:
                raise HTTPException(
                    status_code=404,
                    detail="Radar user not found",
                )

    return {
        "radiusM": row["radius_m"],
        "radarEnabled": row["radar_enabled"],
        "radarMode": row["radar_mode"],
        "radarUniquePlayers": row["radar_unique_players"],
        "radarUntakenZones": row["radar_untaken_zones"],
        "radarAssists": row["radar_assists"],
        "radarNearest": row["radar_nearest"],
        "pushEnabled": row["push_enabled"],
        "pushAssists": row["push_assists"],
        "pushUniquePlayers": row["push_unique_players"],
        "pushFtt": row["push_ftt"],
        "pushUntakenZones": row["push_untaken_zones"],
    }



# ---------------------------------------------------------------------------
# Push
# ---------------------------------------------------------------------------

@app.get("/api/auth/me")
def auth_me(request: Request):
    user = get_current_user(request)

    return {
        "authenticated": True,
        "turfUserId": user["turf_user_id"],
        "turfName": user["turf_name"],
        "email": user["email"],
    }

@app.post("/api/auth/logout")
def logout(
    request: Request,
    response: Response,
):
    session_token = request.cookies.get("turfradar_session")

    if session_token:
        session_hash = hashlib.sha256(
            session_token.encode()
        ).hexdigest()

        with get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    DELETE FROM user_sessions
                    WHERE session_hash = %s
                    """,
                    (session_hash,),
                )

    response.delete_cookie(
        key="turfradar_session",
        path="/turfradar",
        secure=True,
        httponly=True,
        samesite="lax",
    )

    return {
        "authenticated": False,
    }



@app.get("/api/push/public-key")
def push_public_key():
    return {
        "publicKey": get_vapid_public_key(),
    }

@app.post("/api/push/subscribe")
def push_subscribe(
    subscription: PushSubscription,
    request: Request,
):
    current_user = get_current_user(request)

    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO push_subscriptions (
                    user_id,
                    endpoint,
                    p256dh,
                    auth,
                    updated_at
                )
                VALUES (
                    %s,
                    %s,
                    %s,
                    %s,
                    NOW()
                )
                ON CONFLICT (endpoint)
                DO UPDATE SET
                    user_id = EXCLUDED.user_id,
                    p256dh = EXCLUDED.p256dh,
                    auth = EXCLUDED.auth,
                    updated_at = NOW()
                """,
                (
                    current_user["user_id"],
                    subscription.endpoint,
                    subscription.keys.p256dh,
                    subscription.keys.auth,
                ),
            )

    return {
        "status": "subscribed",
    }

