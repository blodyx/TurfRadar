import unittest
from unittest.mock import patch

import httpx
from fastapi import HTTPException

from app.api import TURF_USERS_URL, lookup_turf_users_by_name


class TurfUserLookupTests(unittest.TestCase):
    def test_multiple_names_are_resolved_by_one_request(self):
        response = httpx.Response(
            200,
            json=[
                {"id": 101, "name": "HappyF"},
                {"id": 102, "name": "LeiLar"},
                {"id": 103, "name": "A Different Player"},
            ],
            request=httpx.Request("POST", TURF_USERS_URL),
        )

        with patch("app.api.httpx.post", return_value=response) as post:
            players = lookup_turf_users_by_name(["HappyF", "LeiLar"])

        post.assert_called_once_with(
            TURF_USERS_URL,
            json=[{"name": "HappyF"}, {"name": "LeiLar"}],
            timeout=30.0,
        )
        self.assertEqual(
            players,
            {
                "happyf": {"id": 101, "name": "HappyF"},
                "leilar": {"id": 102, "name": "LeiLar"},
            },
        )

    def test_upstream_http_status_is_included_in_gateway_error(self):
        response = httpx.Response(
            503,
            request=httpx.Request("POST", TURF_USERS_URL),
        )

        with patch("app.api.httpx.post", return_value=response):
            with self.assertRaises(HTTPException) as raised:
                lookup_turf_users_by_name(["HappyF"])

        self.assertEqual(raised.exception.status_code, 502)
        self.assertEqual(
            raised.exception.detail,
            "Turf API request failed: upstream returned HTTP 503",
        )

    def test_timeout_is_reported_as_a_gateway_timeout_cause(self):
        with patch(
            "app.api.httpx.post",
            side_effect=httpx.ReadTimeout("timed out"),
        ):
            with self.assertRaises(HTTPException) as raised:
                lookup_turf_users_by_name(["HappyF"])

        self.assertEqual(raised.exception.status_code, 502)
        self.assertEqual(
            raised.exception.detail,
            "Turf API request failed: request timed out",
        )


if __name__ == "__main__":
    unittest.main()
