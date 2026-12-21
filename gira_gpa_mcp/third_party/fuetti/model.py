# From https://github.com/fuetti/gira-gpa-mcp (gira_logic/project.py, commit c4a0ee3).
# Copyright (c) 2026 fuetti, MIT License: see LICENSE in this folder. Changes here: only the data classes and expand_converters; pages are filled from the live service (see ../../logic.py).
"""Model of logic pages, blocks, connections and data points."""
from __future__ import annotations

import copy
from dataclasses import dataclass, field


def short_type(n) -> str:
    return n.type.rsplit(".", 1)[-1]


@dataclass
class Port:
    name: str
    is_input: bool
    port_type: str = ""
    visible: bool = True
    connected: bool = False
    is_null: bool = False
    value: str | None = None
    datapoint_path: str | None = None  # only for Type="datapoint" parameters
    wireable: bool = False  # IsInput="True": can be fed by a connection (otherwise a fixed parameter)
    minimal_type: str = ""  # MinimalPortType: what GPA checks connections against


@dataclass
class Node:
    id: str
    page_id: str
    type: str
    name: str
    version: str
    file_container_id: str
    x: float
    y: float
    inputs: list[Port] = field(default_factory=list)
    outputs: list[Port] = field(default_factory=list)
    # converter blocks (inverter, send-by-change, type converter) hang on an output without any connection entity
    is_converter: bool = False
    previous_node: str = ""
    next_node: str = ""
    parent_node: str = ""
    port_name: str = ""

    @property
    def datapoint(self) -> Port | None:
        return next((p for p in self.inputs if p.datapoint_path), None)

    def port(self, name: str, is_input: bool) -> Port | None:
        return next((p for p in (self.inputs if is_input else self.outputs) if p.name == name), None)


@dataclass
class Connection:
    id: str
    page_id: str
    src: str
    dst: str
    src_port: str
    dst_port: str


@dataclass
class Page:
    id: str
    name: str
    active: bool
    device_id: str
    smart_index: str
    tags: str
    nodes: dict[str, Node] = field(default_factory=dict)
    connections: list[Connection] = field(default_factory=list)
    is_flag_active: bool = True  # raw IsActive flag of the page
    # connections as stored; 'connections' additionally resolves the converter blocks (see expand_converters)
    stored_connections: list[Connection] = field(default_factory=list)

    @property
    def assigned(self) -> bool:
        """GPA only compiles/transfers pages whose DeviceId is a real device (all-zero GUID = parked, unassigned)."""
        return bool(self.device_id) and self.device_id.strip("0-") != ""

    @property
    def state(self) -> str:
        if not self.assigned:
            return "UNASSIGNED"  # parked in GPA's 'no device' area, never sent to the X1
        return "active" if self.is_flag_active else "INACTIVE"


@dataclass
class DataPoint:
    path: str
    kind: str  # knxdatapoints | internaldatapoints | devicedatapoints | other
    name: str
    value_type: str = ""
    dp_type: str = ""  # last part of DataPointTypeUrn (Byte, Percent, Temperature, ...)
    dpt: str = ""
    read: bool | None = None
    write: bool | None = None
    event: bool | None = None
    read_ga: str = ""
    write_ga: str = ""
    device: str = ""
    enabled: bool | None = None
    listener_gas: list[str] = field(default_factory=list)

    @property
    def group_addresses(self) -> list[str]:
        """All KNX group addresses this data point is tied to (write, read, listeners), without duplicates."""
        seen: list[str] = []
        for g in [self.write_ga, self.read_ga, *self.listener_gas]:
            if g and g not in seen:
                seen.append(g)
        return seen


def expand_converters(page) -> list[Connection]:
    """Stored connections plus converter chains, as the engine runs them.

    Converter blocks (inverter, send-by-change, type converter) hang on an output without any connection entity.
    Same rule as GPA when it builds the graph: each converter is fed by its predecessor, and the last converter of a
    chain takes over all other connections of the parent's output. Synthetic connections have ids 'conv:<node>'.
    """
    stored = getattr(page, "stored_connections", None)
    conns = list(page.connections if stored is None else stored)
    converters = [n for n in page.nodes.values() if getattr(n, "is_converter", False)]
    for n in converters:
        prev = page.nodes.get(n.previous_node)
        if prev is None or not n.inputs or not prev.outputs:
            continue
        port = prev.outputs[0].name if getattr(prev, "is_converter", False) else n.port_name
        conns.append(Connection(f"conv:{n.id}", getattr(page, "id", ""), prev.id, n.id, port, n.inputs[0].name))
    for n in converters:
        if n.next_node or not n.outputs:
            continue
        first = next((x for x in converters if x.parent_node == n.parent_node and x.previous_node == n.parent_node
                      and x.port_name == n.port_name), None)
        if first is None:
            continue
        for i, c in enumerate(conns):
            if (c.src, c.src_port) == (n.parent_node, n.port_name) and c.dst != first.id:
                conns[i] = copy.copy(c)
                conns[i].src, conns[i].src_port = n.id, n.outputs[0].name
    return conns


class Project:
    """What the checks need: `pages`, `file_containers` and `datapoint(path)`."""

    pages: dict
    file_containers: dict

    def datapoint(self, path):
        raise NotImplementedError
