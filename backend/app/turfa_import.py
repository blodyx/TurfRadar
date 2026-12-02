from datetime import datetime
from typing import Callable
from html.parser import HTMLParser
from urllib.parse import urlencode

import httpx
from fastapi import HTTPException, Request
from pydantic import BaseModel, Field


MAX_IMPORT_ROWS = 3500
GEOGRAPHY_HISTORY_URL = "https://turf.lundkvist.com/"


class _TakenZoneParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self._in_taken_row = False
        self._in_first_cell = False
        self._in_anchor = False
        self._anchor_parts = []
        self.taken_zones = []

    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        if tag == "tr" and "takenZone" in attributes.get("class", "").split():
            self._in_taken_row = True
            self._in_first_cell = False
            self._anchor_parts = []
        elif self._in_taken_row and tag == "td" and not self._in_first_cell:
            self._in_first_cell = True
        elif self._in_taken_row and self._in_first_cell and tag == "a":
            self._in_anchor = True
            self._anchor_parts = []

    def handle_data(self, data):
        if self._in_anchor:
            self._anchor_parts.append(data)

    def handle_endtag(self, tag):
        if tag == "a" and self._in_anchor:
            name = "".join(self._anchor_parts).strip()
            if name:
                self.taken_zones.append(name)
            self._in_anchor = False
        elif tag == "tr" and self._in_taken_row:
            self._in_taken_row = False
            self._in_first_cell = False


class TurfaImportRow(BaseModel):
    name: str = Field(
        min_length=1,
        max_length=80,
    )

    takes: int = Field(
        gt=0,
        le=1_000_000,
    )

    firstTake: datetime | None = None


class TurfaImportRequest(BaseModel):
    rows: list[TurfaImportRow]


def _normalize_name(name: str) -> str:
    return " ".join(
        name.strip().split()
    ).casefold()


def _effective_country(country, region_name):
    for value in (country, region_name):
        if isinstance(value, str):
            value = value.strip()
            if value:
                return value
    return None


