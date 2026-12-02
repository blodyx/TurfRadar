import unittest

from app.assist_import import AssistImportRequest, register_assist_import_routes


class _FakeApp:
    def __init__(self):
        self.routes = {}

    def post(self, path):
        def register(handler):
            self.routes[path] = handler
            return handler

        return register


class _FakeCursor:
    def __init__(self, relations):
        self.relations = relations
        self.result = None
        self.statements = []

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def execute(self, query, params):
        self.statements.append((query, params))
        if "INSERT INTO user_assisted_players" in query:
            relation = (params[0], params[1])
            if relation in self.relations:
                self.result = None
            else:
                self.relations.add(relation)
                self.result = (params[1],)
        else:
            self.result = None

    def fetchone(self):
        result = self.result
        self.result = None
        return result


class _FakeConnection:
    def __init__(self, relations):
        self.cursor_instance = _FakeCursor(relations)

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def cursor(self):
        return self.cursor_instance


class AssistImportTests(unittest.TestCase):
    def setUp(self):
        self.relations = set()
        self.connection = _FakeConnection(self.relations)
        self.lookups = []
        self.players = {
            "happyf": {"id": 101, "name": "HappyF"},
            "leilar": {"id": 102, "name": "LeiLar"},
            "knallpulver": {"id": 103, "name": "Knallpulver"},
        }
        app = _FakeApp()
        register_assist_import_routes(
            app,
            lambda: self.connection,
            lambda _request: {"user_id": 7, "turf_user_id": 700},
            self.lookup,
        )
        self.import_assists = app.routes["/api/import/assists"]

    def lookup(self, names):
        self.lookups.append(names)
        return {
            candidate.casefold(): self.players[candidate.casefold()]
            for candidate in names
            if candidate.casefold() in self.players
        }

    def test_import_deduplicates_names_and_is_additive(self):
        result = self.import_assists(
            AssistImportRequest(
                names=[" HappyF ", "LeiLar", "Knallpulver", "happyf"]
            ),
            object(),
        )

        self.assertEqual(
            self.lookups,
            [["HappyF", "LeiLar", "Knallpulver"]],
        )
        self.assertEqual(result["submittedCount"], 3)
        self.assertEqual(result["resolvedCount"], 3)
        self.assertEqual(result["addedCount"], 3)
        self.assertEqual(result["alreadyKnownCount"], 0)
        self.assertEqual(result["failedCount"], 0)
        self.assertEqual(self.relations, {(7, 101), (7, 102), (7, 103)})

        self.lookups.clear()
        repeated = self.import_assists(
            AssistImportRequest(names=["happyf"]),
            object(),
        )
        self.assertEqual(self.lookups, [["happyf"]])
        self.assertEqual(repeated["addedCount"], 0)
        self.assertEqual(repeated["alreadyKnownCount"], 1)
        self.assertEqual(self.relations, {(7, 101), (7, 102), (7, 103)})

    def test_unknown_name_does_not_abort_other_names(self):
        result = self.import_assists(
            AssistImportRequest(
                names=["HappyF", "DettaNamnFinnsInte123456"]
            ),
            object(),
        )

        self.assertEqual(result["addedCount"], 1)
        self.assertEqual(
            self.lookups,
            [["HappyF", "DettaNamnFinnsInte123456"]],
        )
        self.assertEqual(result["failedCount"], 1)
        self.assertEqual(result["failedNames"], ["DettaNamnFinnsInte123456"])
        self.assertEqual(self.relations, {(7, 101)})

    def test_import_accepts_more_than_50_names_in_one_lookup(self):
        names = [f"Unknown{i}" for i in range(51)]

        result = self.import_assists(
            AssistImportRequest(names=names),
            object(),
        )

        self.assertEqual(self.lookups, [names])
        self.assertEqual(result["submittedCount"], 51)
        self.assertEqual(result["failedCount"], 51)

    def test_import_is_scoped_to_authenticated_user_and_rejects_self(self):
        self.players["ownname"] = {"id": 700, "name": "OwnName"}
        result = self.import_assists(
            AssistImportRequest(names=["OwnName", "HappyF"]),
            object(),
        )

        self.assertEqual(result["addedCount"], 1)
        self.assertEqual(self.lookups, [["OwnName", "HappyF"]])
        self.assertEqual(result["failedNames"], ["OwnName"])
        self.assertEqual(self.relations, {(7, 101)})
        insert_params = [
            params
            for query, params in self.connection.cursor_instance.statements
            if "INSERT INTO user_assisted_players" in query
        ]
        self.assertEqual(insert_params, [(7, 101, "HappyF")])


if __name__ == "__main__":
    unittest.main()
