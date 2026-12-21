"""Tools that analyse the open project: logic checks, traces, usage, help and data point types. Read-only."""
from __future__ import annotations

import collections
import glob
import os
import re

from .client import Gpa, GpaError, ga_to_int, ga_to_text
from .logic import LiveProject
from .third_party.fuetti import dpt as dpt_types
from .third_party.fuetti import helptext, trace, validate
from .third_party.fuetti.model import short_type
from .tools import B, N, S, _all_datapoints, _dp_view, _find_datapoint, _find_page, _logic_pages, tool


def _live(g: Gpa) -> LiveProject:
    return LiveProject(g, [p for _, p in _logic_pages(g)])


def _norm_ga(text: str) -> str:
    try:
        ga = ga_to_text(ga_to_int(text.strip()))
    except ValueError:
        ga = None
    if not ga:
        raise GpaError(f"not a 3-level group address: {text!r}")
    return ga


@tool("logic_validate", "Check logic pages for mistakes: dangling connections, unconnected inputs, missing data points, loops, "
      "wrong types, dead branches. Every finding has a code (E = error, W = warning, I = info). Without `page` the whole project "
      "is checked; draft pages (no device) then only report broken structure. This does not replace GPA's own project check.",
      {"page": dict(S, description="Name or id; default all pages"),
       "include_info": dict(B, description="Also return I codes. Default false")})
def logic_validate(g: Gpa, page: str = "", include_info: bool = False):
    prj = _live(g)
    issues = validate.validate_page(prj, prj.pages[_find_page(g, page)[1].id]) if page else validate.validate_project(prj)
    return dict(summary=validate.summarize(issues), pages_checked=1 if page else len(prj.pages),
                findings=[i.as_dict() for i in issues if include_info or i.severity != "info"])


@tool("logic_trace", "Follow a group address through the logic. direction 'from': what a telegram on this address can cause. "
      "direction 'to': what can make the logic send on it. Structural: shows what CAN happen, conditions and thresholds are not "
      "evaluated.",
      {"group_address": dict(S, description="e.g. 1/4/30"), "direction": {"type": "string", "enum": ["from", "to"]},
       "depth": dict(N, description="'from' only: how many times to follow a write on to other pages. Default 2"),
       "include_inactive": dict(B, description="Also pages that do not run. Default false")}, ["group_address", "direction"])
def logic_trace(g: Gpa, group_address: str, direction: str, depth: int = 2, include_inactive: bool = False):
    if direction not in ("from", "to"):
        raise GpaError("direction must be 'from' or 'to'")
    ga, prj = _norm_ga(group_address), _live(g)
    if direction == "from":
        return trace.trace_from_ga(prj, ga, int(depth), include_inactive)
    return trace.trace_to_ga(prj, ga, include_inactive)


@tool("logic_address_list", "Every group address the running logic uses: who sends on it and what it triggers.",
      {"prefix": dict(S, description="Only addresses in this main or middle group, e.g. '1' or '1/4'")})
def logic_address_list(g: Gpa, prefix: str = ""):
    return trace.ga_table(_live(g), prefix)


@tool("logic_page_graph", "One logic page as a Mermaid flowchart, for showing it to a person.",
      {"page": dict(S, description="Name or id")}, ["page"])
def logic_page_graph(g: Gpa, page: str):
    pg = _live(g).pages[_find_page(g, page)[1].id]
    order = sorted(pg.nodes.values(), key=lambda n: (round(n.x / 50), n.y, n.id))
    alias = {n.id: f"n{i}" for i, n in enumerate(order, 1)}

    def esc(t):
        return t.replace("&", "&amp;").replace('"', "&quot;").replace("<", "&lt;").replace(">", "&gt;")
    lines = ["flowchart LR"] + [f'  {alias[n.id]}["{esc(short_type(n))}<br/>{esc(n.name)}"]' for n in order]
    lines += [f'  {alias[c.src]} -->|"{esc(c.src_port)} to {esc(c.dst_port)}"| {alias[c.dst]}'
              for c in pg.connections if c.src in alias and c.dst in alias]
    return dict(page=pg.name, state=pg.state, mermaid="\n".join(lines), nodes={a: i for i, a in alias.items()})


