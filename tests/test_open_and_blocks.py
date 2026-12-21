"""Offline tests of opening projects through the service and of creating blocks from installed libraries. Made-up data only."""
import http.server
import io
import json
import os
import re
import tempfile
import threading
import unittest
import zipfile
from unittest import mock

from gira_gpa_mcp import blocks, client, tools
from gira_gpa_mcp.client import Gpa, GpaError, field
from tests.test_logic import PAGES, ROOT, Base, rec

P1, P2 = "aaaaaaaa-0000-0000-0000-000000000001", "aaaaaaaa-0000-0000-0000-000000000002"


class OpenProject(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        for pid, name, pw in ((P1, "House", "secret-hash"), (P2, "Office", "")):
            open(os.path.join(self.dir.name, pid + ".db"), "w").close()
            with open(os.path.join(self.dir.name, pid + ".mgpa"), "w", encoding="utf-8") as f:
                f.write(f"<conf:EntityName>{name}</conf:EntityName><conf:Password>{pw}</conf:Password>")
        open(os.path.join(self.dir.name, "log.db"), "w").close()
        self.seen = seen = []

        class Manager(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                seen.append((self.path, self.rfile.read(int(self.headers["Content-Length"])).decode()))
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b"<Project><Port>5123</Port></Project>")

            def log_message(self, *a):
                pass
        srv = http.server.HTTPServer(("127.0.0.1", 0), Manager)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        p = mock.patch.dict(os.environ, {"GPA_DB_DIR": self.dir.name, "GPA_MANAGER_PORT": str(srv.server_port)})
        p.start()
        self.addCleanup(p.stop)
        os.environ.pop("GPA_PORT", None)
        self.addCleanup(client._chosen.clear)

    def test_list_does_not_show_the_password(self):
        with mock.patch.object(client, "discover_ports", return_value=[]):
            out = tools.project_list(None)
        self.assertEqual([(p["name"], p["password_protected"], p["open"]) for p in out], [("House", True, False), ("Office", False, False)])
        self.assertNotIn("secret-hash", json.dumps(out))

    def test_open(self):
        self.assertEqual(tools.project_open(Gpa(), "office")["opened"], {"id": P2, "name": "Office", "port": 5123})
        self.assertIn(f"projects/${P2}", self.seen[0][0])
        self.assertIn(f"<conf:EntityId>{P2}</conf:EntityId>", self.seen[0][1])
        with mock.patch.object(client, "discover_ports", return_value=[5000, 5123]):
            self.assertEqual(Gpa().port, 5123)
        with mock.patch.object(client, "discover_ports", return_value=[5000]), self.assertRaisesRegex(GpaError, "no longer served"):
            Gpa().port                                         # must not silently use the other project

    def test_nothing_is_sent_without_confirmation_or_for_unknown_projects(self):
        for args in (("House",), ("Nope",)):
            with self.assertRaises(GpaError):
                tools.project_open(Gpa(), *args)
        with self.assertRaises(GpaError):
            client.open_project("aaaaaaaa-0000-0000-0000-000000000009", "u")
        self.assertEqual(self.seen, [])
        tools.project_open(Gpa(), "House", password_known=True)
        self.assertEqual(len(self.seen), 1)


def port(name, kind="BINARY", order=0, value=None, output=False, is_input=True, shown=True):
    return dict(name=name, type=kind, order=order, shown=shown, output=output, value=value, input=None if output else is_input, allowed=None)


class CreateBlock(Base):
    PORTS = [port("Output", output=True), port("Hold", "TIMESPAN", 2, "00:00:05", is_input=False), port("Input", order=1)]
    FILES = LINK = "/applications/$a/filecontainers"

    def setUp(self):
        super().setUp()
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        for v in ("1.2.9", "1.2.10"):
            d = os.path.join(self.dir.name, "Demo.Nodes", v)
            os.makedirs(os.path.join(d, "Help"))
            nodes = [{"Type": "Demo.Nodes.Wait", "Name": {"en": "Wait a bit"}}, {"Type": "Demo.Nodes.DatapointEvent", "Name": {"en": "In"}},
                     {"Type": "Demo.Nodes.Conv", "Name": {"en": "Convert"}, "IsConverter": True},
                     {"Type": "Demo.Nodes.Left", "Name": {"en": "Right"}}, {"Type": "Demo.Nodes.Right", "Name": {"en": "Left"}},
                     {"Type": "Demo.Nodes.Mux", "Name": {"en": "Mux"}}, {"Type": "Demo.Other.Mux", "Name": {"en": "Mux"}}]
            for name, text in (("Manifest.json", json.dumps({"Assembly": "Demo.dll", "Nodes": nodes})), ("Demo.dll", "x" * 1536), ("Help/en.txt", "h")):
                with open(os.path.join(d, name), "w") as f:
                    f.write(text)
        open(os.path.join(self.dir.name, ".timestamp"), "w").close()
        p = mock.patch.dict(os.environ, {"GPA_LOGIC_NODES_DIR": self.dir.name})
        p.start()
        self.addCleanup(p.stop)
        self.g.LINKS = dict(self.g.LINKS, filecontainers=["logicnodecollection"])
        self.stored = []
        self.g.upload = lambda col, data: self.stored.append((self.g.short(col), data)) or "file1"
        self.describe = mock.patch.object(blocks, "describe", return_value=[dict(type="Demo.Nodes.Wait", error=None, ports=self.PORTS)])
        self.asked = self.describe.start()
        self.addCleanup(self.describe.stop)

    def add(self, block="Wait", **kw):
        return blocks.logic_block_create(self.g, "Alerts", block, 10, 20, True, **kw)

    def test_library_is_added_once(self):
        plan = self.add(dry_run=True)
        self.assertEqual((plan["would_add"]["adds_library"], self.g.log), ("Demo.Nodes 1.2.10", []))
        first = self.add()["added"]
        self.add("wait a bit")
        libs = {i: x for i, x in self.g.data[ROOT + self.FILES].items() if field(x, "FileName") == "Demo.Nodes"}
        self.assertEqual((len(libs), len(self.stored)), (1, 1))
        (cid, lib), = libs.items()
        self.assertEqual((field(lib, "FlashSize"), field(lib, "FileUri")), ("1.5", f"{self.FILES}/${cid}/logicnodecollection/$file1"))
        self.assertEqual(sorted(zipfile.ZipFile(io.BytesIO(self.stored[0][1])).namelist()), ["Demo.dll", "Help/en.txt", "Manifest.json"])
        xml = self.g.data[PAGES + "/$pg/logicnodes"][first["id"]]
        self.assertEqual((field(xml, "FileContainerId"), field(xml, "NodeName")), (cid, "Wait a bit"))
        self.assertEqual([p["name"] for p in tools._ports(xml, "Inputs")], ["Input", "Hold"])
        self.assertEqual(re.findall(r'IsConnected="(\w+)"', xml), ["False", "False"])      # Input and Output, not the setting

    def test_converter_type_is_stored_as_a_normal_block(self):
        self.asked.return_value = [dict(type="Demo.Nodes.Conv", error=None, ports=self.PORTS)]
        xml = self.g.data[PAGES + "/$pg/logicnodes"][self.add("Conv")["added"]["id"]]
        self.assertEqual(field(xml, "IsConverter"), "False")

    def test_failed_upload_leaves_no_library_behind(self):
        def fail(*a):
            raise GpaError("no")
        self.g.upload = fail
        before = dict(self.g.data[ROOT + self.FILES])
        with self.assertRaises(GpaError):
            self.add()
        self.assertEqual(self.g.data[ROOT + self.FILES], before)

    def test_version_of_the_project_is_used(self):
        self.g.data[ROOT + self.FILES]["lib9"] = rec("FileContainer", "f", FileName="Demo.Nodes", FileVersion="1.2.9")
        self.add()
        self.assertEqual(self.asked.call_args[0][0][0]["version"], "1.2.9")
        self.g.data[ROOT + self.FILES]["lib9"] = rec("FileContainer", "f", FileName="Demo.Nodes", FileVersion="1.1.0")
        with self.assertRaisesRegex(GpaError, "not installed"):
            self.add()

    def test_refusals(self):
        with self.assertRaisesRegex(GpaError, "logic_node_add"):
            self.add("DatapointEvent")
        with self.assertRaisesRegex(GpaError, "no installed"):
            self.add("Nope")
        with self.assertRaisesRegex(GpaError, "Demo.Nodes.Mux.*Demo.Other.Mux"):
            self.add("Mux")
        for want, got in (("Demo.Other.Mux", "Demo.Other.Mux"), ("Left", "Demo.Nodes.Left"), ("Convert", "Demo.Nodes.Conv")):
            self.assertEqual(blocks._pick(blocks.libraries(), want)[1], got)
        self.asked.return_value = [dict(type="Demo.Nodes.Wait", error="Hold=x: bad", ports=[])]
        with self.assertRaisesRegex(GpaError, "Hold=x"):
            self.add(values={"Hold": "x"})
        os.environ["GPA_MCP_READONLY"] = "1"
        self.addCleanup(os.environ.pop, "GPA_MCP_READONLY", None)
        self.asked.return_value = [dict(type="Demo.Nodes.Wait", error=None, ports=self.PORTS)]
        with self.assertRaisesRegex(GpaError, "read-only"):
            self.add()
        self.assertEqual(self.g.log, [])


if __name__ == "__main__":
    unittest.main()
