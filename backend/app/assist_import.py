from typing import Annotated, Callable

from fastapi import HTTPException, Request
from pydantic import BaseModel, Field


AssistName = Annotated[str, Field(max_length=80)]


class AssistImportRequest(BaseModel):
    names: list[AssistName] = Field(min_length=1)


def _normalize_name(name: str) -> str:
    return " ".join(name.strip().split()).casefold()


def register_assist_import_routes(
    app,
    get_connection: Callable,
    get_current_user: Callable,
    lookup_turf_users_by_name: Callable,
):
    @app.post("/api/import/assists")
    def import_assists(payload: AssistImportRequest, request: Request):
        current_user = get_current_user(request)
        unique_names = {}

        for raw_name in payload.names:
            name = " ".join(raw_name.strip().split())
            if not name:
                continue
            unique_names.setdefault(_normalize_name(name), name)

        if not unique_names:
            raise HTTPException(
                status_code=400,
                detail="Ange minst ett spelarnamn att importera",
            )

        players_by_name = lookup_turf_users_by_name(
            list(unique_names.values())
        )
        resolved_players = {}
        failed_names = []

        for normalized_name, name in unique_names.items():
            player = players_by_name.get(normalized_name)
            if not player:
                failed_names.append(name)
                continue

            try:
                turf_id = int(player.get("id"))
            except (TypeError, ValueError):
                failed_names.append(name)
                continue

            turf_name = player.get("name")
            if (
                turf_id <= 0
                or turf_id == current_user["turf_user_id"]
                or not isinstance(turf_name, str)
                or not turf_name.strip()
            ):
                failed_names.append(name)
                continue

            resolved_players.setdefault(
                turf_id,
                " ".join(turf_name.strip().split()),
            )

        added_count = 0
        already_known_count = 0

        if resolved_players:
            with get_connection() as conn:
                with conn.cursor() as cur:
                    for turf_id, turf_name in resolved_players.items():
                        cur.execute(
                            """
                            INSERT INTO user_assisted_players (
                                user_id,
                                other_turf_id,
                                other_turf_name,
                                assist_count,
                                source
                            )
                            VALUES (%s, %s, %s, 0, 'manual')
                            ON CONFLICT (user_id, other_turf_id)
                            DO NOTHING
                            RETURNING other_turf_id
                            """,
                            (
                                current_user["user_id"],
                                turf_id,
                                turf_name,
                            ),
                        )

                        if cur.fetchone() is None:
                            already_known_count += 1
                            cur.execute(
                                """
                                UPDATE user_assisted_players
                                SET
                                    other_turf_name = %s,
                                    updated_at = NOW()
                                WHERE user_id = %s
                                  AND other_turf_id = %s
                                """,
                                (
                                    turf_name,
                                    current_user["user_id"],
                                    turf_id,
                                ),
                            )
                        else:
                            added_count += 1

        return {
            "submittedCount": len(unique_names),
            "resolvedCount": len(resolved_players),
            "addedCount": added_count,
            "alreadyKnownCount": already_known_count,
            "failedCount": len(failed_names),
            "failedNames": failed_names,
        }