def _help_dir(language: str) -> str | None:
    base = os.path.join(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"), "Gira", "Gira Project Assistant")

    def version(path):
        return [int(x) for x in re.findall(r"\d+", os.path.basename(os.path.dirname(path)))]
    roots = [os.environ["GPA_HELP_DIR"]] if os.environ.get("GPA_HELP_DIR") else sorted(
        glob.glob(os.path.join(glob.escape(base), "*", "Help")), key=version, reverse=True)
    for root in roots:
        for lang in (language, "en", "de"):
            for d in glob.glob(os.path.join(glob.escape(root), f"{lang}-*", "main", "Logik-Nodes")):
                return d
    return None


@tool("logic_block_help", "Gira's own help text for a logic block (from the Project Assistant installed on this PC). "
      "Without `block`: the blocks that have a help page.",
      {"block": dict(S, description="e.g. Hysteresis, SendByChange, AndGate"),
       "language": dict(S, description="en or de; default en")})
def logic_block_help(g: Gpa, block: str = "", language: str = "en"):
    if not re.fullmatch(r"[a-z]{2}", language):
        raise GpaError("language must be a two-letter code such as en or de")
    folder = _help_dir(language)
    if not folder:
        raise GpaError("no help files of the Project Assistant found on this PC; set GPA_HELP_DIR to its Help folder")
    pages = {os.path.splitext(f)[0].lower(): f for f in os.listdir(folder) if f.lower().endswith(".htm")}
    if not block:
        return dict(blocks=sorted(os.path.splitext(f)[0] for f in pages.values()))
    f = pages.get(block.rsplit(".", 1)[-1].lower())
    if not f:
        raise GpaError(f"no help page for {block!r}; call without block for the list")
    with open(os.path.join(folder, f), "rb") as fh:
        text, _ = helptext.html_text(fh.read())
    text = re.sub(r"\A(?=.{0,120}\bIndex\b).*?\bIndex\b[\s|]*", "", text, count=1, flags=re.S)   # navigation bar
    text = re.sub(r"\n\s*\|?\s*\n(?:\s*\|?\s*\n)*", "\n\n", text).strip()                       # empty table cells
    return dict(block=os.path.splitext(f)[0], source="help installed with the Gira Project Assistant", text=text)


@tool("datapoint_type_list", "KNX data point types (DPT) the installed Project Assistant knows, with unit and range, for "
      "datapoint_create.", {"search": dict(S, description="Number such as '9.' or text such as 'temp'")})
def datapoint_type_list(g: Gpa, search: str = ""):
    out, s = [], search.lower()
    try:
        for key in dpt_types.all_types():
            i = dpt_types.type_info(key)
            if key.startswith(s) or s in f"{i.dpt_string} {i.text} {i.unit}".lower():
                out.append(dict(dpt=i.dpt, name=i.dpt_string.split(" ", 1)[-1], text=i.text, unit=i.unit, min=i.min, max=i.max,
                                bits=i.size_in_bit, type=i.urn.rsplit(".", 1)[-1]))
    except dpt_types.DptError as e:
        raise GpaError(str(e)) from e
    return dict(count=len(out), types=out[:100], truncated=len(out) > 100)


def tile_links(g: Gpa) -> tuple[dict, list]:
    """({data point id: [{function, slot}]}, [slots without a data point])"""
    used, empty = collections.defaultdict(list), []
    for f in g.records(g.root + "/channelviews"):
        for v in g.records(f.links["datapointviews"]) if "datapointviews" in f.links else []:
            ids = [e["uid"] for a in g.associations(v.links["knxdatapoints"]) for e in a["ends"]
                   if e.get("cat") == "knxdatapoint"] if "knxdatapoints" in v.links else []
            for i in ids:
                used[i].append(dict(function=f.name, slot=v.name))
            if not ids:
                empty.append(dict(function=f.name, slot=v.name))
    return used, empty


def logic_links(prj: LiveProject) -> dict:
    """{data point id: [{page, state, block, node}]}"""
    used = collections.defaultdict(list)
    for pg in prj.pages.values():
        for n in pg.nodes.values():
            if n.datapoint:
                used[n.datapoint.datapoint_path.rsplit("$", 1)[-1]].append(
                    dict(page=pg.name, state=pg.state, block=short_type(n), node=n.id))
    return used


@tool("datapoint_usage", "Where a KNX data point is used: tiles and logic blocks. Check this before changing one.",
      {"datapoint": dict(S, description="Name, id or group address")}, ["datapoint"])
def datapoint_usage(g: Gpa, datapoint: str):
    col, r = _find_datapoint(g, datapoint)
    tiles, logic = tile_links(g)[0].get(r.id, []), logic_links(_live(g)).get(r.id, [])
    return dict(datapoint=_dp_view(r, col["device"].name), functions=tiles, logic=logic, used=bool(tiles or logic),
                note="Timers, scenes and other channels are not searched.")


@tool("project_check", "Look for leftovers and contradictions in the whole project: group addresses used with different data types, "
      "data points without a group address, data points no tile or logic page uses, tile slots without a data point, plus the "
      "errors and warnings of logic_validate. Findings are hints: a person decides.",
      {"limit": dict(N, description="Entries per list. Default 50")})
def project_check(g: Gpa, limit: int = 50):
    pts = _all_datapoints(g)
    prj = _live(g)
    tiles, empty = tile_links(g)
    logic = logic_links(prj)
    by_ga, no_ga, unused = collections.defaultdict(list), [], []
    for col, r in pts:
        v = _dp_view(r, col["device"].name)
        gas = {x for x in (v["read_ga"], v["write_ga"], *v["listen_gas"]) if x}
        for ga in gas:
            by_ga[ga].append(v)
        if not gas:
            no_ga.append(v["name"])
        if r.id not in tiles and r.id not in logic:
            unused.append(dict(name=v["name"], id=r.id, read_ga=v["read_ga"], write_ga=v["write_ga"]))

    def main_types(vs):
        types = {(v["dpt"] or "?").split(".")[0] for v in vs}
        # GPA lets a dimming data point (3.x) read the brightness status (5.x): normal, not a contradiction
        return types - {"3"} if "5" in types else types
    clash = [dict(group_address=ga, datapoints=[dict(name=v["name"], dpt=v["dpt"], reads=v["read_ga"] == ga,
                                                     writes=v["write_ga"] == ga) for v in vs])
             for ga, vs in sorted(by_ga.items(), key=lambda x: ga_to_int(x[0])) if len(main_types(vs)) > 1]
    issues = [i for i in validate.validate_project(prj) if i.severity != "info"]
    n = int(limit)
    lists = dict(different_types_on_one_address=clash, datapoints_without_address=no_ga, unused_datapoints=unused,
                 tile_slots_without_datapoint=empty, logic_findings=[i.as_dict() for i in issues])
    return dict(counts={k: len(v) for k, v in lists.items()}, **{k: v[:n] for k, v in lists.items()},
                note="'Unused' means not used by a tile or logic page; timers, scenes and other channels are not searched. "
                     "Empty tile slots are often optional.")
