from typing import Callable
from fastapi import HTTPException, Request
from pydantic import BaseModel, Field


class UntakenPoint(BaseModel):
    name: str | None = Field(default=None, max_length=120)
    longitude: float = Field(ge=-180, le=180)
    latitude: float = Field(ge=-90, le=90)


class UntakenPreviewRequest(BaseModel):
    regionId: int = Field(gt=0)
    points: list[UntakenPoint] = Field(min_length=1, max_length=10000)


def _preview(cur, region_id: int, points: list[UntakenPoint]):
    cur.execute(
        """
        SELECT
            region_name,
            COALESCE(
                NULLIF(BTRIM(country), ''),
                NULLIF(BTRIM(region_name), '')
            ) AS country,
            COUNT(*) AS zone_count
        FROM zones
        WHERE region_id = %s
        GROUP BY
            region_name,
            COALESCE(
                NULLIF(BTRIM(country), ''),
                NULLIF(BTRIM(region_name), '')
            )
        """,
        (region_id,),
    )
    region = cur.fetchone()
    if not region:
        raise HTTPException(status_code=400, detail="Regionen finns inte i TurfRadar")

    # Match untaken zones primarily by exact name within the selected region.
    # Fall back to the geographic match for exports where the name is missing
    # or does not exactly match TurfRadar's zone name.
    submitted = len(points)
    matched_ids = set()
    unresolved = []

    for point in points:
        match = None

        # 1. Exact zone name within the selected region.
        if point.name:
            cur.execute(
                """
                SELECT id, name
                FROM zones
                WHERE region_id = %s
                  AND name = %s
                LIMIT 1
                """,
                (region_id, point.name),
            )
            match = cur.fetchone()

        # 2. Geographic fallback within 8 metres.
        if not match:
            cur.execute(
                """
                SELECT id, name,
                       ST_Distance(
                           location,
                           ST_SetSRID(ST_MakePoint(%s, %s), 4326)::geography
                       ) AS distance_m
                FROM zones
                WHERE region_id = %s
                  AND ST_DWithin(
                       location,
                       ST_SetSRID(ST_MakePoint(%s, %s), 4326)::geography,
                       8
                  )
                ORDER BY distance_m
                LIMIT 1
                """,
                (
                    point.longitude,
                    point.latitude,
                    region_id,
                    point.longitude,
                    point.latitude,
                ),
            )
            match = cur.fetchone()

        if match:
            matched_ids.add(match["id"])
        else:
            unresolved.append(point.name or f"{point.latitude},{point.longitude}")

    total_zones = region["zone_count"]
    matched = len(matched_ids)
    match_rate = matched / submitted if submitted else 0

    # Only matched untaken zones are safe to subtract automatically. If any
    # Turfa point is unresolved, takenZones remains a provisional estimate and
    # import is blocked until every point is accounted for.
    taken_count = max(0, total_zones - submitted)
    return {
        "regionId": region_id,
        "regionName": region["region_name"],
        "country": region["country"],
        "totalZones": total_zones,
        "submittedUntaken": submitted,
        "matchedUntaken": matched,
        "matchRate": match_rate,
        "takenZones": taken_count,
        "unresolved": unresolved[:25],
        "canImport": matched == submitted,
        "matchedIds": matched_ids,
    }


def register_untaken_import_routes(app, get_connection: Callable, get_current_user: Callable):
    @app.post("/api/import/untaken/preview")
    def preview_untaken(payload: UntakenPreviewRequest, request: Request):
        get_current_user(request)
        with get_connection() as conn:
            with conn.cursor() as cur:
                preview = _preview(cur, payload.regionId, payload.points)
        preview.pop("matchedIds", None)
        return preview

    @app.post("/api/import/untaken")
    def import_untaken(payload: UntakenPreviewRequest, request: Request):
        current_user = get_current_user(request)
        with get_connection() as conn:
            with conn.cursor() as cur:
                preview = _preview(cur, payload.regionId, payload.points)
                if not preview["canImport"]:
                    raise HTTPException(
                        status_code=400,
                        detail=(
                            "Alla otagna zoner måste matchas innan import tillåts. "
                            "Analysera filen och kontrollera de omatchade zonerna."
                        ),
                    )

                untaken_ids = list(preview["matchedIds"])
                cur.execute(
                    """
                    SELECT id
                    FROM zones
                    WHERE region_id = %s
                      AND NOT (id = ANY(%s))
                    """,
                    (payload.regionId, untaken_ids),
                )
                taken_ids = [row["id"] for row in cur.fetchall()]

                cur.executemany(
                    """
                    INSERT INTO user_taken_zones (
                        user_id, zone_id, observed_take_count, source
                    )
                    VALUES (%s, %s, 0, 'imported')
                    ON CONFLICT (user_id, zone_id)
                    DO UPDATE SET source = CASE
                        WHEN user_taken_zones.source = 'observed' THEN 'observed'
                        WHEN user_taken_zones.source = 'manual' THEN 'manual'
                        ELSE 'imported'
                    END
                    """,
                    [(current_user["user_id"], zone_id) for zone_id in taken_ids],
                )

                # A non-empty taken set proves this region and its country have
                # been taken historically. Dates remain NULL because the map has
                # no historical take timestamp.
                if taken_ids:
                    cur.execute(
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
                                WHEN user_taken_regions.source = 'observed' THEN 'observed'
                                WHEN user_taken_regions.source = 'manual' THEN 'manual'
                                ELSE 'imported'
                            END
                        """,
                        (
                            current_user["user_id"], payload.regionId,
                            preview["regionName"],
                        ),
                    )

                    if preview["country"]:
                        cur.execute(
                            """
                            INSERT INTO user_taken_countries (
                                user_id, country, observed_take_count, source
                            )
                            VALUES (%s, %s, 0, 'imported')
                            ON CONFLICT (user_id, country)
                            DO UPDATE SET source = CASE
                                WHEN user_taken_countries.source = 'observed' THEN 'observed'
                                WHEN user_taken_countries.source = 'manual' THEN 'manual'
                                ELSE 'imported'
                            END
                            """,
                            (current_user["user_id"], preview["country"]),
                        )

        return {
            "importedZones": len(taken_ids),
            "regionId": payload.regionId,
            "regionName": preview["regionName"],
            "country": preview["country"],
            "matchRate": preview["matchRate"],
        }
