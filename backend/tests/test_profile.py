import unittest
from unittest.mock import Mock

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from app.profile import PAGE_SIZE, register_profile_routes


class Cursor:
    def __init__(self):
        self.queries = []
        self.row = dict.fromkeys(
            ("zones", "areas", "regions", "countries", "players", "assists"), 0
        )
        self.rows = []

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def execute(self, query, params):
        self.queries.append((query, params))

    def fetchone(self):
        return self.row

    def fetchall(self):
        return self.rows

    def cursor(self):
        return self


class ProfileTests(unittest.TestCase):
    def setUp(self):
        self.cursor = Cursor()
        self.connection = Mock(return_value=self.cursor)
        self.user = Mock(return_value={
            "user_id": 7, "turf_user_id": 42, "turf_name": "TestUser",
        })
        self.nearest = Mock(return_value={
            "user": {"name": "TestUser"}, "nearest": {"ftt": None},
        })
        app = FastAPI()
        register_profile_routes(app, self.connection, self.user, self.nearest)
        self.client = TestClient(app)

    def test_summary_is_scoped_to_session_and_does_not_run_nearest(self):
        response = self.client.get("/api/profile?user_id=999")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["cache-control"], "no-store")
        self.assertEqual(response.json()["user"]["turfUserId"], 42)
        self.assertEqual(response.json()["pageSize"], 50)
        self.assertEqual(len(self.cursor.queries), 1)
        self.assertEqual(self.cursor.queries[0][1], {"user_id": 7})
        self.nearest.assert_not_called()

    def test_history_is_paged_and_scoped_for_every_category(self):
        self.cursor.rows = [{"id": n, "name": str(n)} for n in range(PAGE_SIZE + 1)]
        for category in ("zones", "areas", "regions", "countries", "players", "assists"):
            response = self.client.get(f"/api/profile/history/{category}?offset=50&user_id=999")
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.headers["cache-control"], "no-store")
            self.assertEqual(len(response.json()["items"]), PAGE_SIZE)
            self.assertEqual(response.json()["nextOffset"], 100)
            query, params = self.cursor.queries[-1]
            self.assertEqual(params, {"user_id": 7, "limit": 51, "offset": 50})
            self.assertIn("%(user_id)s", query)
            self.assertNotRegex(query.upper(), r"\b(UPDATE|DELETE|INSERT|CREATE|DROP)\b")
        self.nearest.assert_not_called()

    def test_last_page_and_empty_history(self):
        response = self.client.get("/api/profile/history/zones")
        self.assertEqual(response.json(), {"items": [], "nextOffset": None})
        self.cursor.rows = [{"id": n} for n in range(50)]
        response = self.client.get("/api/profile/history/zones")
        self.assertEqual(len(response.json()["items"]), 50)
        self.assertIsNone(response.json()["nextOffset"])

    def test_invalid_category_or_offset_never_touches_database(self):
        for path, status in (
            ("/api/profile/history/not-a-category", 404),
            ("/api/profile/history/zones?offset=-1", 400),
            ("/api/profile/history/zones?offset=2147483648", 400),
            ("/api/profile/history/zones?offset=bad", 422),
        ):
            self.assertEqual(self.client.get(path).status_code, status)
        self.connection.assert_not_called()

    def test_nearest_is_only_loaded_by_explicit_endpoint(self):
        response = self.client.get("/api/profile/nearest")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["cache-control"], "no-store")
        self.nearest.assert_called_once()
        self.connection.assert_not_called()

    def test_no_position_does_not_break_history(self):
        self.nearest.side_effect = HTTPException(409, "No known position")
        self.assertEqual(self.client.get("/api/profile/nearest").status_code, 409)
        self.assertEqual(self.client.get("/api/profile").status_code, 200)

    def test_summary_and_history_reject_an_unauthenticated_session(self):
        self.user.side_effect = HTTPException(401, "Not authenticated")
        for path in ("/api/profile", "/api/profile/history/zones"):
            self.assertEqual(self.client.get(path).status_code, 401)
        self.connection.assert_not_called()

    def test_nearest_propagates_authentication_failure(self):
        self.nearest.side_effect = HTTPException(401, "Not authenticated")
        self.assertEqual(self.client.get("/api/profile/nearest").status_code, 401)


if __name__ == "__main__":
    unittest.main()
