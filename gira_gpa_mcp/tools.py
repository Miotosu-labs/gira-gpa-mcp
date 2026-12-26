"""The tools the MCP server offers. Each returns plain data (dict/list) that the server sends as JSON."""
from __future__ import annotations

import collections
import html
import os
import re

from .client import Gpa, GpaError, Record, field, set_field, redact, ga_to_int, ga_to_text, root_name
from .third_party.fuetti import dpt as dpt_types

TOOLS: dict[str, dict] = {}
_state = {"backup_done": None}
ZERO_ID = "00000000-0000-0000-0000-000000000000"


def tool(name, description, properties=None, required=(), write=False, experimental=False):
    def deco(fn):
        TOOLS[name] = dict(fn=fn, description=description.strip(), write=write, experimental=experimental,
                           schema={"type": "object", "properties": properties or {}, "required": list(required)})
        return fn
    return deco


def _flag(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() in ("1", "true", "yes", "on")


def _backup_dir() -> str:
    return os.environ.get("GPA_MCP_BACKUP_DIR") or os.path.join(os.path.expanduser("~"), "Documents", "gpa-mcp-backups")


S = {"type": "string"}
B = {"type": "boolean"}
N = {"type": "number"}
DRY = {"type": "boolean", "description": "Only report what would be written; change nothing."}
EDITOR = {"type": "boolean", "description": "Must be true: confirms that the Logic Editor is NOT showing this page in "
          "the Project Assistant window. Writing to a page that is open in the editor has crashed the window."}


# ================================================================ lookups

def _find(recs: list[Record], ref: str, what: str) -> Record:
    ref_l = (ref or "").strip().lower()
    if not ref_l:
        raise GpaError(f"no {what} given")
    for r in recs:
        if r.id.lower() == ref_l:
            return r
    exact = [r for r in recs if r.name.lower() == ref_l]
    part = exact or [r for r in recs if ref_l in r.name.lower()]
    if len(part) == 1:
        return part[0]
    if not part:
        raise GpaError(f"no {what} matches {ref!r}")
    raise GpaError(f"{len(part)} {what}s match {ref!r}: " + "; ".join(f"{r.name} [{r.id}]" for r in part[:12]))


def _devices(g: Gpa) -> list[dict]:
    """Every device with its channels: [{part, device, sub, channel, datapoints_href}]"""
    out = []
    for part in g.records(g.root + "/projectparts"):
        if "devices" not in part.links:
            continue
        for dev in g.records(part.links["devices"]):
            subs = g.records(dev.links["subdevices"]) if "subdevices" in dev.links else []
            chans = []
            for sub in subs:
                if "channels" in sub.links:
                    chans += [(sub, ch) for ch in g.records(sub.links["channels"])]
            out.append(dict(part=part, device=dev, channels=chans))
    return out


def _dp_collections(g: Gpa, device: str | None = None) -> list[dict]:
    """KNX data point collections (one per KNX channel of a device)."""
    cols = []
    for d in _devices(g):
        if device and device.lower() not in (d["device"].id.lower(), d["device"].name.lower()):
            continue
        for sub, ch in d["channels"]:
            # Every channel offers a knxdatapoints link, but only the KNX group address channel holds any.
            if "knxdatapoints" in ch.links and (ch.get("ChannelTypeUrn") or "").endswith(".KnxGaChannel"):
                cols.append(dict(device=d["device"], channel=ch, href=ch.links["knxdatapoints"]))
    return cols


def _dp_view(r: Record, device: str = "") -> dict:
    listen = [ga_to_text(x) for x in re.findall(r">(\d+)<", field(r.xml, "ListenerGroupAddresses") or "")]
    return dict(id=r.id, name=r.name, read_ga=ga_to_text(r.get("ReadGroupAddress")),
                write_ga=ga_to_text(r.get("WriteGroupAddress")), listen_gas=[x for x in listen if x],
                dpt=r.get("DataTypeKnxString") or r.get("DataTypeKnx"), type=(r.get("DataPointTypeUrn") or "").rsplit(".", 1)[-1],
                device=device)


def _all_datapoints(g: Gpa, device: str | None = None) -> list[tuple[dict, Record]]:
    out = []
    for col in _dp_collections(g, device):
        recs = g.records(col["href"])
        for r in recs:
            out.append((dict(col, n=len(recs)), r))
    return out


def _find_datapoint(g: Gpa, ref: str, device: str | None = None) -> tuple[dict, Record]:
    """By id, exact name, or group address ('1/4/30' matches read or write address)."""
    pts = _all_datapoints(g, device)
    ref_l = ref.strip().lower()
    hit = [p for p in pts if p[1].id.lower() == ref_l]
    if not hit and re.fullmatch(r"\d+/\d+/\d+", ref_l):
        n = str(ga_to_int(ref_l))
        hit = [p for p in pts if n in (p[1].get("ReadGroupAddress"), p[1].get("WriteGroupAddress"))]
    if not hit:
        hit = [p for p in pts if p[1].name.lower() == ref_l] or [p for p in pts if ref_l in p[1].name.lower()]
    if len(hit) == 1:
        return hit[0]
    if not hit:
        raise GpaError(f"no KNX data point matches {ref!r}")
    raise GpaError(f"{len(hit)} data points match {ref!r}: " + "; ".join(f"{r.name} [{r.id}]" for _, r in hit[:12]))


def _tree(g: Gpa) -> list[dict]:
    """Locations and trades: flat list of {id, name, type, subtype, path, record}."""
    out = []

    def walk(href, path):
        for r in g.records(href):
            p = path + [r.name]
            out.append(dict(id=r.id, name=r.name, type=r.get("Type"), subtype=r.get("Subtype"), path=" / ".join(p),
                            depth=len(p), record=r))
            if "typedelements" in r.links:
                walk(r.links["typedelements"], p)

    walk(g.root + "/typedelements", [])
    return out


def _logic_pages(g: Gpa) -> list[tuple[str, Record]]:
    pages = []
    for app in g.records(g.root + "/applications"):
        if "logic" not in app.links:
            continue
        for lg in g.records(app.links["logic"]):
            if "logicpages" in lg.links:
                pages += [(lg.links["logicpages"], p) for p in g.records(lg.links["logicpages"])]
    return pages


def _find_page(g: Gpa, ref: str) -> tuple[str, Record]:
    pages = _logic_pages(g)
    page = _find([p for _, p in pages], ref, "logic page")
    return next(c for c, p in pages if p.id == page.id), page


def _ports(xml: str, block: str) -> list[dict]:
    m = re.search(rf"<conf:{block}>(.*?)</conf:{block}>", xml, re.S)
    ports = []
    for tag in re.findall(r"<conf:Parameter\b[^>]*>", m.group(1) if m else ""):
        a = {k: html.unescape(v) for k, v in re.findall(r'(\w+)="([^"]*)"', tag)}
        p = dict(name=a.get("Name"), type=a.get("EffectivePortType"), connected=a.get("IsConnected") == "True")
        if "Value" in a:
            p["value"] = a["Value"]
        if a.get("Type") == "datapoint":
            p["datapoint_id"] = a.get("EntityId", "").rsplit("$", 1)[-1]
        ports.append(p)
    return ports


def _node_view(r: Record) -> dict:
    m = re.search(r"<conf:X>([^<]*)</conf:X>\s*<conf:Y>([^<]*)", r.xml)
    return dict(id=r.id, type=(r.get("Type") or "").rsplit(".", 1)[-1], name=r.get("NodeName") or r.name,
                x=float(m.group(1)) if m else None, y=float(m.group(2)) if m else None,
                inputs=_ports(r.xml, "Inputs"), outputs=_ports(r.xml, "Outputs"))


# ================================================================ write guards

def _guard(g: Gpa, dry_run: bool) -> dict:
    """Called by every writing tool before the first write."""
    if _flag("GPA_MCP_READONLY"):
        raise GpaError("this server runs read-only (GPA_MCP_READONLY is set)")
    from .client import _chosen
    if _chosen and g.port == _chosen["port"] and g.project().id != _chosen["id"]:
        raise GpaError("another project is served on this port now; call project_open again")
    info = {}
    if dry_run or _flag("GPA_MCP_NO_AUTO_BACKUP"):
        return info
    if _state["backup_done"] != g.project().id:
        target = _backup_dir()
        try:
            info["backup"] = g.backup(target)
        except (GpaError, OSError, Exception) as e:   # a failed backup must stop the write
            raise GpaError(f"automatic backup before the first write failed, nothing was changed: {e}. "
                           "Fix the cause, or set GPA_MCP_NO_AUTO_BACKUP=1 to write without a backup.") from e
        _state["backup_done"] = g.project().id
    return info


def _experimental():
    if not _flag("GPA_MCP_EXPERIMENTAL"):
        raise GpaError("this tool is experimental and switched off. Set GPA_MCP_EXPERIMENTAL=1 to allow it, "
                       "and try it on a copy of your project first.")


# ================================================================ read tools

def _open_projects() -> list[dict]:
    from .client import discover_ports
    out = []
    for port in discover_ports():
        try:
            p = Gpa(port=port).project()
            out.append(dict(port=port, id=p.id, name=p.name))
        except GpaError as e:
            out.append(dict(port=port, problem=str(e)))
    return out


@tool("gpa_status", "Check that the Gira Project Assistant service is reachable and which project is open. "
      "Call this first. Also returns the safety rules for writing.")
def gpa_status(g: Gpa):
    opened = _open_projects()
    out = dict(open_projects=opened, writes_enabled=not _flag("GPA_MCP_READONLY"),
               experimental_enabled=_flag("GPA_MCP_EXPERIMENTAL"), raw_write_enabled=_flag("GPA_MCP_RAW_WRITE"))
    try:
        p = g.project()
    except GpaError as e:
        out["problem"] = str(e)
        return out
    out.update(project=dict(id=p.id, name=p.name, last_modified=p.get("LastModified")), author_used=g.user,
               working_copy=g.working_copy(),
               rules=["Changes are stored at once; there is no save step and no undo. A Project Assistant window that has the "
                      "project open shows them at once.",
                      "Do not write to a logic page while the Logic Editor shows it; ask the person to leave the editor first.",
                      "A new record's id is assigned by the service; use the id a tool returns.",
                      "Commissioning (download to the device) is not possible here; it is done in the Project Assistant window."])
    return out


@tool("project_list", "The projects stored on this PC, and which of them are open. Works without the Project Assistant window.")
def project_list(g: Gpa):
    from .client import projects_on_disk
    opened = {p.get("id"): p["port"] for p in _open_projects()}
    return [dict(p, open=p["id"] in opened) for p in projects_on_disk()]


@tool("project_open", "Open a project through the Windows service, without the Project Assistant window. Later calls use this project. "
      "The service does not ask for the project password, so ask the person first if the project has one.",
      {"project": dict(S, description="Name or id, see project_list"),
       "password_known": dict(B, description="Must be true for a password-protected project: the person confirmed that they know "
                              "its password. Never ask for the password itself.")}, ["project"])
def project_open(g: Gpa, project: str, password_known: bool = False):
    from .client import open_project, projects_on_disk
    if os.environ.get("GPA_PORT"):
        raise GpaError("GPA_PORT is set and fixes the project; remove it to use project_open")
    found = [p for p in projects_on_disk() if project.lower() in (p["id"].lower(), p["name"].lower())]
    if len(found) != 1:
        raise GpaError(f"{len(found)} projects match {project!r}: {[(p['name'], p['id']) for p in found or projects_on_disk()]}")
    if found[0]["password_protected"] and not password_known:
        raise GpaError("this project is password-protected. Ask the person to confirm that they know its password (not to tell it), "
                       "then call again with password_known=true")
    port = open_project(found[0]["id"], g.user)
    return dict(opened=dict(id=found[0]["id"], name=found[0]["name"], port=port))


@tool("project_get_info", "Summary of the open project: devices, number of functions (tiles), locations, logic pages, users.")
def project_get_info(g: Gpa):
    p = g.project()
    tree = _tree(g)
    devs = _devices(g)
    return dict(id=p.id, name=p.name, created=p.get("Created"), last_modified=p.get("LastModified"),
                devices=[dict(id=d["device"].id, name=d["device"].name, part=d["part"].name) for d in devs],
                functions=len(g.records(g.root + "/channelviews")),
                locations=sum(1 for t in tree if t["type"] == "Location" and t["depth"] > 1),
                trades=sum(1 for t in tree if t["type"] == "Trade" and t["depth"] > 1),
                knx_datapoints=sum(1 for _ in _all_datapoints(g)),
                logic_pages=[p2.get("LogicPageName") or p2.name for _, p2 in _logic_pages(g)],
                users=[u.name for u in g.records(g.root + "/users")])


@tool("device_list", "Devices in the project (X1, G1, S1, ...) with the number of channels per type.")
def device_list(g: Gpa):
    out = []
    for d in _devices(g):
        dev = d["device"]
        out.append(dict(id=dev.id, name=dev.name, part=d["part"].name, system=d["part"].get("SystemType"),
                        type=dev.get("DeviceTypeUrn") or dev.get("LogicalName"),
                        channel_types=dict(collections.Counter((ch.get("ChannelTypeUrn") or "").rsplit(".", 1)[-1]
                                                               for _, ch in d["channels"]))))
    return out


@tool("location_list", "The building structure (locations) and the trades, as a tree with ids.",
      {"kind": {"type": "string", "enum": ["Location", "Trade", "all"], "description": "Default: Location"}})
def location_list(g: Gpa, kind: str = "Location"):
    return [dict(id=t["id"], path=t["path"], type=t["type"], subtype=t["subtype"]) for t in _tree(g)
            if kind == "all" or t["type"] == kind]


@tool("function_list", "Functions (the tiles of the visualisation) with type and id. Use function_get for the details of one.",
      {"search": dict(S, description="Text that the name must contain"),
       "type": dict(S, description="Function type must contain this, e.g. 'Dimmer', 'NumericFloatStatus'"),
       "location": dict(S, description="Only functions placed in this location (name or id)")})
def function_list(g: Gpa, search: str = "", type: str = "", location: str = ""):
    recs = g.records(g.root + "/channelviews")
    wanted = None
    if location:
        tree = _tree(g)
        loc = _find([t["record"] for t in tree], location, "location")
        wanted = set()
        if "locationchannelviews" in loc.links:
            for a in g.associations(loc.links["locationchannelviews"]):
                wanted |= {e["uid"] for e in a["ends"] if e.get("cat") == "channelview"}
    out = []
    for r in recs:
        ftype = (r.get("Urn") or "").rsplit(".", 1)[-1]
        if search.lower() not in r.name.lower() or type.lower() not in ftype.lower():
            continue
        if wanted is not None and r.id not in wanted:
            continue
        out.append(dict(id=r.id, name=r.name, type=ftype, full_name=r.get("FullName")))
    return dict(count=len(out), functions=sorted(out, key=lambda x: x["name"].lower()))


def _function_params(xml: str) -> dict:
    m = re.search(r"<conf:FunctionParameters[^>]*>(.*?)</conf:FunctionParameters>", xml, re.S)
    out = {}
    for name, attrs, val in re.findall(r"<(\w+)\s([^>]*?)(?:/>|>(.*?)</\1>)", m.group(1) if m else "", re.S):
        a = dict(re.findall(r'(\w+)="([^"]*)"', attrs))
        out[name] = dict(value=html.unescape(val or ""), label=a.get("label"), default=a.get("defaultValue"), type=a.get("type"))
    return out


@tool("function_get", "Everything about one function (tile): parameters, its data points with group addresses, "
      "location, trade, device and users.", {"function": dict(S, description="Name or id")}, ["function"])
def function_get(g: Gpa, function: str):
    r = _find(g.records(g.root + "/channelviews"), function, "function")
    names = {t["id"]: t["path"] for t in _tree(g)}
    dps = {rec.id: _dp_view(rec, col["device"].name) for col, rec in _all_datapoints(g)}
    views = []
    for v in g.records(r.links["datapointviews"]) if "datapointviews" in r.links else []:
        linked = []
        if "knxdatapoints" in v.links:
            for a in g.associations(v.links["knxdatapoints"]):
                for e in a["ends"]:
                    if e.get("cat") == "knxdatapoint":
                        linked.append(dps.get(e["uid"], dict(id=e["uid"])))
        views.append(dict(id=v.id, name=v.name, type=(v.get("DataPointTypeUrn") or "").rsplit(".", 1)[-1], knx=linked))

    def others(link, cat):
        if link not in r.links:
            return []
        return [e["uid"] for a in g.associations(r.links[link]) for e in a["ends"] if e.get("cat") == cat]

    users = {u.id: u.name for u in g.records(g.root + "/users")}
    devices = {d["device"].id: d["device"].name for d in _devices(g)}
    return dict(id=r.id, name=r.name, type=(r.get("Urn") or "").rsplit(".", 1)[-1], full_name=r.get("FullName"),
                icon_id=r.get("IconId"), parameters=_function_params(r.xml), datapoints=views,
                locations=[names.get(i, i) for i in others("locations", "typedelement")],
                trades=[names.get(i, i) for i in others("trades", "typedelement")],
                devices=[devices.get(i, i) for i in others("devices", "device")],
                users=[users.get(i, i) for i in others("users", "user")])


@tool("datapoint_list", "KNX data points of a device (name, read/write group address, DPT).",
      {"search": dict(S, description="Text in the name, or a group address like 1/4/30"),
       "device": dict(S, description="Device name or id; default all")})
def datapoint_list(g: Gpa, search: str = "", device: str = ""):
    out = []
    s = search.strip().lower()
    as_ga = str(ga_to_int(s)) if re.fullmatch(r"\d+/\d+/\d+", s) else None
    for col, r in _all_datapoints(g, device or None):
        if as_ga:
            if as_ga not in (r.get("ReadGroupAddress"), r.get("WriteGroupAddress")):
                continue
        elif s not in r.name.lower():
            continue
        out.append(_dp_view(r, col["device"].name))
    return dict(count=len(out), datapoints=out[:500], truncated=len(out) > 500)


@tool("logic_page_list", "Logic pages with the number of blocks and connections.")
def logic_page_list(g: Gpa):
    devices = {d["device"].id: d["device"].name for d in _devices(g)}
    out = []
    for col, p in _logic_pages(g):
        out.append(dict(id=p.id, name=p.get("LogicPageName") or p.name, active=p.get("IsActive"),
                        device=devices.get(p.get("DeviceId") or "", "Drafts (no device)"),
                        nodes=len(g.records(p.links["logicnodes"])), connections=len(g.records(p.links["logicconnections"]))))
    return out


@tool("logic_page_get", "The blocks and connections of one logic page. Blocks list their ports; a data point port "
      "names the group address it uses.", {"page": dict(S, description="Name or id")}, ["page"])
def logic_page_get(g: Gpa, page: str):
    _, p = _find_page(g, page)
    dps = {r.id: _dp_view(r) for _, r in _all_datapoints(g)}
    nodes = []
    for r in g.records(p.links["logicnodes"]):
        v = _node_view(r)
        for port in v["inputs"] + v["outputs"]:
            if "datapoint_id" in port:
                d = dps.get(port["datapoint_id"])
                port["datapoint"] = f'{d["name"]} ({d["read_ga"] or d["write_ga"]})' if d else "MISSING"
        nodes.append(v)
    conns, ids = [], {n["id"] for n in nodes}
    for c in g.records(p.links["logicconnections"]):
        conns.append({"id": c.id, "from": c.get("From"), "from_port": c.get("FromName"), "to": c.get("To"),
                      "to_port": c.get("ToName"), "dangling": c.get("From") not in ids or c.get("To") not in ids})
    return dict(id=p.id, name=p.get("LogicPageName") or p.name, nodes=nodes, connections=conns,
                dangling_connections=sum(c["dangling"] for c in conns))


@tool("change_log_get", "The project's own change log (what was changed and by whom), newest first.",
      {"limit": dict(N, description="Default 30")})
def change_log_get(g: Gpa, limit: int = 30):
    recs = g.records(g.root + "/changes")
    out = [dict(when=r.get("Created"), author=r.get("Author"), key=field(r.xml, "Key") or r.get("SubType")) for r in recs]
    return sorted(out, key=lambda x: x["when"] or "", reverse=True)[: int(limit)]


@tool("record_list", "Low level: list the records of any collection of the service. Start at 'projects' and follow the "
      "links each record reports. Secrets (passwords, PINs, keys) are masked.",
      {"path": dict(S, description="Collection path, e.g. 'projects' or a link returned earlier"),
       "search": dict(S, description="Only records whose XML contains this text. Masked secrets are not searched."),
       "full": dict(B, description="Include each record's XML (can be large)")}, ["path"])
def record_list(g: Gpa, path: str, search: str = "", full: bool = False):
    text = g.get(path)
    if "<Associations" in text[:300]:
        return dict(kind="associations", associations=g.associations(path))
    recs = [r for r in g.records(path) if search.lower() in redact(r.xml).lower()]
    out = []
    for r in recs[:200]:
        item = dict(id=r.id, type=r.type, name=r.name, links={k: g.short(v) for k, v in r.links.items()})
        if full:
            item["xml"] = redact(r.xml)
        out.append(item)
    return dict(kind="records", count=len(recs), records=out, truncated=len(recs) > 200)


@tool("record_get", "Low level: one record with its XML (secrets masked).",
      {"path": dict(S, description="Collection path"), "id": S}, ["path", "id"])
def record_get(g: Gpa, path: str, id: str):
    r = g.record(path, id)
    return dict(id=r.id, type=r.type, name=r.name, etag=r.etag, links={k: g.short(v) for k, v in r.links.items()},
                xml=redact(r.xml))


# ================================================================ write tools: backup

@tool("backup_create", "Copy the working copy of the open project (SQLite) to a backup folder and check it. A backup is "
      "also made automatically before the first write of a session. The folder is a setting of the server "
      "(GPA_MCP_BACKUP_DIR), not of this call.", write=True)
def backup_create(g: Gpa):
    # The backup holds the whole project, passwords included: the caller must not choose where it goes.
    if _flag("GPA_MCP_READONLY"):
        raise GpaError("GPA_MCP_READONLY is set: no backup is written")
    path = g.backup(_backup_dir())
    _state["backup_done"] = g.project().id
    return dict(backup=path, note="To restore: close the project in the Project Assistant first, then put this file back.")


# ================================================================ write tools: KNX data points

def _logical(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9_-]", "", name.replace(" ", "")) or "DataPoint"


def _unique_logical(name: str, used: set) -> str:
    base = _logical(name)
    n, cand = 2, base
    while cand in used:
        cand, n = f"{base}-{n}", n + 1
    return cand


@tool("datapoint_create", "Create a KNX data point on a device. Give the type either as `dpt` (e.g. '9.001', see "
      "datapoint_type_list) or by copying it from an existing data point (`like`).",
      {"name": S, "dpt": dict(S, description="KNX data point type, e.g. 1.001, 5.001, 9.001, 14.x"),
       "like": dict(S, description="Existing data point to copy the type from: name, id or group address"),
       "write_ga": dict(S, description="Group address written to, e.g. 1/4/30"),
       "read_ga": dict(S, description="Group address read / listened to"),
       "device": dict(S, description="Device name or id; only needed with dpt when several devices have KNX data points"),
       "dry_run": DRY}, ["name"], write=True)
def datapoint_create(g: Gpa, name: str, dpt: str = "", like: str = "", write_ga: str = "", read_ga: str = "", device: str = "",
                     dry_run: bool = False):
    if not (write_ga or read_ga):
        raise GpaError("give write_ga, read_ga or both")
    if bool(dpt) == bool(like):
        raise GpaError("give either dpt or like")
    w, r_ = ga_to_int(write_ga), ga_to_int(read_ga)
    pts = _all_datapoints(g)
    for _, r in pts:
        if r.name == name:
            raise GpaError(f"a data point named {name!r} already exists [{r.id}]")
    if like:
        col, tmpl = _find_datapoint(g, like, device or None)
        xml = tmpl.xml
    else:
        cols = _dp_collections(g, device or None)
        if len(cols) != 1:
            raise GpaError("choose a device: " + ", ".join(c["device"].name for c in _dp_collections(g)))
        col = cols[0]
        # any existing data point serves as the frame of the record; everything that depends on the type is replaced
        tmpl = next((r for c, r in pts if c["href"] == col["href"]), None)
        if tmpl is None:
            raise GpaError("this device has no KNX data point yet; create the first one in the Project Assistant")
        xml = tmpl.xml
        try:
            fields = dpt_types.xml_fields(dpt)
        except dpt_types.DptError as e:
            raise GpaError(str(e)) from e
        for k, v in {**fields, "Enabled": "true", "Visible": "true", "Value": "", "LastValue": "", "DefaultValue": ""}.items():
            xml = set_field(xml, k, v)
    logical = _unique_logical(name, {r.get("LogicalName") for _, r in pts})
    for k, v in (("EntityName", name), ("LogicalName", logical), ("ReadGroupAddress", r_), ("WriteGroupAddress", w),
                 ("ReadOperation", "true" if r_ else "false"), ("WriteOperation", "true" if w else "false"),
                 ("ListenerGroupAddresses", "")):
        xml = set_field(xml, k, v)
    plan = dict(name=name, write_ga=ga_to_text(w), read_ga=ga_to_text(r_), dpt=field(xml, "DataTypeKnxString"),
                device=col["device"].name)
    if like:
        plan["type_from"] = tmpl.name
    wanted = {str(w), str(r_)} - {"0"}
    same = [r.name for _, r in pts if wanted & {r.get("ReadGroupAddress"), r.get("WriteGroupAddress")}]
    if same:
        plan["same_address_already_used_by"] = same[:10]
    if dry_run:
        return dict(dry_run=True, would_create=plan)
    info = _guard(g, dry_run)
    new_id = g.create(col["href"], xml)
    return dict(created=dict(plan, id=new_id), **info)


@tool("datapoint_update", "Rename a KNX data point or change its group addresses.",
      {"datapoint": dict(S, description="Name, id or group address"), "name": S,
       "write_ga": dict(S, description="New write address; '0' removes it"),
       "read_ga": dict(S, description="New read address; '0' removes it"), "dry_run": DRY}, ["datapoint"], write=True)
def datapoint_update(g: Gpa, datapoint: str, name: str = "", write_ga: str = "", read_ga: str = "", dry_run: bool = False):
    _, r = _find_datapoint(g, datapoint)
    xml, changes = r.xml, {}
    if name and name != r.name:
        # LogicalName stays as it is: tiles refer to a data point by that name (see _slot_urn).
        xml = set_field(xml, "EntityName", name)
        changes["name"] = [r.name, name]
    for arg, fld, op in ((write_ga, "WriteGroupAddress", "WriteOperation"), (read_ga, "ReadGroupAddress", "ReadOperation")):
        if arg != "":
            n = ga_to_int(arg)
            if str(n) != (r.get(fld) or "0"):
                xml = set_field(set_field(xml, fld, n), op, "true" if n else "false")
                changes[fld] = [ga_to_text(r.get(fld)), ga_to_text(n)]
    if not changes:
        return dict(unchanged=True, id=r.id)
    if dry_run:
        return dict(dry_run=True, id=r.id, would_change=changes)
    info = _guard(g, dry_run)
    g.update(r, xml)
    return dict(updated=r.id, changes=changes, **info)


# ================================================================ write tools: functions (tiles)

@tool("function_update", "Rename a function (tile), change its icon or its parameters (e.g. Unit, DecimalDigits, "
      "ShowOnHomeScreen). See function_get for the parameter names and current values.",
      {"function": dict(S, description="Name or id"), "name": S, "icon_id": S,
       "parameters": {"type": "object", "description": "Parameter name -> new value, e.g. {\"Unit\": \"kWh\"}"},
       "dry_run": DRY}, ["function"], write=True)
def function_update(g: Gpa, function: str, name: str = "", icon_id: str = "", parameters: dict | None = None, dry_run: bool = False):
    r = _find(g.records(g.root + "/channelviews"), function, "function")
    xml, changes = r.xml, {}
    if name and name != r.name:
        xml = set_field(xml, "EntityName", name)
        changes["name"] = [r.name, name]
    if icon_id and icon_id != r.get("IconId"):
        xml = set_field(xml, "IconId", icon_id)
        changes["icon_id"] = [r.get("IconId"), icon_id]
    current = _function_params(r.xml)
    for k, v in (parameters or {}).items():
        if k not in current:
            raise GpaError(f"function has no parameter {k!r}; it has: {', '.join(current)}")
        v = {True: "True", False: "False"}.get(v, v) if isinstance(v, bool) else str(v)
        if v == current[k]["value"]:
            continue
        pat = rf"(<conf:FunctionParameters[^>]*>.*?<{k}\s[^>]*?)(?:/>|>.*?</{k}>)"
        xml, n = re.subn(pat, lambda m: f"{m.group(1).rstrip()}>{html.escape(v, quote=False)}</{k}>", xml, count=1, flags=re.S)
        if not n:
            raise GpaError(f"could not set parameter {k}")
        changes[k] = [current[k]["value"], v]
    if not changes:
        return dict(unchanged=True, id=r.id)
    if dry_run:
        return dict(dry_run=True, id=r.id, would_change=changes)
    info = _guard(g, dry_run)
    g.update(r, xml)
    return dict(updated=r.id, changes=changes, **info)


def _slot_urn(g: Gpa, dp: Record) -> str:
    """The DataPointUrn a tile slot carries for a KNX data point: <device prefix>:<LogicalName>.

    The prefix is taken from a slot that is already in use, because it differs per device model."""
    for f in g.records(g.root + "/channelviews"):
        for v in g.records(f.links["datapointviews"]):
            urn = v.get("DataPointUrn")
            if urn and ":" in urn:
                return urn.rsplit(":", 1)[0] + ":" + (dp.get("LogicalName") or "")
    raise GpaError("no tile in this project is linked to a data point yet; link one by hand first, so its reference can be copied")


@tool("function_assign_datapoint", "Link a KNX data point to one data point slot of a function (tile).",
      {"function": dict(S, description="Name or id"), "slot": dict(S, description="Slot name as shown by function_get, e.g. 'Float', 'OnOff'"),
       "datapoint": dict(S, description="Name, id or group address"),
       "replace": dict(B, description="Replace the data point that is linked now"), "dry_run": DRY},
      ["function", "slot", "datapoint"], write=True)
def function_assign_datapoint(g: Gpa, function: str, slot: str, datapoint: str, replace: bool = False, dry_run: bool = False):
    r = _find(g.records(g.root + "/channelviews"), function, "function")
    view = _find(g.records(r.links["datapointviews"]), slot, "data point slot")
    col, dp = _find_datapoint(g, datapoint)
    existing = [e["uid"] for a in g.associations(view.links["knxdatapoints"]) for e in a["ends"] if e.get("cat") == "knxdatapoint"]
    if dp.id in existing:
        return dict(unchanged=True, note="already linked")
    if existing and not replace:
        raise GpaError(f"slot {view.name!r} is already linked to a data point; pass replace=true to replace it")
    plan = dict(function=r.name, slot=view.name, datapoint=dp.name, replaces=existing)
    urn = _slot_urn(g, dp)
    if dry_run:
        return dict(dry_run=True, would_link=plan)
    info = _guard(g, dry_run)
    if existing:
        g.unlink(view.links["knxdatapoints"])
    g.associate(view, "knxdatapoints", f"{col['href']}/${dp.id}", "knxdatapoint", dp.id)
    view = g.record(r.links["datapointviews"], view.id)
    g.update(view, set_field(view.xml, "DataPointUrn", urn))
    return dict(linked=plan, **info)


@tool("function_create", "Create a function (tile) as a copy of an existing one of the same type: new name, same parameters, "
      "location, trade, device and users. Slots are only linked to the data points given here; the others stay empty.",
      {"like": dict(S, description="Existing function to copy: name or id"), "name": S,
       "datapoints": {"type": "object", "description": "Slot name -> data point (name, id or group address)"},
       "location": dict(S, description="Place it in this location (name or id) instead of the copied one"),
       "dry_run": DRY}, ["like", "name"], write=True)
def function_create(g: Gpa, like: str, name: str, datapoints: dict | None = None, location: str = "", dry_run: bool = False):
    col = g.root + "/channelviews"
    recs = g.records(col)
    src = _find(recs, like, "function")
    if any(r.name == name for r in recs):
        raise GpaError(f"a function named {name!r} already exists")
    src_views = g.records(src.links["datapointviews"])
    targets = {}
    for slot, ref in (datapoints or {}).items():
        targets[_find(src_views, slot, "data point slot").id] = _find_datapoint(g, ref)
    urns = {vid: _slot_urn(g, dp) for vid, (_, dp) in targets.items()}
    links = []
    for link, cat in (("locations", "typedelement"), ("trades", "typedelement"), ("devices", "device"), ("users", "user")):
        links += [(link, cat, e["href"], e["uid"]) for a in g.associations(src.links[link]) for e in a["ends"] if e.get("cat") == cat]
    if location:
        root_href = {}

        def walk(href):
            for t in g.records(href):
                root_href[t.id] = f"{href}/${t.id}"
                if "typedelements" in t.links:
                    walk(t.links["typedelements"])
        walk(g.root + "/typedelements")
        loc = _find([t["record"] for t in _tree(g) if t["type"] == "Location"], location, "location")
        links = [x for x in links if x[0] != "locations"] + [("locations", "typedelement", root_href[loc.id], loc.id)]
    # LogicalName is "<type>-<channel>-<number>"; take the next free number
    m = re.match(r"(.*-)\d+$", src.get("LogicalName") or "")
    xml = set_field(src.xml, "EntityName", name)
    if m:
        used = [int(x.group(1)) for r in recs for x in [re.match(re.escape(m.group(1)) + r"(\d+)$", r.get("LogicalName") or "")] if x]
        xml = set_field(xml, "LogicalName", f"{m.group(1)}{max(used) + 1}")
    plan = dict(name=name, type=(src.get("Urn") or "").rsplit(".", 1)[-1], copied_from=src.name,
                datapoints={v.name: (targets[v.id][1].name if v.id in targets else None) for v in src_views}, links=len(links))
    if dry_run:
        return dict(dry_run=True, would_create=plan)
    info = _guard(g, dry_run)
    new_id = g.create(col, xml)
    try:
        new = g.record(col, new_id)
        for v in src_views:                              # the service does not create the slots itself
            vid = g.create(new.links["datapointviews"], set_field(v.xml, "DataPointUrn", urns.get(v.id, "")))
            if v.id in targets:
                dcol, dp = targets[v.id]
                g.associate(g.record(new.links["datapointviews"], vid), "knxdatapoints", f"{dcol['href']}/${dp.id}", "knxdatapoint", dp.id)
        for link, cat, href, uid in links:
            g.associate(new, link, href, cat, uid)
    except GpaError as e:
        return dict(partial=True, id=new_id, failed=str(e),
                    note="The tile exists but is incomplete. Remove it with function_delete or in the Project Assistant.", **info)
    return dict(created=dict(plan, id=new_id), **info)


@tool("function_delete", "Delete a function (tile) with its slots and links. The KNX data points it used stay. "
      "Pass the exact name or id.", {"function": dict(S, description="Exact name or id"), "dry_run": DRY}, ["function"], write=True)
def function_delete(g: Gpa, function: str, dry_run: bool = False):
    col = g.root + "/channelviews"
    hit = [r for r in g.records(col) if function in (r.id, r.name)]
    if len(hit) != 1:
        raise GpaError(f"{len(hit)} functions are named exactly {function!r}; pass the exact name or the id")
    r = hit[0]
    if dry_run:
        return dict(dry_run=True, would_delete=dict(id=r.id, name=r.name))
    info = _guard(g, dry_run)
    g.delete(r.edit)
    if any(x.id == r.id for x in g.records(col)):
        raise GpaError("the service accepted the delete but the function is still there")
    return dict(deleted=dict(id=r.id, name=r.name), **info)


# ================================================================ write tools: logic

def _set_port_attr(xml: str, block: str, port: str, attr: str, value: str) -> str:
    def fix_block(m):
        def fix_tag(t):
            tag = t.group(0)
            if f'Name="{port}"' not in tag:
                return tag
            v = html.escape(value, quote=True)
            if re.search(rf'\b{attr}="', tag):
                return re.sub(rf'\b{attr}="[^"]*"', f'{attr}="{v}"', tag)
            return re.sub(r"\s*/>$", f' {attr}="{v}" />', tag)
        return re.sub(r"<conf:Parameter\b[^>]*>", fix_tag, m.group(0))
    return re.sub(rf"<conf:{block}>.*?</conf:{block}>", fix_block, xml, count=1, flags=re.S)


@tool("logic_node_add", "Add a block to a logic page as a copy of an existing block of the wanted kind (from any page), "
      "placed at x/y, optionally with another data point and other input values. Ports start unconnected.",
      {"page": dict(S, description="Target page: name or id"), "like": dict(S, description="Id of the block to copy (see logic_page_get)"),
       "x": N, "y": N, "datapoint": dict(S, description="For data point blocks: the data point to use (name, id or group address)"),
       "values": {"type": "object", "description": "Input name -> value, e.g. {\"UpperThreshold\": \"1000\"}"},
       "logic_editor_closed": EDITOR, "dry_run": DRY}, ["page", "like", "x", "y", "logic_editor_closed"], write=True)
def logic_node_add(g: Gpa, page: str, like: str, x: float, y: float, logic_editor_closed: bool, datapoint: str = "",
                   values: dict | None = None, dry_run: bool = False):
    if not logic_editor_closed:
        raise GpaError("leave the Logic Editor in the Project Assistant first, then call again with logic_editor_closed=true")
    _, p = _find_page(g, page)
    src = None
    for _, pg in _logic_pages(g):
        src = next((n for n in g.records(pg.links["logicnodes"]) if n.id == like), src)
    if src is None:
        raise GpaError(f"no logic block with id {like}")
    xml = re.sub(r"<conf:X>[^<]*</conf:X>\s*<conf:Y>[^<]*</conf:Y>", f"<conf:X>{x:g}</conf:X><conf:Y>{y:g}</conf:Y>", src.xml, count=1)
    xml = re.sub(r'\bIsConnected="True"', 'IsConnected="False"', xml)
    plan = dict(page=p.get("LogicPageName") or p.name, type=(src.get("Type") or "").rsplit(".", 1)[-1], x=x, y=y)
    if datapoint:
        col, dp = _find_datapoint(g, datapoint)
        if 'Type="datapoint"' not in xml:
            raise GpaError("this block has no data point port")
        ent = "/" + g.short(col["href"]).split("/", 2)[2] + "/$" + dp.id
        xml = re.sub(r'(Type="datapoint"\s+EntityId=")[^"]*"', lambda m: m.group(1) + ent + '"', xml, count=1)
        read, write = ga_to_text(dp.get("ReadGroupAddress")), ga_to_text(dp.get("WriteGroupAddress"))
        # the same labels as GPA: "1/4/30  -  name" for a block that sends, "-  1/6/21  name" for one that listens
        label = f"{write or read or ''}  -  {dp.name}" if plan["type"] == "DatapointAction" else f"-  {read or write or ''}  {dp.name}"
        xml = set_field(xml, "NodeName", label)
        plan["datapoint"] = dp.name
    for k, v in (values or {}).items():
        if f'Name="{k}"' not in xml:
            raise GpaError(f"block has no input {k!r}; inputs: {[i['name'] for i in _ports(xml, 'Inputs')]}")
        xml = _set_port_attr(xml, "Inputs", k, "Value", str(v))
        plan.setdefault("values", {})[k] = str(v)
    if dry_run:
        return dict(dry_run=True, would_add=plan)
    info = _guard(g, dry_run)
    new_id = g.create(p.links["logicnodes"], xml)
    return dict(added=dict(plan, id=new_id), **info)


@tool("logic_connect", "Draw a connection between two blocks on a logic page: from an output port to an input port.",
      {"page": dict(S, description="Name or id"), "from_node": S, "from_port": dict(S, description="Output name, e.g. 'Output'"),
       "to_node": S, "to_port": dict(S, description="Input name, e.g. 'Input' or 'Trigger'"),
       "allow_multiple": dict(B, description="Also connect when the input already has a connection. GPA allows this: any "
                              "source triggers it"), "logic_editor_closed": EDITOR, "dry_run": DRY},
      ["page", "from_node", "from_port", "to_node", "to_port", "logic_editor_closed"], write=True)
def logic_connect(g: Gpa, page: str, from_node: str, from_port: str, to_node: str, to_port: str,
                  logic_editor_closed: bool, allow_multiple: bool = False, dry_run: bool = False):
    if not logic_editor_closed:
        raise GpaError("leave the Logic Editor in the Project Assistant first, then call again with logic_editor_closed=true")
    _, p = _find_page(g, page)
    nodes = {n.id: n for n in g.records(p.links["logicnodes"])}
    if from_node not in nodes or to_node not in nodes:
        raise GpaError("both blocks must exist on this page (a connection to a missing block crashes the Project Assistant)")
    src, dst = nodes[from_node], nodes[to_node]
    if from_port not in [o["name"] for o in _ports(src.xml, "Outputs")]:
        raise GpaError(f"source block has no output {from_port!r}: {[o['name'] for o in _ports(src.xml, 'Outputs')]}")
    if to_port not in [i["name"] for i in _ports(dst.xml, "Inputs")]:
        raise GpaError(f"target block has no input {to_port!r}: {[i['name'] for i in _ports(dst.xml, 'Inputs')]}")
    for c in g.records(p.links["logicconnections"]):
        if (c.get("To"), c.get("ToName")) == (to_node, to_port):
            if (c.get("From"), c.get("FromName")) == (from_node, from_port):
                raise GpaError(f"this connection already exists [{c.id}]")
            if not allow_multiple:
                raise GpaError(f"input {to_port!r} of the target block is already connected [{c.id}]; pass "
                               "allow_multiple=true to add another source")
    plan = {"from": f"{_node_view(src)['name']}.{from_port}", "to": f"{_node_view(dst)['name']}.{to_port}"}
    if dry_run:
        return dict(dry_run=True, would_connect=plan)
    info = _guard(g, dry_run)
    from .client import now, NS
    xml = (f'<conf:LogicConnection xmlns:conf="{NS}"><conf:EntityId>00000000-0000-0000-0000-000000000000</conf:EntityId>'
           f"<conf:EntityName>My connection</conf:EntityName><conf:Created>{now()}</conf:Created><conf:LastModified>{now()}</conf:LastModified>"
           f"<conf:Author>{html.escape(g.user)}</conf:Author><conf:LineType>ElbowArrow</conf:LineType><conf:From>{from_node}</conf:From>"
           f"<conf:To>{to_node}</conf:To><conf:FromName>{html.escape(from_port)}</conf:FromName><conf:ToName>{html.escape(to_port)}</conf:ToName>"
           "<conf:IsUserModified>False</conf:IsUserModified><conf:ZOrder>1</conf:ZOrder><conf:IsVirtual>False</conf:IsVirtual>"
           "<conf:Segments /></conf:LogicConnection>")
    new_id = g.create(p.links["logicconnections"], xml)
    # the editor also marks both ports as connected; do the same
    g.update(src, _set_port_attr(src.xml, "Outputs", from_port, "IsConnected", "True"))
    dst = g.record(p.links["logicnodes"], to_node)          # re-read: src and dst may be the same block
    g.update(dst, _set_port_attr(dst.xml, "Inputs", to_port, "IsConnected", "True"))
    return dict(connected=dict(plan, id=new_id), **info)


@tool("logic_node_update", "Change input values, the position or the data point of a block on a logic page.",
      {"page": dict(S, description="Name or id"), "node": dict(S, description="Block id"), "x": N, "y": N,
       "values": {"type": "object", "description": "Input name -> value"}, "logic_editor_closed": EDITOR, "dry_run": DRY},
      ["page", "node", "logic_editor_closed"], write=True)
def logic_node_update(g: Gpa, page: str, node: str, logic_editor_closed: bool, x: float | None = None, y: float | None = None,
                      values: dict | None = None, dry_run: bool = False):
    if not logic_editor_closed:
        raise GpaError("leave the Logic Editor in the Project Assistant first, then call again with logic_editor_closed=true")
    _, p = _find_page(g, page)
    r = g.record(p.links["logicnodes"], node)
    xml, v0 = r.xml, _node_view(r)
    if x is not None or y is not None:
        nx, ny = (v0["x"] if x is None else x), (v0["y"] if y is None else y)
        xml = re.sub(r"<conf:X>[^<]*</conf:X>\s*<conf:Y>[^<]*</conf:Y>", f"<conf:X>{nx:g}</conf:X><conf:Y>{ny:g}</conf:Y>", xml, count=1)
    for k, v in (values or {}).items():
        if k not in [i["name"] for i in v0["inputs"]]:
            raise GpaError(f"block has no input {k!r}; inputs: {[i['name'] for i in v0['inputs']]}")
        xml = _set_port_attr(xml, "Inputs", k, "Value", str(v))
    if xml == r.xml:
        return dict(unchanged=True, id=r.id)
    if dry_run:
        return dict(dry_run=True, id=r.id, before=v0, after=_node_view(Record(f"<id>{r.id}</id><content>{xml}</content>")))
    info = _guard(g, dry_run)
    g.update(r, xml)
    return dict(updated=r.id, **info)


def _need_closed(logic_editor_closed: bool):
    if not logic_editor_closed:
        raise GpaError("leave the Logic Editor in the Project Assistant first, then call again with logic_editor_closed=true")


@tool("logic_page_create", "Create an empty logic page as a draft: it belongs to no device and does not run. Assign it to a "
      "device in the Project Assistant after checking it.", {"name": S, "logic_editor_closed": EDITOR, "dry_run": DRY},
      ["name", "logic_editor_closed"], write=True)
def logic_page_create(g: Gpa, name: str, logic_editor_closed: bool, dry_run: bool = False):
    from .client import now, NS
    _need_closed(logic_editor_closed)
    if not name.strip():
        raise GpaError("give the page a name")
    pages = _logic_pages(g)
    if any((p.get("LogicPageName") or p.name) == name for _, p in pages):
        raise GpaError(f"a logic page named {name!r} already exists")
    cols = {c for c, _ in pages}
    if len(cols) != 1:
        raise GpaError("create the first logic page in the Project Assistant; new ones are placed next to it")
    if dry_run:
        return dict(dry_run=True, would_create=dict(name=name, state="draft"))
    info = _guard(g, dry_run)
    index = max([int(p.get("SmartIndex")) for _, p in pages if (p.get("SmartIndex") or "").isdigit()] or [0]) + 1
    n, t = html.escape(name, quote=False), now()
    xml = (f'<conf:Logicpage xmlns:conf="{NS}"><conf:EntityId>{ZERO_ID}</conf:EntityId><conf:EntityName>{n}</conf:EntityName>'
           f"<conf:Created>{t}</conf:Created><conf:LastModified>{t}</conf:LastModified><conf:Author>{html.escape(g.user)}</conf:Author>"
           f"<conf:LogicPageName>{n}</conf:LogicPageName><conf:SmartIndex>{index}</conf:SmartIndex><conf:DeviceId>{ZERO_ID}</conf:DeviceId>"
           "<conf:IsActive>True</conf:IsActive><conf:Tags></conf:Tags></conf:Logicpage>")
    return dict(created=dict(id=g.create(cols.pop(), xml), name=name, state="draft"), **info)


def _remove_connection(g: Gpa, p: Record, c: Record) -> None:
    """Delete a connection and clear IsConnected on ports that have no other connection left."""
    g.delete(c.edit)
    rest = g.records(p.links["logicconnections"])
    for block, end, end_name in (("Outputs", "From", "FromName"), ("Inputs", "To", "ToName")):
        node, port = c.get(end), c.get(end_name)
        if any((x.get(end), x.get(end_name)) == (node, port) for x in rest):
            continue
        r = next((n for n in g.records(p.links["logicnodes"]) if n.id == node), None)
        if r is not None:
            xml = _set_port_attr(r.xml, block, port, "IsConnected", "False")
            if xml != r.xml:
                g.update(r, xml)


@tool("logic_disconnect", "Remove one connection from a logic page.",
      {"page": dict(S, description="Name or id"), "connection": dict(S, description="Connection id, see logic_page_get"),
       "logic_editor_closed": EDITOR, "dry_run": DRY}, ["page", "connection", "logic_editor_closed"], write=True)
def logic_disconnect(g: Gpa, page: str, connection: str, logic_editor_closed: bool, dry_run: bool = False):
    _need_closed(logic_editor_closed)
    _, p = _find_page(g, page)
    c = g.record(p.links["logicconnections"], connection)
    if dry_run:
        return dict(dry_run=True, would_remove=dict(id=c.id, from_port=c.get("FromName"), to_port=c.get("ToName")))
    info = _guard(g, dry_run)
    _remove_connection(g, p, c)
    return dict(removed=c.id, **info)


@tool("logic_node_delete", "Delete a block from a logic page. Its connections are removed first.",
      {"page": dict(S, description="Name or id"), "node": dict(S, description="Block id"), "logic_editor_closed": EDITOR,
       "dry_run": DRY}, ["page", "node", "logic_editor_closed"], write=True)
def logic_node_delete(g: Gpa, page: str, node: str, logic_editor_closed: bool, dry_run: bool = False):
    _need_closed(logic_editor_closed)
    _, p = _find_page(g, page)
    r = g.record(p.links["logicnodes"], node)
    others = [n for n in g.records(p.links["logicnodes"]) if node in (n.get("ParentNode"), n.get("PreviousNode"), n.get("NextNode"))]
    if others or (r.get("IsConverter") or "").lower() == "true":
        raise GpaError("this block has or is a converter on an output; remove it in the Logic Editor")
    conns = [c for c in g.records(p.links["logicconnections"]) if node in (c.get("From"), c.get("To"))]
    plan = dict(id=r.id, name=r.get("NodeName"), connections=[c.id for c in conns])
    if dry_run:
        return dict(dry_run=True, would_delete=plan)
    info = _guard(g, dry_run)
    for c in conns:
        _remove_connection(g, p, c)
    g.delete(g.record(p.links["logicnodes"], node).edit)
    return dict(deleted=plan, **info)


# ================================================================ raw writes (off by default)

def _raw():
    if not _flag("GPA_MCP_RAW_WRITE"):
        raise GpaError("raw writes are switched off. Set GPA_MCP_RAW_WRITE=1 to allow them. A record that refers to "
                       "something that does not exist can crash the Project Assistant.")


@tool("record_update", "Low level, off by default: replace a record's XML. Read it with record_get first and send back "
      "the whole XML with your change.", {"path": S, "id": S, "xml": S, "dry_run": DRY}, ["path", "id", "xml"], write=True)
def record_update(g: Gpa, path: str, id: str, xml: str, dry_run: bool = False):
    _raw()
    r = g.record(path, id)
    if "***" in xml:
        raise GpaError("the XML contains masked secrets (***); raw updates of records with secrets are not supported")
    if root_name(xml) != r.type:
        raise GpaError(f"record is a {r.type}, the XML is a {root_name(xml)}")
    if dry_run:
        return dict(dry_run=True, id=id, changed=xml != r.xml)
    info = _guard(g, dry_run)
    g.update(r, xml)
    return dict(updated=id, **info)


@tool("record_create", "Low level, off by default: create a record in a collection from XML. Returns the id the service assigned.",
      {"path": S, "xml": S, "dry_run": DRY}, ["path", "xml"], write=True)
def record_create(g: Gpa, path: str, xml: str, dry_run: bool = False):
    _raw()
    if dry_run:
        return dict(dry_run=True, would_create=root_name(xml), collection=g.short(path))
    info = _guard(g, dry_run)
    return dict(created=g.create(path, xml), **info)


@tool("record_delete", "Low level, off by default, EXPERIMENTAL: delete a record. Deleting something that other "
      "records refer to can crash the Project Assistant.", {"path": dict(S, description="Collection path"), "id": S, "dry_run": DRY},
      ["path", "id"], write=True, experimental=True)
def record_delete(g: Gpa, path: str, id: str, dry_run: bool = False):
    _raw()
    _experimental()
    r = g.record(path, id)
    if dry_run:
        return dict(dry_run=True, would_delete=dict(id=r.id, type=r.type, name=r.name))
    info = _guard(g, dry_run)
    g.delete(r.edit or f"{path}/${id}")
    return dict(deleted=dict(id=r.id, type=r.type, name=r.name), **info)
