"""The open project's logic, read live from the service into the model that the checks and traces use.

The model, the checks and the tracing come from https://github.com/fuetti/gira-gpa-mcp (see
third_party/fuetti). There they read a project file; this adapter fills the same model from the service."""
from __future__ import annotations

import html
import re

from .client import Gpa, GpaError, Record, field, ga_to_text
from .third_party.fuetti.model import Connection, DataPoint, Node, Page, Port, Project, expand_converters


def _ports(xml: str, block: str) -> list[Port]:
    m = re.search(rf"<conf:{block}>(.*?)</conf:{block}>", xml, re.S)
    out = []
    for tag in re.findall(r"<conf:Parameter\b[^>]*>", m.group(1) if m else ""):
        a = {k: html.unescape(v) for k, v in re.findall(r'(\w+)="([^"]*)"', tag)}

        def flag(name, default):
            return a.get(name, default).lower() == "true"
        out.append(Port(name=a.get("Name", ""), is_input=block == "Inputs", port_type=a.get("EffectivePortType", ""),
                        visible=flag("IsVisible", "True"), connected=flag("IsConnected", "False"), is_null=flag("IsNull", "False"),
                        value=a.get("Value"), datapoint_path=a.get("EntityId") if a.get("Type") == "datapoint" else None,
                        wireable=flag("IsInput", "False"), minimal_type=a.get("MinimalPortType", "")))
    return out


def _node(r: Record, page_id: str) -> Node:
    m = re.search(r"<conf:X>([^<]*)</conf:X>\s*<conf:Y>([^<]*)", r.xml)
    try:
        x, y = (float(m.group(1)), float(m.group(2))) if m else (0.0, 0.0)
    except ValueError:
        x = y = 0.0

    def t(name):
        return (r.get(name) or "").strip()
    return Node(id=r.id, page_id=page_id, type=t("Type"), name=t("NodeName"), version=t("Version"),
                file_container_id=t("FileContainerId"), x=x, y=y, inputs=_ports(r.xml, "Inputs"), outputs=_ports(r.xml, "Outputs"),
                is_converter=t("IsConverter").lower() == "true", previous_node=t("PreviousNode"), next_node=t("NextNode"),
                parent_node=t("ParentNode"), port_name=t("PortName"))


def to_datapoint(path: str, r: Record) -> DataPoint:
    def b(name):
        return {"true": True, "false": False}.get((r.get(name) or "").strip().lower())
    listen = [ga_to_text(x) for x in re.findall(r">(\d+)<", field(r.xml, "ListenerGroupAddresses") or "")]
    return DataPoint(path=path, kind=path.strip("/").split("/")[-2], name=r.name,
                     value_type=(r.get("ValueTypeUrn") or "").rsplit(".", 1)[-1],
                     dp_type=(r.get("DataPointTypeUrn") or "").rsplit(".", 1)[-1],
                     dpt=r.get("DataTypeKnxString") or r.get("DataTypeKnx") or "", read=b("ReadOperation"), write=b("WriteOperation"),
                     event=b("EventOperation"), read_ga=ga_to_text(r.get("ReadGroupAddress")) or "",
                     write_ga=ga_to_text(r.get("WriteGroupAddress")) or "", enabled=b("Enabled"),
                     listener_gas=[x for x in listen if x])


class LiveProject(Project):
    def __init__(self, g: Gpa, page_records: list[Record]):
        self.g = g
        self.pages, self.file_containers = {}, {}
        self._dps: dict[str, DataPoint | None] = {}
        for app in g.records(g.root + "/applications"):
            if "filecontainers" in app.links:
                for f in g.records(app.links["filecontainers"]):
                    self.file_containers[f.id] = {"file": f.get("FileName") or "", "version": f.get("FileVersion") or ""}
        for r in page_records:
            pg = Page(id=r.id, name=r.get("LogicPageName") or r.name, active=False, device_id=r.get("DeviceId") or "",
                      smart_index=r.get("SmartIndex") or "", tags=r.get("Tags") or "",
                      is_flag_active=(r.get("IsActive") or "").lower() == "true")
            pg.active = pg.is_flag_active and pg.assigned
            pg.nodes = {n.id: _node(n, r.id) for n in g.records(r.links["logicnodes"])}
            pg.stored_connections = [Connection(c.id, r.id, c.get("From") or "", c.get("To") or "", c.get("FromName") or "",
                                                c.get("ToName") or "") for c in g.records(r.links["logicconnections"])]
            pg.connections = expand_converters(pg)
            self.pages[r.id] = pg

    def datapoint(self, path: str | None) -> DataPoint | None:
        """None only when the service answers and does not have it; a failing service raises."""
        if not path:
            return None
        if path not in self._dps:
            col, _, rec_id = (self.g.root + "/" + path.lstrip("/")).rpartition("/$")
            try:
                hit = next((r for r in self.g.records(col) if r.id == rec_id), None)
            except GpaError as e:
                if "HTTP 404" not in str(e):
                    raise
                hit = None
            self._dps[path] = to_datapoint(path, hit) if hit else None
        return self._dps[path]
