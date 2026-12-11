import base64
import json
import os

import httpx
import psycopg
import hashlib
import secrets
import math
from app.turfa_import import register_turfa_import_routes
from app.untaken_import import register_untaken_import_routes
from app.assist_import import register_assist_import_routes
from app.admin import register_admin_routes
from app.profile import register_profile_routes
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

AUTO_MIN_SPEED_MPS = 6.944
AUTO_RADIUS_M = 20000
AUTO_HALF_ANGLE_DEGREES = 15
EXPLORE_ZONE_CATEGORY_CAP = 80
EXPLORE_PLAYER_CATEGORY_CAP = 50
EXPLORE_MAX_SPAN_DEGREES = 5
EXPLORE_MAX_DIMENSION_KM = 250
EXPLORE_MAX_AREA_KM2 = 30000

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
        ST_Y(z.location::geometry) AS latitude,
        ST_X(z.location::geometry) AS longitude,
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
        "latitude": row.get("latitude"),
        "longitude": row.get("longitude"),
    }


def _destination_point(latitude, longitude, distance_m, bearing_degrees):
    angular_distance = distance_m / 6371008.8
    bearing = math.radians(bearing_degrees)
    latitude_rad = math.radians(latitude)
    longitude_rad = math.radians(longitude)

    destination_latitude = math.asin(
        math.sin(latitude_rad) * math.cos(angular_distance)
        + math.cos(latitude_rad) * math.sin(angular_distance) * math.cos(bearing)
    )
    destination_longitude = longitude_rad + math.atan2(
        math.sin(bearing) * math.sin(angular_distance) * math.cos(latitude_rad),
        math.cos(angular_distance)
        - math.sin(latitude_rad) * math.sin(destination_latitude),
    )
    return [
        (math.degrees(destination_longitude) + 540) % 360 - 180,
        math.degrees(destination_latitude),
    ]


def _build_auto_search_area(user):
    previous_latitude = user.get("previous_latitude")
    previous_longitude = user.get("previous_longitude")
    latitude = user.get("latitude")
    longitude = user.get("longitude")
    previous_updated_at = user.get("previous_position_updated_at")
    position_updated_at = user.get("position_updated_at")

    if (
        user["radar_mode"] != "auto"
        or previous_latitude is None
        or previous_longitude is None
        or previous_updated_at is None
        or position_updated_at is None
    ):
        return None

    elapsed_seconds = (
        position_updated_at - previous_updated_at
    ).total_seconds()
    if elapsed_seconds <= 0:
        return None

    latitude_delta = math.radians(latitude - previous_latitude)
    longitude_delta = math.radians(longitude - previous_longitude)
    latitude_previous = math.radians(previous_latitude)
    latitude_current = math.radians(latitude)
    haversine = (
        math.sin(latitude_delta / 2) ** 2
        + math.cos(latitude_previous)
        * math.cos(latitude_current)
        * math.sin(longitude_delta / 2) ** 2
    )
    distance_m = 6371008.8 * 2 * math.atan2(
        math.sqrt(haversine),
        math.sqrt(max(0, 1 - haversine)),
    )
    if distance_m / elapsed_seconds < AUTO_MIN_SPEED_MPS:
        return None

    bearing = math.degrees(
        math.atan2(
            math.sin(longitude_delta) * math.cos(latitude_current),
            math.cos(latitude_previous) * math.sin(latitude_current)
            - math.sin(latitude_previous)
            * math.cos(latitude_current)
            * math.cos(longitude_delta),
        )
    )
    bearing = (bearing + 360) % 360

    ring = [[longitude, latitude]]
    for step in range(17):
        angle = (
            bearing
            - AUTO_HALF_ANGLE_DEGREES
            + (2 * AUTO_HALF_ANGLE_DEGREES * step / 16)
        )
        ring.append(_destination_point(latitude, longitude, AUTO_RADIUS_M, angle))
    ring.append([longitude, latitude])

    return {
        "type": "Polygon",
        "coordinates": [ring],
    }


