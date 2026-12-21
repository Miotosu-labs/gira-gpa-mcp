"""Offline tests (no Project Assistant needed): python -m unittest discover tests"""
import re
import unittest
from pathlib import Path
from unittest import mock

from gira_gpa_mcp import tools
from gira_gpa_mcp.client import Gpa, Record, field, set_field, redact, ga_to_int, ga_to_text, GpaError
from gira_gpa_mcp.tools import _set_port_attr, _ports, _function_params, _logical, TOOLS
from gira_gpa_mcp import server

DP = ('<conf:KnxDataPoint xmlns:conf="http://service.schema.gira.de/configuration"><conf:EntityId>a</conf:EntityId>'
      '<conf:EntityName>Hall &amp; stairs</conf:EntityName><conf:ReadGroupAddress>0</conf:ReadGroupAddress>'
      '<conf:WriteGroupAddress>3102</conf:WriteGroupAddress><conf:ListenerGroupAddresses /></conf:KnxDataPoint>')
NODE = ('<conf:LogicNode xmlns:conf="x"><conf:Inputs><conf:Parameter Type="datapoint" EntityId="/a/$b" Name="datapoint" />'
        '<conf:Parameter IsNull="FALSE" Value="900" Name="Lower" EffectivePortType="FLOAT" /></conf:Inputs>'
        '<conf:Outputs><conf:Parameter Name="Output" IsVisible="True" EffectivePortType="FLOAT" /></conf:Outputs></conf:LogicNode>')


class Helpers(unittest.TestCase):
    def test_group_addresses(self):
        self.assertEqual(ga_to_int("1/4/30"), 3102)
        self.assertEqual(ga_to_text(3102), "1/4/30")
        self.assertEqual(ga_to_int(""), 0)
        self.assertIsNone(ga_to_text("0"))
        for bad in ("1/4", "32/0/0", "1/8/0", "1/1/256"):
            with self.assertRaises((GpaError, ValueError)):
                ga_to_int(bad)

    def test_fields(self):
        self.assertEqual(field(DP, "EntityName"), "Hall & stairs")
        self.assertEqual(field(DP, "ListenerGroupAddresses"), "")
        self.assertIsNone(field(DP, "Nope"))
        x = set_field(DP, "EntityName", "A < B")
        self.assertIn("<conf:EntityName>A &lt; B</conf:EntityName>", x)
        self.assertIn("<conf:ListenerGroupAddresses></conf:ListenerGroupAddresses>", set_field(DP, "ListenerGroupAddresses", ""))
        with self.assertRaises(GpaError):
            set_field(DP, "Nope", 1)

    def test_secrets_are_masked(self):
        x = '<conf:User><conf:Password>hunter2</conf:Password><conf:PinCode>1234</conf:PinCode><conf:EmailAddress ParameterSet="SDA">a@b.c</conf:EmailAddress></conf:User>'
        r = redact(x)
        for secret in ("hunter2", "1234", "a@b.c"):
            self.assertNotIn(secret, r)

    def test_record(self):
        e = ('<entry><id>abc</id><link rel="edit" href="http://h/p/$abc" /><link qname="logicnodes" rel="related" '
             f'type="application/atom+xml;type=feed" href="p/$abc/logicnodes" /><content type="application/xml">{DP}</content>'
             '<etag xmlns="x">7</etag></entry>')
        r = Record(e)
        self.assertEqual((r.id, r.etag, r.type, r.name), ("abc", "7", "KnxDataPoint", "Hall & stairs"))
        self.assertEqual(r.links, {"logicnodes": "p/$abc/logicnodes"})
        self.assertEqual(r.edit, "http://h/p/$abc")

    def test_logic_ports(self):
        self.assertEqual([p["name"] for p in _ports(NODE, "Inputs")], ["datapoint", "Lower"])
        x = _set_port_attr(NODE, "Inputs", "Lower", "Value", "850")
        self.assertIn('Value="850" Name="Lower"', x)
        y = _set_port_attr(NODE, "Outputs", "Output", "IsConnected", "True")
        self.assertTrue(_ports(y, "Outputs")[0]["connected"])
        self.assertFalse(_ports(y, "Inputs")[1]["connected"])

    def test_function_parameters(self):
        x = ('<conf:ChannelView><conf:FunctionParameters ParameterSet="Visu"><Unit index="3" label="Unit" type="string" '
             'defaultValue="" xmlns="">W</Unit><Description index="4" label="Description" type="string" xmlns="" /></conf:FunctionParameters></conf:ChannelView>')
        p = _function_params(x)
        self.assertEqual(p["Unit"]["value"], "W")
        self.assertEqual(p["Description"]["value"], "")

    def test_logical_name(self):
        self.assertEqual(_logical("Office - CO2 - Above 1000 ppm"), "Office-CO2-Above1000ppm")


