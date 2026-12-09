import sqlite3
import unittest
from unittest.mock import MagicMock, Mock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import admin


class AdminViewsTests(unittest.TestCase):
    def setUp(self):
        self.connect = MagicMock()
        self.user = Mock(return_value={'turf_user_id': next(iter(admin.ADMIN_TURF_USER_IDS))})
        self.cursor = self.connect.return_value.__enter__.return_value.cursor.return_value.__enter__.return_value
        app = FastAPI()
        admin.register_admin_routes(app, self.connect, self.user)
        self.client = TestClient(app)

    def test_overview_never_loads_players(self):
        with patch.object(admin, 'fetch_overview', return_value={'activity': {'users': 4}}):
            response = self.client.get('/api/admin/status?view=overview')
        self.assertEqual(response.json(), {'activity': {'users': 4}})
        self.assertEqual(response.headers['cache-control'], 'no-store')
        self.cursor.execute.assert_not_called()

    def test_players_never_loads_overview(self):
        self.cursor.fetchall.return_value = [{'turf_name': 'Test'}]
        with patch.object(admin, 'fetch_overview') as overview:
            response = self.client.get('/api/admin/status?view=players')
        self.assertEqual(response.json(), {'users': [{'turf_name': 'Test'}]})
        self.cursor.execute.assert_called_once_with(admin.PLAYERS_SQL)
        overview.assert_not_called()

    def test_both_views_require_admin(self):
        self.user.return_value = {'turf_user_id': -1}
        for view in ('overview', 'players'):
            self.assertEqual(self.client.get(f'/api/admin/status?view={view}').status_code, 403)
        self.connect.assert_not_called()

    def test_activity_counts_accounts_not_rows_or_observed_history(self):
        db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        db.executescript('''
            CREATE TABLE users (id INTEGER);
            CREATE TABLE user_sessions (user_id INTEGER, last_seen_at TEXT);
            CREATE TABLE turfa_taken_players (user_id INTEGER);
            CREATE TABLE user_taken_zones (user_id INTEGER, source TEXT);
            CREATE TABLE user_assisted_players (user_id INTEGER, source TEXT);
            INSERT INTO users VALUES (1), (2), (3), (4);
            INSERT INTO user_sessions VALUES (1, datetime('now')), (1, datetime('now')),
                (2, datetime('now', '-8 days')), (3, datetime('now', '-6 days'));
            INSERT INTO turfa_taken_players VALUES (1), (1), (3);
            INSERT INTO user_taken_zones VALUES (1, 'imported'), (1, 'imported'), (2, 'observed'), (3, 'manual');
            INSERT INTO user_assisted_players VALUES (1, 'manual'), (1, 'manual'), (2, 'observed'), (4, 'manual');
        ''')
        sql = admin.ACTIVITY_SQL.replace("NOW() - INTERVAL '168 hours'", "datetime('now', '-168 hours')")
        self.assertEqual(db.execute(sql).fetchone(), (4, 2, 2, 1, 2))
        db.execute('DELETE FROM users')
        self.assertEqual(db.execute(sql).fetchone(), (0, 0, 0, 0, 0))