def _validate_explore_bounds(south, west, north, east):
    values = (south, west, north, east)
    if not all(math.isfinite(value) for value in values):
        raise HTTPException(status_code=400, detail="Invalid map bounds")
    if not (-90 <= south < north <= 90):
        raise HTTPException(status_code=400, detail="Invalid latitude bounds")
    if not (-180 <= west <= 180 and -180 <= east <= 180) or west == east:
        raise HTTPException(status_code=400, detail="Invalid longitude bounds")

    longitude_span = east - west if east > west else 360 - west + east
    latitude_span = north - south
    middle_latitude = (south + north) / 2
    width_km = (
        longitude_span
        * 111.32
        * abs(math.cos(math.radians(middle_latitude)))
    )
    height_km = latitude_span * 111.32
    if (
        longitude_span > EXPLORE_MAX_SPAN_DEGREES
        or latitude_span > EXPLORE_MAX_SPAN_DEGREES
        or width_km > EXPLORE_MAX_DIMENSION_KM
        or height_km > EXPLORE_MAX_DIMENSION_KM
        or width_km * height_km > EXPLORE_MAX_AREA_KM2
    ):
        raise HTTPException(
            status_code=413,
            detail="Map area is too large; zoom in to explore.",
        )

    center_longitude = (west + longitude_span / 2 + 180) % 360 - 180
    return middle_latitude, center_longitude


def _explore_bbox_predicate(column, south, west, north, east):
    if west < east:
        return (
            f"ST_Intersects({column}, ST_MakeEnvelope(%s, %s, %s, %s, 4326)::geography)",
            (west, south, east, north),
        )
    return (
        f"""(
            ST_Intersects({column}, ST_MakeEnvelope(%s, %s, 180, %s, 4326)::geography)
            OR ST_Intersects({column}, ST_MakeEnvelope(-180, %s, %s, %s, 4326)::geography)
        )""",
        (west, south, north, south, east, north),
    )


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

# Only the server-owned fragments below are interpolated into SQL.
ROUND_START_SQL = """
    (SELECT NULLIF(value, '')::timestamptz FROM system_state WHERE key = 'current_round_start')
"""
ROUND_UNIQUE_SQL = """
    round_info.started_at IS NOT NULL
    AND (history.zone_id IS NULL OR history.last_taken_at < round_info.started_at)
"""

@app.get("/api/radar")
def radar(request: Request, includeDiverse: bool = False):
    return _radar_response(request, include_diverse=includeDiverse)


