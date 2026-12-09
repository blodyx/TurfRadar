import unittest
from unittest.mock import MagicMock, patch

from fastapi import HTTPException, Response

from app import api


class PushDeviceStatusTests(unittest.TestCase):
    def test_device_lookup_uses_authenticated_user_and_does_not_cache(self):
        response = Response()
        endpoint = "https://example.test/device"
        with (
            patch.object(api, "get_current_user", return_value={"user_id": 7}),
            patch.object(api, "get_connection") as connect,
        ):
            cursor = MagicMock()
            connect.return_value.__enter__.return_value.cursor.return_value.__enter__.return_value = cursor
            cursor.fetchone.return_value = {"registered": False}
            result = api.push_device_status(api.PushDeviceStatusRequest(endpoint=endpoint), object(), response)
        self.assertEqual(result, {"registered": False})
        sql, params = cursor.execute.call_args.args
        self.assertIn("WHERE user_id = %s AND endpoint = %s", sql)
        self.assertEqual(params, (7, endpoint))
        self.assertEqual(response.headers["cache-control"], "no-store")

    def test_unauthenticated_lookup_does_not_access_the_database(self):
        with (
            patch.object(api, "get_current_user", side_effect=HTTPException(401)),
            patch.object(api, "get_connection") as connect,
        ):
            with self.assertRaises(HTTPException):
                api.push_device_status(api.PushDeviceStatusRequest(endpoint="https://example.test/device"),
                                       object(), Response())
        connect.assert_not_called()