class FakeGpa(Gpa):
    """Service stand-in: stores what a POST of an association would store."""
    def __init__(self, self_link=False):
        super().__init__(port=1)
        self.self_link, self.stored, self.bodies = self_link, [], []

    def associations(self, path):
        return list(self.stored)

    def request(self, method, path, body=None, ctype=None):
        if method == "POST":
            self.bodies.append(body)
            uid = "own" if self.self_link else "target"
            self.stored.append(dict(uid="a1", selfurl="p/$a1", ends=[dict(uid="own"), dict(uid=uid)]))
            return 201, {}, ""
        self.stored.clear()
        return 200, {}, ""


class Links(unittest.TestCase):
    REC = Record('<entry><id>own</id><link qname="trades" uaid="tr2cv" rel="related" '
                 'type="application/xml;type=associations" href="p/$own/trades" /></entry>')

    def test_only_the_other_record_is_named(self):
        g = FakeGpa()
        g.associate(self.REC, "trades", "p/$target", "typedelement", "target")
        self.assertEqual(g.bodies[0].count("<End "), 1)
        self.assertIn('uaid="tr2cv"', g.bodies[0])
        self.assertIn('uid="target"', g.bodies[0])

    def test_wrong_link_is_removed_and_reported(self):
        g = FakeGpa(self_link=True)
        with self.assertRaises(GpaError):
            g.associate(self.REC, "trades", "p/$target", "typedelement", "target")
        self.assertEqual(g.stored, [])

    def test_rename_keeps_logical_name(self):
        rec = Record(f'<entry><id>a</id><content type="application/xml">{DP.replace("</conf:EntityName>", "</conf:EntityName><conf:LogicalName>Hall</conf:LogicalName>")}</content></entry>')
        sent = []
        g = FakeGpa()
        g.update = lambda r, xml: sent.append(xml)
        with mock.patch.object(tools, "_find_datapoint", return_value=(None, rec)), mock.patch.object(tools, "_guard", return_value={}):
            tools.datapoint_update(g, "a", name="New name")
        self.assertEqual((field(sent[0], "EntityName"), field(sent[0], "LogicalName")), ("New name", "Hall"))


class Protocol(unittest.TestCase):
    def test_initialize_and_list(self):
        r = server.handle({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2024-11-05"}})
        self.assertEqual(r["protocolVersion"], "2024-11-05")
        tools = server.handle({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})["tools"]
        self.assertEqual({t["name"] for t in tools}, set(TOOLS))
        for t in tools:
            self.assertEqual(t["annotations"]["readOnlyHint"], not TOOLS[t["name"]]["write"])
        self.assertIsNone(server.handle({"jsonrpc": "2.0", "method": "notifications/initialized"}))

    def test_bad_arguments_are_refused_before_any_request(self):
        r = server.handle({"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "function_get", "arguments": {}}})
        self.assertTrue(r["isError"])
        r = server.handle({"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "gpa_status", "arguments": {"x": 1}}})
        self.assertTrue(r["isError"])


class Docs(unittest.TestCase):
    def test_readme_names_every_tool_and_setting(self):
        root = Path(__file__).resolve().parent.parent
        readme = (root / "README.md").read_text(encoding="utf-8")
        self.assertEqual([n for n in TOOLS if f"`{n}`" not in readme], [])
        code = "".join(p.read_text(encoding="utf-8") for p in (root / "gira_gpa_mcp").rglob("*.py"))
        settings = set(re.findall(r"\b(?:GPA_MCP|GPA|GIRA)_[A-Z_]+[A-Z]\b", code)) - {"GPA_PORT_ERRORS"}
        self.assertEqual([n for n in sorted(settings) if n not in readme], [])


if __name__ == "__main__":
    unittest.main()