def _radar_response(request: Request, *, include_nearest=False, include_diverse=False):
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
                    previous_latitude,
                    previous_longitude,
                    previous_position_updated_at,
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
            if not include_nearest and user["radar_unique_players"]:
                cur.execute(
                    """
                    SELECT
                        z.id,
                        z.name,
                        z.current_owner_id,
                        z.current_owner_name,
                        z.region_id,
                        z.region_name,
                        ST_Y(z.location::geometry) AS latitude,
                        ST_X(z.location::geometry) AS longitude,
                        vp.latitude AS player_latitude,
                        vp.longitude AS player_longitude,
                        vp.last_seen_at AS player_position_updated_at,

                        ROUND(
                            ST_Distance(
                                z.location,
                                u.location
                            )
                        )::INTEGER AS distance_m

                    FROM zones z

                    JOIN users u
                        ON u.id = %s
                    LEFT JOIN visible_players vp
                        ON vp.turf_user_id = z.current_owner_id
                        AND vp.last_seen_at >= NOW() - INTERVAL '90 seconds'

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
            diverse_zones = []
            search_area = _build_auto_search_area(user)
            if not include_nearest and (user["radar_untaken_zones"] or include_diverse):
                zone_params = (user["id"],)
                zone_projection = ""
                if include_diverse:
                    geometry = json.dumps(search_area) if search_area else None
                    # The polygon is computed on a sphere. Leave room for the
                    # spheroid distance prefilter, then use the exact polygon.
                    zone_params = (geometry, user["id"], AUTO_RADIUS_M * 1.01, user["radar_untaken_zones"])
                    zone_projection = f"""
                        n.is_untaken, n.category,
                        CASE WHEN n.category = 'diverse' THEN EXISTS (
                            SELECT 1 FROM users owner_scope
                            WHERE owner_scope.id = n.user_id
                              AND owner_scope.radar_unique_players
                              AND z.current_owner_id IS NOT NULL
                              AND z.current_owner_id <> owner_scope.turf_user_id
                              AND NOT EXISTS (
                                  SELECT 1 FROM user_taken_players t
                                  WHERE t.user_id = n.user_id AND t.opponent_turf_id = z.current_owner_id
                              )
                              AND NOT EXISTS (
                                  SELECT 1 FROM turfa_taken_players t
                                  WHERE t.user_id = n.user_id AND (
                                      t.opponent_turf_id = z.current_owner_id OR (
                                          t.opponent_turf_id IS NULL
                                          AND t.opponent_name_normalized = LOWER(z.current_owner_name)
                                      )
                                  )
                              )
                        ) ELSE FALSE END AS diverse_ut,
                    """
                    zone_selection = f"""
                    WITH selected_user AS MATERIALIZED (
                        SELECT id, location, radius_m, ST_GeomFromGeoJSON(%s::text) AS area
                        FROM users WHERE id = %s
                    ), round_info AS MATERIALIZED (
                        SELECT {ROUND_START_SQL} AS started_at
                    ), candidates AS MATERIALIZED (
                        SELECT z.id, u.id AS user_id,
                               ROUND(ST_Distance(z.location, u.location))::INTEGER AS distance_m,
                               history.zone_id IS NULL AS is_untaken,
                               ST_DWithin(z.location, u.location, u.radius_m) AS in_radius,
                               COALESCE(({ROUND_UNIQUE_SQL}) AND (
                                   u.area IS NULL OR ST_Covers(u.area, z.location::geometry)
                               ), FALSE) AS diverse
                        FROM selected_user u
                        JOIN zones z ON ST_DWithin(z.location, u.location,
                            CASE WHEN u.area IS NULL THEN u.radius_m ELSE GREATEST(u.radius_m, %s) END)
                        CROSS JOIN round_info
                        LEFT JOIN user_taken_zones history ON history.user_id = u.id AND history.zone_id = z.id
                    ), nearest_untaken AS MATERIALIZED (
                        (SELECT *, 'untaken' AS category FROM candidates
                         WHERE %s AND is_untaken AND in_radius ORDER BY distance_m, id LIMIT 50)
                        UNION ALL
                        (SELECT *, 'diverse' AS category FROM candidates
                         WHERE diverse ORDER BY distance_m, id LIMIT 50)
                    ),
                    """
                else:
                    zone_selection = """
                    WITH nearest_untaken AS MATERIALIZED (
                        SELECT z.id, u.id AS user_id,
                               ROUND(ST_Distance(z.location, u.location))::INTEGER AS distance_m
                        FROM zones z
                        JOIN users u ON u.id = %s
                        WHERE u.location IS NOT NULL
                          AND ST_DWithin(z.location, u.location, u.radius_m)
                          AND NOT EXISTS (
                              SELECT 1
                              FROM user_taken_zones utz
                              WHERE utz.user_id = u.id AND utz.zone_id = z.id
                          )
                        ORDER BY distance_m, z.id
                        LIMIT 50
                    ),
                    """
                cur.execute(
                    f"""
                    {zone_selection}
                    taken_areas AS MATERIALIZED (
                        SELECT DISTINCT taken_zone.area_id
                        FROM user_taken_zones utz
                        JOIN zones taken_zone ON taken_zone.id = utz.zone_id
                        WHERE utz.user_id = (SELECT user_id FROM nearest_untaken LIMIT 1)
                          AND taken_zone.area_id IS NOT NULL
                    )
                    SELECT
                        z.id,
                        z.name,
                        z.is_ftt_candidate,
                        z.area_name,
                        z.region_name,
                        ST_Y(z.location::geometry) AS latitude,
                        ST_X(z.location::geometry) AS longitude,
                        {EFFECTIVE_COUNTRY_SQL} AS effective_country,
                        EXISTS (
                            SELECT 1
                            FROM taken_areas ta
                            WHERE ta.area_id = z.area_id
                        ) AS area_taken,
                        EXISTS (
                            SELECT 1
                            FROM user_taken_regions utr
                            WHERE utr.user_id = n.user_id
                              AND utr.region_id = z.region_id
                        ) AS region_taken,
                        EXISTS (
                            SELECT 1
                            FROM user_taken_countries utc
                            WHERE utc.user_id = n.user_id
                              AND utc.country = {EFFECTIVE_COUNTRY_SQL}
                        ) AS country_taken,
                        z.current_owner_id,
                        z.current_owner_name,
                        {zone_projection}
                        n.distance_m
                    FROM nearest_untaken n
                    JOIN zones z ON z.id = n.id
                    ORDER BY n.distance_m, n.id
                    """,
                    zone_params,
                )

                for row in cur.fetchall():
                    if not include_diverse:
                        untaken_zones.append(row)
                    elif row["category"] == "untaken":
                        untaken_zones.append({key: value for key, value in row.items()
                                              if key not in {"category", "is_untaken", "diverse_ut"}})
                    else:
                        diverse_zones.append({key: value for key, value in row.items() if key != "category"})

            assist_candidates = []
            if not include_nearest and user["radar_assists"] and user["radar_enabled"]:
                cur.execute(
                    """
                    SELECT
                        vp.turf_user_id AS turf_id,
                        vp.turf_name AS name,
                        ST_Y(vp.location::geometry) AS latitude,
                        ST_X(vp.location::geometry) AS longitude,
                        vp.last_seen_at AS position_updated_at,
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
            if include_nearest:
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
                        candidate.zone_id,
                        candidate.player_latitude,
                        candidate.player_longitude,
                        candidate.player_position_updated_at,
                        ST_Y(candidate.location::geometry) AS latitude,
                        ST_X(candidate.location::geometry) AS longitude,
                        ROUND(ST_Distance(candidate.location, u.location))::INTEGER
                            AS distance_m
                    FROM users u
                    CROSS JOIN LATERAL (
                        SELECT
                          z.current_owner_id,
                          z.current_owner_name,
                          z.name AS zone_name,
                          z.id AS zone_id,
                          z.location,
                          vp.latitude AS player_latitude,
                          vp.longitude AS player_longitude,
                          vp.last_seen_at AS player_position_updated_at
                        FROM zones z
                        LEFT JOIN visible_players vp
                          ON vp.turf_user_id = z.current_owner_id
                          AND vp.last_seen_at >= NOW() - INTERVAL '90 seconds'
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
                        "zoneId": unique_player["zone_id"],
                        "zoneLatitude": unique_player.get("latitude"),
                        "zoneLongitude": unique_player.get("longitude"),
                        "distanceM": unique_player["distance_m"],
                        "latitude": unique_player.get("player_latitude"),
                        "longitude": unique_player.get("player_longitude"),
                        "positionUpdatedAt": unique_player.get("player_position_updated_at"),
                    }

                cur.execute(
                    """
                    SELECT
                        candidate.turf_user_id AS turf_id,
                        candidate.turf_name AS name,
                        ST_Y(candidate.location::geometry) AS latitude,
                        ST_X(candidate.location::geometry) AS longitude,
                        candidate.position_updated_at,
                        ROUND(ST_Distance(candidate.location, u.location))::INTEGER
                            AS distance_m
                    FROM users u
                    CROSS JOIN LATERAL (
                        SELECT
                            vp.turf_user_id,
                            vp.turf_name,
                            vp.location,
                            vp.last_seen_at AS position_updated_at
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
                        "latitude": assist.get("latitude"),
                        "longitude": assist.get("longitude"),
                        "positionUpdatedAt": assist.get("position_updated_at"),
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

            "previousLatitude":
                user.get("previous_latitude"),

            "previousLongitude":
                user.get("previous_longitude"),
        },

        "summary": {
            "uniquePlayers": len(zones),
            "assistCandidates": len(assist_candidates),
        },

        "searchArea": search_area,

        "zones": zones[:20],
        "untakenZones": untaken_zones,
        "assistCandidates": [
            {
                "turfId": row["turf_id"],
                "name": row["name"],
                "distanceM": row["distance_m"],
                "latitude": row.get("latitude"),
                "longitude": row.get("longitude"),
                "positionUpdatedAt": row.get("position_updated_at"),
            }
            for row in assist_candidates
        ],
    }
    if include_diverse:
        response["diverseZones"] = diverse_zones
    if nearest is not None:
        response["nearest"] = nearest
    return response


@app.get("/api/radar/assist-trail/{turf_user_id}")
def radar_assist_trail(turf_user_id: int, request: Request):
    current_user = get_current_user(request)
    if turf_user_id <= 0:
        raise HTTPException(status_code=400, detail="Invalid Turf user ID")

    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT
                    COALESCE(vp.turf_user_id, ras.candidate_turf_id) AS turf_user_id,
                    COALESCE(vp.turf_name, ras.candidate_name) AS turf_name,
                    vp.latitude AS position_latitude,
                    vp.longitude AS position_longitude,
                    vp.last_seen_at AS position_updated_at,
                    previous_zone.id AS previous_zone_id,
                    previous_zone.name AS previous_zone_name,
                    previous_zone.latitude AS previous_zone_latitude,
                    previous_zone.longitude AS previous_zone_longitude,
                    rt.previous_taken_at,
                    latest_zone.id AS latest_zone_id,
                    latest_zone.name AS latest_zone_name,
                    latest_zone.latitude AS latest_zone_latitude,
                    latest_zone.longitude AS latest_zone_longitude,
                    rt.latest_taken_at
                FROM users u
                LEFT JOIN visible_players vp
                    ON vp.turf_user_id = %s
                   AND vp.last_seen_at >= NOW() - INTERVAL '5 minutes'
                   AND vp.last_seen_at <= NOW()
                LEFT JOIN radar_assist_state ras
                    ON ras.user_id = u.id
                   AND ras.candidate_turf_id = %s
                   AND ras.last_seen_at >= NOW() - INTERVAL '5 minutes'
                   AND ras.last_seen_at <= NOW()
                LEFT JOIN player_recent_takes rt
                    ON rt.turf_user_id = COALESCE(
                        vp.turf_user_id,
                        ras.candidate_turf_id
                    )
                LEFT JOIN zones previous_zone
                    ON previous_zone.id = rt.previous_zone_id
                   AND rt.previous_taken_at >= NOW() - INTERVAL '30 minutes'
                   AND rt.previous_taken_at <= NOW()
                LEFT JOIN zones latest_zone
                    ON latest_zone.id = rt.latest_zone_id
                   AND rt.latest_taken_at >= NOW() - INTERVAL '30 minutes'
                   AND rt.latest_taken_at <= NOW()
                WHERE u.id = %s
                  AND u.radar_enabled = TRUE
                  AND u.radar_assists = TRUE
                  AND u.location IS NOT NULL
                  AND u.turf_user_id <> %s
                  AND (vp.turf_user_id IS NOT NULL OR ras.candidate_turf_id IS NOT NULL)
                  AND (
                      vp.turf_user_id IS NULL
                      OR ST_DWithin(vp.location, u.location, u.radius_m)
                  )
                  AND NOT EXISTS (
                      SELECT 1
                      FROM user_assisted_players uap
                      WHERE uap.user_id = u.id
                        AND uap.other_turf_id = %s
                  )
                """,
                (
                    turf_user_id,
                    turf_user_id,
                    current_user["user_id"],
                    turf_user_id,
                    turf_user_id,
                ),
            )
            row = cur.fetchone()

    if not row:
        raise HTTPException(
            status_code=404,
            detail="Assist candidate is no longer available",
        )

    takeovers = []
    for slot in ("previous", "latest"):
        zone_id = row.get(f"{slot}_zone_id")
        taken_at = row.get(f"{slot}_taken_at")
        latitude = row.get(f"{slot}_zone_latitude")
        longitude = row.get(f"{slot}_zone_longitude")
        if (
            zone_id is None
            or taken_at is None
            or latitude is None
            or longitude is None
        ):
            continue
        takeovers.append(
            {
                "zoneId": zone_id,
                "zoneName": row.get(f"{slot}_zone_name"),
                "latitude": latitude,
                "longitude": longitude,
                "takenAt": taken_at,
            }
        )
    takeovers.sort(key=lambda item: item["takenAt"])

    return {
        "player": {
            "turfId": row["turf_user_id"],
            "name": row["turf_name"],
        },
        "takeovers": takeovers,
        "position": (
            {
                "latitude": row["position_latitude"],
                "longitude": row["position_longitude"],
                "updatedAt": row["position_updated_at"],
            }
            if row.get("position_latitude") is not None
            and row.get("position_longitude") is not None
            and row.get("position_updated_at") is not None
            else None
        ),
    }


@app.get("/api/map/explore")
def explore_map(
    request: Request,
    south: float,
    west: float,
    north: float,
    east: float,
    includeDiverse: bool = False,
):
    current_user = get_current_user(request)
    center_latitude, center_longitude = _validate_explore_bounds(
        south,
        west,
        north,
        east,
    )
    zone_bbox, zone_bbox_params = _explore_bbox_predicate(
        "z.location",
        south,
        west,
        north,
        east,
    )
    player_bbox, player_bbox_params = _explore_bbox_predicate(
        "vp.location",
        south,
        west,
        north,
        east,
    )

    zone_category_caps = {
        "unique": EXPLORE_ZONE_CATEGORY_CAP,
        "untaken": EXPLORE_ZONE_CATEGORY_CAP,
        "ftt": EXPLORE_ZONE_CATEGORY_CAP,
        "newArea": EXPLORE_ZONE_CATEGORY_CAP,
        "newRegion": EXPLORE_ZONE_CATEGORY_CAP,
        "newCountry": EXPLORE_ZONE_CATEGORY_CAP,
    }
    if includeDiverse:
        zone_category_caps["diverse"] = EXPLORE_ZONE_CATEGORY_CAP
    diverse_predicate = f"COALESCE(({ROUND_UNIQUE_SQL}), FALSE)" if includeDiverse else "FALSE"
    diverse_join = f"""
        CROSS JOIN (SELECT {ROUND_START_SQL} AS started_at) round_info
        LEFT JOIN user_taken_zones history ON history.user_id = u.id AND history.zone_id = z.id
    """ if includeDiverse else ""
    player_category_caps = {
        "assist": EXPLORE_PLAYER_CATEGORY_CAP,
    }
    zone_counts = {
        category: {"count": 0, "truncated": False}
        for category in zone_category_caps
    }
    player_counts = {
        category: {"count": 0, "truncated": False}
        for category in player_category_caps
    }
    zones_by_id = {}
    players_by_id = {}
    truncated_categories = set()

    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT
                    id,
                    turf_user_id,
                    radar_enabled,
                    radar_unique_players,
                    radar_untaken_zones,
                    radar_assists,
                    radar_nearest
                FROM users
                WHERE id = %s
                """,
                (current_user["user_id"],),
            )
            user = cur.fetchone()
            if not user:
                raise HTTPException(status_code=404, detail="Radar user not found")

            if (
                user["radar_unique_players"]
                or user["radar_untaken_zones"]
                or user["radar_nearest"]
                or includeDiverse
            ):
                zone_query = f"""
                    WITH selected_user AS MATERIALIZED (
                        SELECT
                            id,
                            turf_user_id,
                            radar_unique_players,
                            radar_untaken_zones,
                            radar_nearest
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
                    ),
                    zone_data AS MATERIALIZED (
                        SELECT
                            z.id AS zone_id,
                            z.name,
                            z.latitude,
                            z.longitude,
                            z.is_ftt_candidate,
                            z.area_name,
                            z.region_name,
                            z.current_owner_id,
                            z.current_owner_name,
                            {EFFECTIVE_COUNTRY_SQL} AS effective_country,
                            (
                                u.radar_unique_players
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
                            ) AS unique_owner,
                            (
                                u.radar_untaken_zones
                                AND NOT EXISTS (
                                    SELECT 1
                                    FROM user_taken_zones utz
                                    WHERE utz.user_id = u.id
                                      AND utz.zone_id = z.id
                                )
                            ) AS untaken,
                            (
                                (u.radar_untaken_zones OR u.radar_nearest)
                                AND z.is_ftt_candidate
                            ) AS ftt,
                            (
                                (u.radar_untaken_zones OR u.radar_nearest)
                                AND z.area_id IS NOT NULL
                                AND z.area_name IS NOT NULL
                                AND NOT EXISTS (
                                    SELECT 1
                                    FROM taken_areas ta
                                    WHERE ta.area_id = z.area_id
                                )
                            ) AS new_area,
                            (
                                (u.radar_untaken_zones OR u.radar_nearest)
                                AND z.region_id IS NOT NULL
                                AND z.region_name IS NOT NULL
                                AND NOT EXISTS (
                                    SELECT 1
                                    FROM user_taken_regions utr
                                    WHERE utr.user_id = u.id
                                      AND utr.region_id = z.region_id
                                )
                            ) AS new_region,
                            (
                                (u.radar_untaken_zones OR u.radar_nearest)
                                AND {EFFECTIVE_COUNTRY_SQL} IS NOT NULL
                                AND NOT EXISTS (
                                    SELECT 1
                                    FROM user_taken_countries utc
                                    WHERE utc.user_id = u.id
                                      AND utc.country = {EFFECTIVE_COUNTRY_SQL}
                                )
                            ) AS new_country,
                            {diverse_predicate} AS diverse,
                            {"history.zone_id IS NULL" if includeDiverse else "FALSE"} AS diverse_untaken,
                            ST_Distance(
                                z.location,
                                ST_SetSRID(
                                    ST_MakePoint(%s, %s),
                                    4326
                                )::geography
                            ) AS center_distance_m
                        FROM zones z
                        CROSS JOIN selected_user u
                        {diverse_join}
                        WHERE {zone_bbox}
                          AND (
                              {diverse_predicate}
                              OR
                              (
                                  u.radar_unique_players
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
                              )
                              OR (
                                  u.radar_untaken_zones
                                  AND NOT EXISTS (
                                      SELECT 1
                                      FROM user_taken_zones utz
                                      WHERE utz.user_id = u.id
                                        AND utz.zone_id = z.id
                                  )
                              )
                              OR (
                                  (u.radar_untaken_zones OR u.radar_nearest)
                                  AND (
                                      z.is_ftt_candidate
                                      OR (
                                          z.area_id IS NOT NULL
                                          AND z.area_name IS NOT NULL
                                          AND NOT EXISTS (
                                              SELECT 1
                                              FROM taken_areas ta
                                              WHERE ta.area_id = z.area_id
                                          )
                                      )
                                      OR (
                                          z.region_id IS NOT NULL
                                          AND z.region_name IS NOT NULL
                                          AND NOT EXISTS (
                                              SELECT 1
                                              FROM user_taken_regions utr
                                              WHERE utr.user_id = u.id
                                                AND utr.region_id = z.region_id
                                          )
                                      )
                                      OR (
                                          {EFFECTIVE_COUNTRY_SQL} IS NOT NULL
                                          AND NOT EXISTS (
                                              SELECT 1
                                              FROM user_taken_countries utc
                                              WHERE utc.user_id = u.id
                                                AND utc.country = {EFFECTIVE_COUNTRY_SQL}
                                          )
                                      )
                                  )
                              )
                          )
                    ),
                    category_rows AS (
                        SELECT
                            zd.*,
                            category.category,
                            ROW_NUMBER() OVER (
                                PARTITION BY category.category
                                ORDER BY zd.center_distance_m, zd.zone_id
                            ) AS category_rank,
                            COUNT(*) OVER (
                                PARTITION BY category.category
                            ) AS category_count
                        FROM zone_data zd
                        CROSS JOIN LATERAL (
                            VALUES
                                ('unique', zd.unique_owner),
                                ('untaken', zd.untaken),
                                ('ftt', zd.ftt),
                                ('diverse', zd.diverse),
                                ('newArea', zd.new_area),
                                ('newRegion', zd.new_region),
                                ('newCountry', zd.new_country)
                        ) AS category(category, is_match)
                        WHERE category.is_match
                    )
                    SELECT *
                    FROM category_rows
                    WHERE category_rank <= %s
                    ORDER BY category, category_rank
                """
                cur.execute(
                    zone_query,
                    (
                        user["id"],
                        center_longitude,
                        center_latitude,
                        *zone_bbox_params,
                        EXPLORE_ZONE_CATEGORY_CAP + 1,
                    ),
                )
                for row in cur.fetchall():
                    category = row["category"]
                    cap = zone_category_caps[category]
                    count = int(row["category_count"])
                    zone_counts[category] = {
                        "count": min(count, cap),
                        "truncated": count > cap,
                    }
                    if count > cap:
                        truncated_categories.add(category)
                    if row["category_rank"] > cap:
                        continue

                    zone_id = str(row["zone_id"])
                    feature = zones_by_id.setdefault(
                        zone_id,
                        {
                            "zoneId": row["zone_id"],
                            "name": row["name"],
                            "latitude": row["latitude"],
                            "longitude": row["longitude"],
                            "distanceM": round(row["center_distance_m"]),
                            "currentOwnerName": (
                                row.get("current_owner_name") or str(row["current_owner_id"])
                                if row.get("unique_owner") and row.get("current_owner_id") is not None
                                else None
                            ),
                            "areaName": row["area_name"],
                            "regionName": row["region_name"],
                            "effectiveCountry": row["effective_country"],
                            "properties": {
                                "unique": False,
                                "untaken": False,
                                "ftt": False,
                                "newArea": False,
                                "newRegion": False,
                                "newCountry": False,
                            },
                        },
                    )
                    feature["properties"]["unique"] |= bool(row["unique_owner"])
                    feature["properties"]["untaken"] |= bool(row["untaken"])
                    feature["properties"]["ftt"] |= bool(row["ftt"])
                    if includeDiverse:
                        feature["properties"]["diverse"] = bool(row["diverse"])
                        if category != "diverse":
                            feature["properties"]["existingCategory"] = True
                        # D adds badges, never extra results to an existing category.
                        feature["properties"]["diverseFtt"] = bool(row["is_ftt_candidate"])
                        feature["properties"]["diverseUntaken"] = bool(row["diverse_untaken"])
                    feature["properties"]["newArea"] |= bool(row["new_area"])
                    feature["properties"]["newRegion"] |= bool(row["new_region"])
                    feature["properties"]["newCountry"] |= bool(row["new_country"])

            if user["radar_enabled"] and user["radar_assists"]:
                player_query = f"""
                    WITH selected_user AS MATERIALIZED (
                        SELECT
                            id,
                            turf_user_id,
                            radar_enabled,
                            radar_assists
                        FROM users
                        WHERE id = %s
                    ),
                    player_data AS MATERIALIZED (
                        SELECT
                            vp.turf_user_id,
                            vp.turf_name AS name,
                            vp.latitude,
                            vp.longitude,
                            vp.last_seen_at,
                            (
                                u.radar_enabled
                                AND u.radar_assists
                                AND NOT EXISTS (
                                    SELECT 1
                                    FROM user_assisted_players uap
                                    WHERE uap.user_id = u.id
                                      AND uap.other_turf_id = vp.turf_user_id
                                )
                            ) AS assist,
                            ST_Distance(
                                vp.location,
                                ST_SetSRID(
                                    ST_MakePoint(%s, %s),
                                    4326
                                )::geography
                            ) AS center_distance_m
                        FROM visible_players vp
                        CROSS JOIN selected_user u
                        WHERE vp.turf_user_id <> u.turf_user_id
                          AND vp.last_seen_at >= NOW() - INTERVAL '90 seconds'
                          AND {player_bbox}
                          AND u.radar_assists
                          AND NOT EXISTS (
                              SELECT 1
                              FROM user_assisted_players uap
                              WHERE uap.user_id = u.id
                                AND uap.other_turf_id = vp.turf_user_id
                          )
                    ),
                    category_rows AS (
                        SELECT
                            pd.*,
                            category.category,
                            ROW_NUMBER() OVER (
                                PARTITION BY category.category
                                ORDER BY pd.center_distance_m, pd.turf_user_id
                            ) AS category_rank,
                            COUNT(*) OVER (
                                PARTITION BY category.category
                            ) AS category_count
                        FROM player_data pd
                        CROSS JOIN LATERAL (
                            VALUES ('assist', pd.assist)
                        ) AS category(category, is_match)
                        WHERE category.is_match
                    )
                    SELECT *
                    FROM category_rows
                    WHERE category_rank <= %s
                    ORDER BY category, category_rank
                """
                cur.execute(
                    player_query,
                    (
                        user["id"],
                        center_longitude,
                        center_latitude,
                        *player_bbox_params,
                        EXPLORE_PLAYER_CATEGORY_CAP + 1,
                    ),
                )
                for row in cur.fetchall():
                    category = row["category"]
                    cap = player_category_caps[category]
                    count = int(row["category_count"])
                    player_counts[category] = {
                        "count": min(count, cap),
                        "truncated": count > cap,
                    }
                    if count > cap:
                        truncated_categories.add(category)
                    if row["category_rank"] > cap:
                        continue

                    turf_id = str(row["turf_user_id"])
                    feature = players_by_id.setdefault(
                        turf_id,
                        {
                            "turfId": row["turf_user_id"],
                            "name": row["name"],
                            "latitude": row["latitude"],
                            "longitude": row["longitude"],
                            "lastSeenAt": row["last_seen_at"],
                            "distanceM": round(row["center_distance_m"]),
                            "properties": {
                                "assist": False,
                            },
                        },
                    )
                    feature["properties"]["assist"] |= bool(row["assist"])

    return {
        "zones": list(zones_by_id.values()),
        "players": list(players_by_id.values()),
        "summary": {
            "uniqueZones": zone_counts["unique"],
            "assists": player_counts["assist"],
            "untaken": zone_counts["untaken"],
            "ftt": zone_counts["ftt"],
            **({"diverse": zone_counts["diverse"]} if includeDiverse else {}),
            "newAreas": zone_counts["newArea"],
            "newRegions": zone_counts["newRegion"],
            "newCountries": zone_counts["newCountry"],
        },
        "truncated": bool(truncated_categories),
        "truncatedCategories": sorted(truncated_categories),
        "maxFeatures": (
            EXPLORE_ZONE_CATEGORY_CAP * len(zone_category_caps)
            + EXPLORE_PLAYER_CATEGORY_CAP * len(player_category_caps)
        ),
    }


# ---------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------

@app.get("/api/settings")
def read_settings(request: Request, response: Response):
    current_user = get_current_user(request)
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT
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
                FROM users
                WHERE id = %s
                """,
                (current_user["user_id"],),
            )
            row = cur.fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="Radar user not found")
    response.headers["Cache-Control"] = "no-store"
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

class PushDeviceStatusRequest(BaseModel):
    endpoint: str


@app.post("/api/push/device-status")
def push_device_status(
    payload: PushDeviceStatusRequest, request: Request, response: Response,
):
    current_user = get_current_user(request)
    response.headers["Cache-Control"] = "no-store"
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT EXISTS (
                    SELECT 1 FROM push_subscriptions
                    WHERE user_id = %s AND endpoint = %s
                ) AS registered
                """,
                (current_user["user_id"], payload.endpoint),
            )
            return {"registered": cur.fetchone()["registered"]}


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


register_profile_routes(
    app,
    get_connection,
    get_current_user,
    lambda request: _radar_response(request, include_nearest=True),
)
