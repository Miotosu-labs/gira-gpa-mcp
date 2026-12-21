"""Offline tests of the logic and analysis tools against a small simulated service with made-up data."""
import os
import re
import unittest
import uuid
from unittest import mock

from gira_gpa_mcp import analysis, tools
from gira_gpa_mcp.client import Gpa, GpaError, field

ROOT = "projects/$p"
CH = ROOT + "/projectparts/$x/devices/$d/subdevices/$s/channels/$c"
KNX = CH + "/knxdatapoints"
PAGES = ROOT + "/applications/$a/logic/$l/logicpages"
DEVICE = "11111111-1111-1111-1111-111111111111"
NSX = 'xmlns:conf="http://service.schema.gira.de/configuration"'
TYPES = {"ValueTypeUrn": "de.gira.schema.valuetypes.Float", "ValueSubTypeUrn": "s", "DataPointTypeUrn": "de.gira.schema.datapoints.Float",
         "Min": "0", "Max": "1", "Unit": "", "Resolution": "", "Format": "", "MaxLen": "1", "SizeInBit": "16",
         "DataTypeKnx": "9.x", "DataTypeKnxString": "9.x 2-Byte Float Value"}


def rec(kind, name, **f):
    body = "".join(f"<conf:{k}>{v}</conf:{k}>" for k, v in f.items())
    return f"<conf:{kind} {NSX}><conf:EntityId>0</conf:EntityId><conf:EntityName>{name}</conf:EntityName>{body}</conf:{kind}>"


def point(name, read=0, write=0, **over):
    f = dict(TYPES, LogicalName=name, Enabled="true", Visible="true", Value="", LastValue="", DefaultValue="", ReadOperation="true",
             WriteOperation="true", EventOperation="true", ReadGroupAddress=read, WriteGroupAddress=write, ListenerGroupAddresses="")
    return rec("KnxDataPoint", name, **{**f, **over})


def block(kind, name, dp=None, ins=(), outs=(), x=0):
    p = f'<conf:Parameter Type="datapoint" EntityId="/{KNX.split("/", 2)[2]}/${dp}" Name="datapoint" IsVisible="False" />' if dp else ""

    def port(n, on, extra=""):
        return f'<conf:Parameter Name="{n}" IsVisible="True" IsConnected="{on}" EffectivePortType="FLOAT" {extra}/>'
    return (f"<conf:LogicNode {NSX}><conf:EntityId>0</conf:EntityId><conf:EntityName>My node</conf:EntityName>"
            f"<conf:Type>LogicModule.Nodes.{kind}</conf:Type><conf:NodeName>{name}</conf:NodeName><conf:FileContainerId>lib</conf:FileContainerId>"
            f"<conf:Location><conf:X>{x}</conf:X><conf:Y>0</conf:Y></conf:Location><conf:Inputs>{p}"
            + "".join(port(n, on, 'IsNull="TRUE" IsInput="True" ') for n, on in ins) + "</conf:Inputs><conf:Outputs>"
            + "".join(port(n, on) for n, on in outs) + "</conf:Outputs><conf:IsConverter>False</conf:IsConverter></conf:LogicNode>")


def line(a, ap, b, bp):
    return rec("LogicConnection", "c", From=a, To=b, FromName=ap, ToName=bp)


