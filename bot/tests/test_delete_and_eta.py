import os
import tempfile
import unittest

from app import routing, sitebook


class DeleteAndEtaTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.old = os.environ.get("DATABASE_PATH")
        os.environ["DATABASE_PATH"] = os.path.join(self.folder.name, "operation.db")
        sitebook._cache = None
        from app.database import initialize_database
        initialize_database()

    def tearDown(self):
        if self.old is None:
            os.environ.pop("DATABASE_PATH", None)
        else:
            os.environ["DATABASE_PATH"] = self.old
        sitebook._cache = None
        self.folder.cleanup()

    def test_delete_removes_only_that_row(self):
        before = sitebook.rows()
        target = before[5]
        sitebook.delete_site(target["row"], target["code"])
        after = sitebook.rows()
        expected = [r["code"] for r in before]
        del expected[5]
        self.assertEqual([r["code"] for r in after], expected)
        self.assertEqual(len(list((sitebook.data_dir() / "backups").glob("*.xlsx"))), 1)

    def test_delete_rejects_stale_row(self):
        row = sitebook.rows()[0]
        with self.assertRaises(ValueError):
            sitebook.delete_site(row["row"], "CTG_WRONG9999")

    def test_route_parse(self):
        good = {"code": "Ok", "routes": [{"distance": 5200, "duration": 900}]}
        self.assertEqual(routing.parse(good), (5.2, 15))
        self.assertIsNone(routing.parse({"code": "NoRoute", "routes": []}))


if __name__ == "__main__":
    unittest.main()