def register_turfa_import_routes(
    app,
    get_connection: Callable,
    get_current_user: Callable,
):
    @app.get("/api/import/turfa/status")
    def turfa_import_status(
        request: Request,
    ):
        current_user = get_current_user(
            request
        )

        with get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT
                        COUNT(*) AS imported_players,

                        COALESCE(
                            SUM(take_count),
                            0
                        ) AS imported_takes,

                        COUNT(*) FILTER (
                            WHERE opponent_turf_id
                            IS NOT NULL
                        ) AS matched_ids,

                        MAX(imported_at)
                            AS last_imported_at

                    FROM turfa_taken_players

                    WHERE user_id = %s
                    """,
                    (
                        current_user[
                            "user_id"
                        ],
                    ),
                )

                row = cur.fetchone()

                cur.execute(
                    """
                    SELECT
                        COUNT(*) AS total_assists,
                        COUNT(DISTINCT assisted_turfer_id)
                            AS unique_assisted_turfers,
                        COUNT(DISTINCT zone_id)
                            AS unique_assist_zones,
                        MIN(assisted_at) AS first_observed_assist_at,
                        MAX(assisted_at) AS latest_assist_at
                    FROM user_assists
                    WHERE user_id = %s
                    """,
                    (current_user["user_id"],),
                )
                assist_summary = cur.fetchone()

                cur.execute(
                    """
                    SELECT
                        COUNT(*) AS total_assisted_players,
                        COUNT(*) FILTER (
                            WHERE assist_count > 0
                        ) AS observed_relations,
                        COUNT(*) FILTER (
                            WHERE source = 'manual'
                        ) AS manual_relations,
                        MAX(last_assist_at) FILTER (
                            WHERE assist_count > 0
                        ) AS last_observed_assist_at
                    FROM user_assisted_players
                    WHERE user_id = %s
                    """,
                    (current_user["user_id"],),
                )
                relation_summary = cur.fetchone()

                cur.execute(
                    """
                    SELECT
                        ua.assisted_at,
                        ua.zone_id,
                        z.name AS zone_name,
                        ua.assisted_turfer_id,
                        ua.assisted_turfer_name
                    FROM user_assists ua
                    JOIN zones z
                        ON z.id = ua.zone_id
                    WHERE ua.user_id = %s
                    ORDER BY ua.assisted_at DESC, ua.id DESC
                    LIMIT 25
                    """,
                    (current_user["user_id"],),
                )
                recent_assists = cur.fetchall()

        return {
            "importedPlayers":
                row["imported_players"],

            "importedTakes":
                row["imported_takes"],

            "matchedIds":
                row["matched_ids"],

            "lastImportedAt":
                row["last_imported_at"],

            "assists": {
                "summary": {
                    "totalAssists":
                        assist_summary["total_assists"],
                    "uniqueAssistedTurfers":
                        assist_summary["unique_assisted_turfers"],
                    "uniqueAssistZones":
                        assist_summary["unique_assist_zones"],
                    "totalAssistedPlayers":
                        relation_summary["total_assisted_players"],
                    "observedRelations":
                        relation_summary["observed_relations"],
                    "manualRelations":
                        relation_summary["manual_relations"],
                    "lastObservedAssistAt":
                        relation_summary["last_observed_assist_at"],
                    "firstObservedAssistAt":
                        assist_summary["first_observed_assist_at"],
                    "latestAssistAt":
                        assist_summary["latest_assist_at"],
                },
                "recentAssists": recent_assists,
            },
        }

    @app.post("/api/import/geography/load")
    def load_geography_history(
        request: Request,
    ):
        current_user = get_current_user(
            request
        )
        turf_name = current_user[
            "turf_name"
        ]
        if not turf_name:
            raise HTTPException(
                status_code=400,
                detail="Användarnamnet saknas.",
            )

        params = urlencode(
            {
                "user": turf_name,
                "country": "#ALLA#",
                "region": "#ALLA#",
                "city": "#ALLA#",
            }
        )
        try:
            response = httpx.get(
                f"{GEOGRAPHY_HISTORY_URL}?{params}",
                timeout=30.0,
                headers={
                    "User-Agent":
                        "TurfRadar geography history importer"
                },
            )
            response.raise_for_status()
        except httpx.HTTPError as error:
            raise HTTPException(
                status_code=502,
                detail=(
                    "Kunde inte hämta historik "
                    "från Lundkvist."
                ),
            ) from error

        parser = _TakenZoneParser()
        parser.feed(response.text)
        submitted_names = list(
            dict.fromkeys(parser.taken_zones)
        )

        with get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT id, name, region_id, region_name, country
                    FROM zones
                    WHERE name = ANY(%s)
                    """,
                    (submitted_names,),
                )
                matched_zones = cur.fetchall()

                matched_ids = [
                    row["id"]
                    for row in matched_zones
                ]
                matched_name_set = set(
                    row["name"]
                    for row in matched_zones
                )
                unmatched_names = [
                    name
                    for name in submitted_names
                    if name not in matched_name_set
                ]

                if matched_ids:
                    cur.execute(
                        """
                        DELETE FROM user_taken_zones
                        WHERE user_id = %s
                          AND source = 'imported'
                          AND NOT (zone_id = ANY(%s))
                        """,
                        (
                            current_user["user_id"],
                            matched_ids,
                        ),
                    )
                else:
                    cur.execute(
                        """
                        DELETE FROM user_taken_zones
                        WHERE user_id = %s
                          AND source = 'imported'
                        """,
                        (
                            current_user["user_id"],
                        ),
                    )

                cur.executemany(
                    """
                    INSERT INTO user_taken_zones (
                        user_id, zone_id, observed_take_count, source
                    )
                    VALUES (%s, %s, 0, 'imported')
                    ON CONFLICT (user_id, zone_id)
                    DO UPDATE SET source = CASE
                        WHEN user_taken_zones.source = 'observed'
                            THEN 'observed'
                        WHEN user_taken_zones.source = 'manual'
                            THEN 'manual'
                        ELSE 'imported'
                    END
                    """,
                    [
                        (
                            current_user["user_id"],
                            zone_id,
                        )
                        for zone_id in matched_ids
                    ],
                )

                regions = {}
                countries = set()
                for zone in matched_zones:
                    if zone["region_id"] is not None:
                        regions[
                            zone["region_id"]
                        ] = zone["region_name"]
                    country = _effective_country(
                        zone["country"],
                        zone["region_name"],
                    )
                    if country:
                        countries.add(country)

                region_ids = list(regions)
                if region_ids:
                    cur.execute(
                        """
                        DELETE FROM user_taken_regions
                        WHERE user_id = %s
                          AND source = 'imported'
                          AND NOT (region_id = ANY(%s))
                        """,
                        (
                            current_user["user_id"],
                            region_ids,
                        ),
                    )
                else:
                    cur.execute(
                        """
                        DELETE FROM user_taken_regions
                        WHERE user_id = %s
                          AND source = 'imported'
                        """,
                        (
                            current_user["user_id"],
                        ),
                    )

                cur.executemany(
                    """
                    INSERT INTO user_taken_regions (
                        user_id, region_id, region_name,
                        observed_take_count, source
                    )
                    VALUES (%s, %s, %s, 0, 'imported')
                    ON CONFLICT (user_id, region_id)
                    DO UPDATE SET
                        region_name = EXCLUDED.region_name,
                        source = CASE
                            WHEN user_taken_regions.source = 'observed'
                                THEN 'observed'
                            WHEN user_taken_regions.source = 'manual'
                                THEN 'manual'
                            ELSE 'imported'
                        END
                    """,
                    [
                        (
                            current_user["user_id"],
                            region_id,
                            region_name,
                        )
                        for region_id, region_name in regions.items()
                    ],
                )

                country_names = list(countries)
                if country_names:
                    cur.execute(
                        """
                        DELETE FROM user_taken_countries
                        WHERE user_id = %s
                          AND source = 'imported'
                          AND NOT (country = ANY(%s))
                        """,
                        (
                            current_user["user_id"],
                            country_names,
                        ),
                    )
                else:
                    cur.execute(
                        """
                        DELETE FROM user_taken_countries
                        WHERE user_id = %s
                          AND source = 'imported'
                        """,
                        (
                            current_user["user_id"],
                        ),
                    )

                cur.executemany(
                    """
                    INSERT INTO user_taken_countries (
                        user_id, country, observed_take_count, source
                    )
                    VALUES (%s, %s, 0, 'imported')
                    ON CONFLICT (user_id, country)
                    DO UPDATE SET source = CASE
                        WHEN user_taken_countries.source = 'observed'
                            THEN 'observed'
                        WHEN user_taken_countries.source = 'manual'
                            THEN 'manual'
                        ELSE 'imported'
                    END
                    """,
                    [
                        (
                            current_user["user_id"],
                            country,
                        )
                        for country in country_names
                    ],
                )

        return {
            "turfName": turf_name,
            "submittedTakenZones":
                len(submitted_names),
            "matchedZones":
                len(matched_ids),
            "importedRegions":
                len(regions),
            "importedCountries":
                len(countries),
            "unmatchedZones":
                len(unmatched_names),
        }


    @app.post("/api/import/turfa")
    def import_turfa_data(
        payload: TurfaImportRequest,
        request: Request,
    ):
        current_user = get_current_user(
            request
        )

        if not payload.rows:
            raise HTTPException(
                status_code=400,
                detail=(
                    "Ingen Turfa-data "
                    "att importera"
                ),
            )

        if len(payload.rows) > MAX_IMPORT_ROWS:
            raise HTTPException(
                status_code=400,
                detail=(
                    "Importen får innehålla "
                    f"högst {MAX_IMPORT_ROWS} "
                    "turfare"
                ),
            )

        deduplicated = {}

        for row in payload.rows:
            clean_name = " ".join(
                row.name.strip().split()
            )

            key = _normalize_name(
                clean_name
            )

            current = deduplicated.get(
                key
            )

            if (
                current is None
                or row.takes > current.takes
            ):
                deduplicated[key] = (
                    row.model_copy(
                        update={
                            "name":
                                clean_name
                        }
                    )
                )

        rows = list(
            deduplicated.values()
        )

        with get_connection() as conn:
            with conn.cursor() as cur:
                for row in rows:
                    normalized_name = (
                        _normalize_name(
                            row.name
                        )
                    )

                    cur.execute(
                        """
                        INSERT INTO
                            turfa_taken_players (
                                user_id,
                                opponent_name,
                                opponent_name_normalized,
                                take_count,
                                first_take_at,
                                imported_at
                            )
                        VALUES (
                            %s,
                            %s,
                            %s,
                            %s,
                            %s,
                            NOW()
                        )

                        ON CONFLICT (
                            user_id,
                            opponent_name_normalized
                        )

                        DO UPDATE SET
                            opponent_name =
                                EXCLUDED.opponent_name,

                            take_count =
                                EXCLUDED.take_count,

                            first_take_at =
                                EXCLUDED.first_take_at,

                            imported_at =
                                NOW()
                        """,
                        (
                            current_user[
                                "user_id"
                            ],

                            row.name,
                            normalized_name,
                            row.takes,
                            row.firstTake,
                        ),
                    )

        return {
            "imported": len(rows),
            "submitted": len(rows),
            "unresolvedCount": 0,
            "unresolved": [],
        }