class Service(Gpa):
    """Collections as {path: {id: xml}}; behaves like the real service for create, update and delete."""
    LINKS = {"projectparts": ["devices"], "devices": ["subdevices"], "subdevices": ["channels"], "channels": ["knxdatapoints"],
             "applications": ["logic", "filecontainers"], "logic": ["logicpages"], "logicpages": ["logicnodes", "logicconnections"]}

    def __init__(self):
        super().__init__(port=1, user="tester")
        self._resolved = 1
        self.log = []
        self.data = {
            "projects": {"p": rec("Project", "Demo")},
            ROOT + "/projectparts": {"x": rec("ProjectPart", "Part")},
            ROOT + "/projectparts/$x/devices": {"d": rec("Device", "Demo X1")},
            ROOT + "/projectparts/$x/devices/$d/subdevices": {"s": rec("SubDevice", "sub")},
            ROOT + "/projectparts/$x/devices/$d/subdevices/$s/channels": {"c": rec("Channel", "ch", ChannelTypeUrn="a.KnxGaChannel")},
            KNX: {"temp": point("Room temperature", read=2305), "alarm": point("Room alarm", read=2306, write=2306),
                  "old": point("Leftover", write=2305, DataTypeKnxString="1.001 DPT_Switch")},
            ROOT + "/channelviews": {},
            ROOT + "/applications": {"a": rec("Application", "logic")},
            ROOT + "/applications/$a/filecontainers": {"lib": rec("FileContainer", "f")},
            ROOT + "/applications/$a/logic": {"l": rec("Logic", "l")},
            PAGES: {"pg": rec("Logicpage", "Alerts", LogicPageName="Alerts", SmartIndex="1", DeviceId=DEVICE, IsActive="True", Tags="")},
            PAGES + "/$pg/logicnodes": {
                "ev": block("DatapointEvent", "in", "temp", outs=[("Output", "True")]),
                "cmp": block("Hysteresis", "cmp", ins=[("Trigger", "True")], outs=[("Output", "True")], x=100),
                "act": block("DatapointAction", "out", "alarm", ins=[("Input", "True")], x=200)},
            PAGES + "/$pg/logicconnections": {"c1": line("ev", "Output", "cmp", "Trigger"), "c2": line("cmp", "Output", "act", "Input")}}

    def request(self, method, path, body=None, ctype=None):
        path = self.short(path)
        if method != "GET":
            self._cache.clear()
            self.log.append((method, path))
        if method == "GET":
            if path not in self.data:
                kind = path.rsplit("/", 1)[-1]
                parent = path.rpartition("/")[0]
                col, _, i = parent.rpartition("/$")
                if kind in ("logicnodes", "logicconnections") and i in self.data.get(col, {}):
                    self.data[path] = {}
                else:
                    return 404, {}, "not found"
            kind = path.rsplit("/", 1)[-1]
            links = self.LINKS.get(kind, [])
            if path == ROOT + "/projectparts/$x/devices/$d/subdevices/$s/channels":
                links = ["knxdatapoints"]
            return 200, {}, "<feed>" + "".join(
                f'<entry><id>{i}</id><link rel="edit" href="{path}/${i}" />'
                + "".join(f'<link qname="{ln}" rel="related" type="feed" href="{path}/${i}/{ln}" />' for ln in links)
                + f'<content type="application/xml">{x}</content><etag>1</etag></entry>' for i, x in self.data[path].items()) + "</feed>"
        if method == "POST":
            new = str(uuid.uuid4())                   # like the real service: ignores the id that was sent
            self.data[path][new] = re.search(r"<content[^>]*>(.*)</content>", body, re.S).group(1)
            return 201, {"Location": f"{path}/${new}"}, ""
        col, _, i = path.rpartition("/$")
        if method == "PUT":
            self.data[col][i] = re.search(r"<content[^>]*>(.*)</content>", body, re.S).group(1)
        else:
            del self.data[col][i]
        return 200, {}, ""


class Base(unittest.TestCase):
    def setUp(self):
        p = mock.patch.dict(os.environ, {"GPA_MCP_NO_AUTO_BACKUP": "1"})
        p.start()
        self.addCleanup(p.stop)
        os.environ.pop("GPA_MCP_READONLY", None)
        self.g = Service()

    def port(self, node, block_name, name):
        xml = self.g.data[PAGES + "/$pg/logicnodes"][node]
        return next(p for p in tools._ports(xml, block_name) if p["name"] == name)

    def codes(self, page="Alerts"):
        return {f["code"] for f in analysis.logic_validate(self.g, page)["findings"]}


class Analysis(Base):
    def test_clean_page(self):
        self.assertEqual(self.codes(), set())

    def test_broken_pages_are_found(self):
        self.g.data[PAGES + "/$pg/logicconnections"]["c3"] = line("ev", "Output", "gone", "Input")
        self.assertIn("E001", self.codes())
        del self.g.data[KNX]["alarm"]
        self.g._cache.clear()
        self.assertIn("E003", self.codes())

    def test_service_failure_is_not_reported_as_missing_data_point(self):
        real = self.g.request
        self.g.request = lambda m, p, *a: (500, {}, "down") if "knxdatapoints" in p else real(m, p, *a)
        with self.assertRaises(GpaError):
            analysis.logic_validate(self.g)

    def test_trace_both_ways(self):
        t = analysis.logic_trace(self.g, "1/1/1", "from")
        self.assertEqual([e["to_group_addresses"] for e in t["effects"]], [["1/1/2"]])
        t = analysis.logic_trace(self.g, "1/1/2", "to")
        self.assertEqual([c["source_group_addresses"] for c in t["causes"]], [["1/1/1"]])
        with self.assertRaises(GpaError):
            analysis.logic_trace(self.g, "1/1", "from")

    def test_graph(self):
        m = analysis.logic_page_graph(self.g, "Alerts")["mermaid"]
        self.assertIn('n1 -->|"Output to Trigger"| n2', m)

    def test_usage_and_project_check(self):
        self.assertTrue(analysis.datapoint_usage(self.g, "Room temperature")["used"])
        r = analysis.project_check(self.g)
        self.assertEqual([x["name"] for x in r["unused_datapoints"]], ["Leftover"])
        self.assertEqual([x["group_address"] for x in r["different_types_on_one_address"]], ["1/1/1"])

    def test_dimming_with_brightness_status_is_normal(self):
        self.g.data[KNX] = {"a": point("Dim", read=5, DataTypeKnxString="3.007 x"), "b": point("Value", read=5, DataTypeKnxString="5.001 x")}
        self.g.data[PAGES] = {}
        self.assertEqual(analysis.project_check(self.g)["different_types_on_one_address"], [])


