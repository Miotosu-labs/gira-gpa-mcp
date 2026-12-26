"""What a tool call must not get: a masked value by guessing, or a copy of the project where it likes."""
import os
import unittest
from types import SimpleNamespace
from unittest import mock

from gira_gpa_mcp import tools
from gira_gpa_mcp.client import GpaError

USER = "<conf:User><conf:EntityName>Installer</conf:EntityName><conf:PinCode>4711</conf:PinCode></conf:User>"


class FakeGpa:
    def __init__(self):
        self.backups = []

    def get(self, path):
        return "<feed/>"

    def records(self, path):
        return [SimpleNamespace(id="u1", type="User", name="Installer", links={}, xml=USER)]

    def project(self):
        return SimpleNamespace(id="p1")

    def backup(self, folder):
        self.backups.append(folder)
        return os.path.join(folder, "gpa.db")


class GuardTest(unittest.TestCase):
    def test_search_does_not_reveal_a_masked_value(self):
        g = FakeGpa()
        self.assertEqual(tools.record_list(g, "users", search="installer")["count"], 1)
        for guess in ("4711", "47", ">4"):
            self.assertEqual(tools.record_list(g, "users", search=guess)["count"], 0, guess)

    def test_the_call_cannot_choose_the_backup_folder(self):
        self.assertNotIn("target_dir", tools.TOOLS["backup_create"]["schema"]["properties"])
        g = FakeGpa()
        with self.assertRaises(TypeError):
            tools.backup_create(g, target_dir="//server/share")
        with mock.patch.dict(os.environ, {"GPA_MCP_BACKUP_DIR": "chosen-by-the-owner"}):
            os.environ.pop("GPA_MCP_READONLY", None)
            tools.backup_create(g)
        self.assertEqual(g.backups, ["chosen-by-the-owner"])

    def test_read_only_writes_no_backup(self):
        g = FakeGpa()
        with mock.patch.dict(os.environ, {"GPA_MCP_READONLY": "1"}), self.assertRaises(GpaError):
            tools.backup_create(g)
        self.assertEqual(g.backups, [])


if __name__ == "__main__":
    unittest.main()