class Writes(Base):
    def test_page_is_created_as_draft(self):
        r = tools.logic_page_create(self.g, "New & page", True)
        xml = self.g.data[PAGES][r["created"]["id"]]
        self.assertEqual((field(xml, "LogicPageName"), field(xml, "DeviceId"), field(xml, "SmartIndex")), ("New & page", tools.ZERO_ID, "2"))
        with self.assertRaises(GpaError):
            tools.logic_page_create(self.g, "Alerts", True)

    def test_disconnect_clears_the_ports(self):
        tools.logic_disconnect(self.g, "Alerts", "c1", True)
        self.assertNotIn("c1", self.g.data[PAGES + "/$pg/logicconnections"])
        self.assertFalse(self.port("ev", "Outputs", "Output")["connected"])
        self.assertFalse(self.port("cmp", "Inputs", "Trigger")["connected"])
        self.assertTrue(self.port("cmp", "Outputs", "Output")["connected"])

    def test_disconnect_keeps_a_port_that_has_another_connection(self):
        self.g.data[PAGES + "/$pg/logicconnections"]["c3"] = line("ev", "Output", "act", "Input")
        tools.logic_disconnect(self.g, "Alerts", "c3", True)
        self.assertTrue(self.port("ev", "Outputs", "Output")["connected"])
        self.assertTrue(self.port("act", "Inputs", "Input")["connected"])

    def test_block_delete_removes_connections_first(self):
        tools.logic_node_delete(self.g, "Alerts", "cmp", True)
        kinds = [p.rsplit("/", 2)[-2] for m, p in self.g.log if m == "DELETE"]
        self.assertEqual(kinds, ["logicconnections", "logicconnections", "logicnodes"])
        self.assertEqual(self.g.data[PAGES + "/$pg/logicconnections"], {})

    def test_second_source_needs_permission(self):
        args = (self.g, "Alerts", "ev", "Output", "act", "Input", True)
        with self.assertRaises(GpaError):
            tools.logic_connect(*args)
        tools.logic_connect(*args, allow_multiple=True)
        with self.assertRaises(GpaError):                                    # the same line twice is never right
            tools.logic_connect(*args, allow_multiple=True)

    def test_block_labels_follow_gpa(self):
        nodes = self.g.data[PAGES + "/$pg/logicnodes"]
        names = [field(nodes[tools.logic_node_add(self.g, "Alerts", like, 0, 0, True, datapoint="Room alarm")["added"]["id"]], "NodeName")
                 for like in ("act", "ev")]
        self.assertEqual(names, ["1/1/2  -  Room alarm", "-  1/1/2  Room alarm"])

    def test_editor_and_read_only_guards(self):
        for call in (lambda: tools.logic_page_create(self.g, "x", False), lambda: tools.logic_disconnect(self.g, "Alerts", "c1", False),
                     lambda: tools.logic_node_delete(self.g, "Alerts", "cmp", False)):
            self.assertRaises(GpaError, call)
        with mock.patch.dict(os.environ, {"GPA_MCP_READONLY": "1"}):
            for call in (lambda: tools.logic_page_create(self.g, "x", True), lambda: tools.logic_disconnect(self.g, "Alerts", "c1", True),
                         lambda: tools.logic_node_delete(self.g, "Alerts", "cmp", True)):
                self.assertRaises(GpaError, call)
        self.assertEqual(self.g.log, [])

    def test_data_point_by_type(self):
        fields = dict(TYPES, DataTypeKnx="1.001", DataTypeKnxString="1.001 DPT_Switch", SizeInBit="1")
        with mock.patch.object(tools.dpt_types, "xml_fields", return_value=fields):
            r = tools.datapoint_create(self.g, "Room  alarm", dpt="1.001", write_ga="1/1/9")     # same logical name as "Room alarm"?
            again = tools.datapoint_create(self.g, "Room   alarm", dpt="1.001", write_ga="1/1/2")
        a, b = (self.g.data[KNX][x["created"]["id"]] for x in (r, again))
        self.assertEqual((field(a, "DataTypeKnx"), field(a, "WriteGroupAddress"), field(a, "ReadOperation")), ("1.001", "2313", "false"))
        self.assertNotEqual(field(a, "LogicalName"), field(b, "LogicalName"))
        self.assertEqual(again["created"]["same_address_already_used_by"], ["Room alarm"])
        for bad in ({}, {"dpt": "1.001", "like": "Room alarm"}):
            with self.assertRaises(GpaError):
                tools.datapoint_create(self.g, "y", write_ga="1/1/9", **bad)


if __name__ == "__main__":
    unittest.main()
