"""Create any logic block type that the Project Assistant has installed, without a block to copy.

Gira's block libraries lie under %ProgramData%\\Gira\\Gira Project Assistant\\LogicNodes, one folder per package and
version. Each describes its own blocks: a small PowerShell script loads the library, creates the block object the way the
editor does, applies the wanted values and reports the resulting inputs and outputs. Nothing is executed on a device and
no Gira code or data is part of this repository.
"""
from __future__ import annotations

import base64
import hashlib
import html
import io
import json
import os
import re
import subprocess
import zipfile
from concurrent.futures import ThreadPoolExecutor

from .client import Gpa, GpaError, NS, now, set_field
from .tools import DRY, EDITOR, N, S, _find_page, _guard, _need_closed, tool

# The window stores these differently from what the library describes; they can only be copied.
COPY_ONLY = {"DatapointEvent": "it is bound to a data point", "DatapointAction": "it is bound to a data point",
             "NumericCompare": "the window stores its own presets for it"}
_catalogue: dict[tuple, list[dict]] = {}

_SCRIPT = r"""
$ErrorActionPreference='Stop'
[Console]::OutputEncoding=New-Object Text.UTF8Encoding $false
$q=[Console]::In.ReadToEnd() | ConvertFrom-Json
$om=$null
foreach($l in $q.libraries){ $f=Join-Path $l.dir 'LogicModule.ObjectModel.dll'; if(-not $om -and (Test-Path -LiteralPath $f)){ $om=$f } }
if(-not $om){ throw 'LogicModule.ObjectModel.dll not found' }
[void][Reflection.Assembly]::LoadFrom($om)
$refs=@($om,'System.dll','System.Core.dll')
try { $refs+=[Reflection.Assembly]::Load('netstandard, Version=2.0.0.0, Culture=neutral, PublicKeyToken=cc7b13ffcd2ddd51').Location } catch {}
Add-Type -ReferencedAssemblies $refs -TypeDefinition @'
using System; using System.Globalization; using LogicModule.ObjectModel; using LogicModule.ObjectModel.TypeSystem;
public class Ctx : INodeContext, ISchedulerService, IPersistenceService, IEditorService, IDataPointService {
  ITypeService ts = new TypeService();
  public static object Make(Type t) { return Activator.CreateInstance(t, new object[]{ new Ctx() }); }
  public static void Put(object target, string s) {
    var c = CultureInfo.InvariantCulture; var o = (IValueObject)target; object v = s;
    if (o is BoolValueObject) v = bool.Parse(s);
    else if (o is TimeSpanValueObject) v = TimeSpan.ParseExact(s, "c", c);
    else if (o is IntValueObject) v = int.Parse(s, c); else if (o is DoubleValueObject) v = double.Parse(s, NumberStyles.Float, c);
    else if (o is ByteValueObject) v = byte.Parse(s, c); else if (o is UShortValueObject) v = ushort.Parse(s, c);
    else if (o is UIntValueObject) v = uint.Parse(s, c); else if (o is LongValueObject) v = long.Parse(s, c); else if (o is ULongValueObject) v = ulong.Parse(s, c);
    else if (o is EnumValueObject) { if (!((EnumValueObject)o).AllowedValues.Contains(s)) throw new ArgumentException("allowed: " + string.Join(", ", ((EnumValueObject)o).AllowedValues)); }
    o.Value = v;
  }
  public static string Get(object target) { var v = ((IValueObject)target).Value; return v is bool ? ((bool)v ? "TRUE" : "FALSE") : Convert.ToString(v, CultureInfo.InvariantCulture); }
  public T GetService<T>() where T : INodeContextService { object o = typeof(T)==typeof(ITypeService) ? (object)ts : (object)this; return (T)o; }
  public DateTime Now { get { return DateTime.Now; } }
  public SchedulerToken InvokeIn(TimeSpan t, Action a) { return new SchedulerToken(); }
  public SchedulerToken InvokeAt(DateTime t, Action a) { return new SchedulerToken(); }
  public bool Remove(SchedulerToken t) { return true; }
  public void SetValue(ILogicNode n, string k, string v) {} public string GetValue(ILogicNode n, string k) { return null; } public void DeleteValue(ILogicNode n, string k) {}
  class Tok : ISharedTypeToken { public void Unregister() {} }
  public void ClearAllSharedTypeRegistration(ILogicNode n) {} public ISharedTypeToken RegisterSharedType(ILogicNode n, IValueObject[] v) { return new Tok(); } public void SetNodeName(ILogicNode n, string s) {}
  public void RegisterEvent(string s, IValueObject v) {} public void UnregisterEvent(IValueObject v) {} public object GetValue(string s, IPortType p) { return null; } public void SetValue(string s, IValueObject v) {}
}
'@
$PA=[LogicModule.ObjectModel.PortAttribute]; $IA=[LogicModule.ObjectModel.InputAttribute]; $OA=[LogicModule.ObjectModel.OutputAttribute]; $EV=[LogicModule.ObjectModel.TypeSystem.EnumValueObject]
function Ports($n){ $seen=@{}
  foreach($p in $n.GetType().GetProperties()){ $a=$p.GetCustomAttributes($true)|Where-Object{ $PA.IsInstanceOfType($_) }|Select-Object -First 1; if(-not $a){continue}
    foreach($o in @($p.GetValue($n,$null))){ if($null -eq $o -or $seen[$o.Name]){continue}; $seen[$o.Name]=1
      $r=@{name=$o.Name;type=$o.PortType.Name;order=$a.DisplayOrder;shown=$a.IsDefaultShown;output=$OA.IsInstanceOfType($a);value=$null;input=$null;allowed=$null;obj=$o}
      if($IA.IsInstanceOfType($a)){ $r.input=$a.IsInput }; if($o.HasValue){ $r.value=[Ctx]::Get($o) }; if($EV.IsInstanceOfType($o)){ $r.allowed=@($o.AllowedValues) }; $r } } }
$out=@()
foreach($l in $q.libraries){
  $h=Join-Path $l.dir 'LogicModule.Nodes.Helpers.dll'; if(Test-Path -LiteralPath $h){ [void][Reflection.Assembly]::LoadFrom($h) }
  $asm=[Reflection.Assembly]::LoadFrom((Join-Path $l.dir $l.assembly))
  foreach($name in $l.types){ $e=@{type=$name;error=$null;ports=@()}
    try { $n=[Ctx]::Make($asm.GetType($name,$true)); $todo=@($q.values)
      while($todo.Count){ $left=@(); $ps=@(Ports $n)
        foreach($v in $todo){ $hit=$ps|Where-Object{ $_.name -eq $v.name -and -not $_.output }|Select-Object -First 1
          if($hit){ try { [Ctx]::Put($hit.obj,$v.value) } catch { $x=$_.Exception; while($x.InnerException){$x=$x.InnerException}; throw "$($v.name)=$($v.value): $($x.Message)" } } else { $left+=$v } }
        if($left.Count -eq $todo.Count){ throw "no input named $(($left|ForEach-Object{$_.name}) -join ', '); inputs: $(($ps|Where-Object{-not $_.output}|ForEach-Object{$_.name}) -join ', ')" }
        $todo=$left }
      $e.ports=@(Ports $n|ForEach-Object{ $_.Remove('obj'); $_ })
    } catch { $x=$_.Exception; while($x.InnerException){$x=$x.InnerException}; $e.error=$x.Message }
    $out+=$e } }
ConvertTo-Json -InputObject @($out) -Depth 6 -Compress
"""


def library_root() -> str:
    return os.environ.get("GPA_LOGIC_NODES_DIR") or os.path.join(
        os.environ.get("ProgramData", r"C:\ProgramData"), "Gira", "Gira Project Assistant", "LogicNodes")


def _version(text: str) -> tuple:
    return tuple(int(x) for x in re.findall(r"\d+", text))


def libraries(prefer: str = "") -> list[dict]:
    """Installed packages, one version each: `prefer` where it is installed, otherwise the newest."""
    root, out = library_root(), []
    for package in sorted(os.listdir(root)) if os.path.isdir(root) else []:
        if not os.path.isdir(os.path.join(root, package)):
            continue
        versions = [v for v in os.listdir(os.path.join(root, package))
                    if os.path.isfile(os.path.join(root, package, v, "Manifest.json"))]
        if versions:
            out.append(_library(package, prefer if prefer in versions else max(versions, key=_version)))
    if not out:
        raise GpaError(f"no logic block libraries found in {root}; set GPA_LOGIC_NODES_DIR")
    return out


def _library(package: str, version: str) -> dict:
    folder = os.path.join(library_root(), package, version)
    with open(os.path.join(folder, "Manifest.json"), encoding="utf-8-sig") as f:
        m = json.load(f)
    return dict(package=package, version=version, dir=folder, assembly=m["Assembly"], needs=m.get("DependentFiles") or [],
                nodes={n["Type"]: n for n in m["Nodes"]})


def _shared_code(lib: dict) -> str:
    """Fingerprint of the shared DLLs a package was built with. Packages with different ones cannot share a process."""
    h = hashlib.sha256()
    for name in ("LogicModule.ObjectModel.dll", "LogicModule.Nodes.Helpers.dll"):
        path = os.path.join(lib["dir"], name)
        if os.path.isfile(path):
            with open(path, "rb") as f:
                h.update(f.read())
    return h.hexdigest()


def describe(libs: list[dict], values: dict | None = None) -> list[dict]:
    """Ask the libraries for the ports of their blocks; `values` are applied first and checked by Gira's own code."""
    groups: dict[str, list[dict]] = {}
    for lib in libs:
        groups.setdefault(_shared_code(lib), []).append(lib)
    with ThreadPoolExecutor(max_workers=4) as pool:
        return [d for part in pool.map(lambda group: _describe(group, values), groups.values()) for d in part]


def _describe(libs: list[dict], values: dict | None) -> list[dict]:
    query = dict(values=[dict(name=k, value=_text(v)) for k, v in (values or {}).items()],
                 libraries=[dict(dir=b["dir"], assembly=b["assembly"], types=list(b["nodes"])) for b in libs])
    try:
        # the script goes in on the command line, so no script file is written anywhere
        r = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-EncodedCommand",
                            base64.b64encode(_SCRIPT.encode("utf-16-le")).decode()],
                           input=json.dumps(query), capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120)
    except (OSError, subprocess.SubprocessError) as e:
        raise GpaError(f"could not read the block libraries: {e}") from e
    start = r.stdout.find("[")
    if r.returncode or start < 0:
        raise GpaError(f"could not read the block libraries: {re.sub(r'<[^>]+>', ' ', r.stderr)[-400:].strip()}")
    return json.loads(r.stdout[start:])


def _text(v) -> str:
    return ("TRUE" if v else "FALSE") if isinstance(v, bool) else str(v)


def short(type_name: str) -> str:
    return type_name.rsplit(".", 1)[-1]


def _label(node: dict) -> str:
    return (node.get("Name") or {}).get("en") or short(node["Type"])


def split_ports(ports: list[dict]) -> tuple[list[dict], list[dict]]:
    """(inputs, outputs) in the order the window stores them."""
    ports = sorted(ports, key=lambda p: p["order"])
    return [p for p in ports if not p["output"]], [p for p in ports if p["output"]]


def node_record(lib: dict, type_name: str, ports: list[dict], container: str, x: float, y: float, author: str) -> str:
    """The LogicNode record, field for field as the window writes it."""
    def esc(v):
        return html.escape(str(v), quote=True)

    ins, outs = split_ports(ports)
    a = []
    for p in ins:
        t = 'IsNull="TRUE"' if p["value"] is None else f'IsNull="FALSE" Value="{esc(p["value"])}"'
        t += f' Name="{esc(p["name"])}" IsVisible="{p["shown"]}" EffectivePortType="{esc(p["type"])}"'
        if p["input"] is not None:
            t += f' IsInput="{p["input"]}"' + (' IsConnected="False"' if p["input"] else "")
        a.append(f'<conf:Parameter {t} MinimalPortType="{esc(p["type"])}" />')
    b = [f'<conf:Parameter Name="{esc(p["name"])}" IsVisible="{p["shown"]}" IsConnected="False" '
         f'EffectivePortType="{esc(p["type"])}" />' for p in outs]
    node, t = lib["nodes"][type_name], now()
    return (f'<conf:LogicNode xmlns:conf="{NS}"><conf:EntityId>00000000-0000-0000-0000-000000000000</conf:EntityId>'
            f"<conf:EntityName>My node</conf:EntityName><conf:Created>{t}</conf:Created><conf:LastModified>{t}</conf:LastModified>"
            f"<conf:Author>{html.escape(author)}</conf:Author><conf:Type>{html.escape(type_name)}</conf:Type><conf:Category></conf:Category>"
            f"<conf:NodeName>{html.escape(_label(node))}</conf:NodeName><conf:Version>{lib['version']}</conf:Version>"
            f"<conf:FileContainerId>{container}</conf:FileContainerId><conf:Location><conf:X>{x:g}</conf:X><conf:Y>{y:g}</conf:Y></conf:Location>"
            f"<conf:Inputs>{''.join(a)}</conf:Inputs><conf:Outputs>{''.join(b)}</conf:Outputs>"
            # the library marks types that CAN be attached to an output; a block of its own is stored as False
            "<conf:IsConverter>False</conf:IsConverter><conf:PortName></conf:PortName>"
            "<conf:PreviousNode></conf:PreviousNode><conf:NextNode></conf:NextNode><conf:ParentNode></conf:ParentNode>"
            "<conf:SelectedNodeColor>#FFFFFFFF</conf:SelectedNodeColor><conf:Notes></conf:Notes></conf:LogicNode>")


def package_file(lib: dict) -> tuple[bytes, str]:
    """(zip of the package folder, size as the window records it: the block DLL and its dependencies in KB)."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for folder, _dirs, files in sorted(os.walk(lib["dir"])):
            for f in sorted(files):
                full = os.path.join(folder, f)
                z.write(full, os.path.relpath(full, lib["dir"]).replace("\\", "/"))
    size = sum(os.path.getsize(os.path.join(lib["dir"], f)) for f in [lib["assembly"], *lib["needs"]]) / 1024
    return buf.getvalue(), f"{size:g}"


def _containers(g: Gpa) -> tuple[str, list]:
    for app in g.records(g.root + "/applications"):
        if "filecontainers" in app.links and "logic" in app.links:
            return app.links["filecontainers"], g.records(app.links["filecontainers"])
    raise GpaError("this project has no logic application")


def add_library(g: Gpa, lib: dict) -> str:
    """Store a block library in the project, like the editor does when a block of it is used first. Returns its id."""
    col, _ = _containers(g)
    data, size = package_file(lib)
    t = now()
    cid = g.create(col, f'<conf:FileContainer xmlns:conf="{NS}"><conf:EntityId>00000000-0000-0000-0000-000000000000</conf:EntityId>'
                        f"<conf:EntityName>My file</conf:EntityName><conf:Created>{t}</conf:Created><conf:LastModified>{t}</conf:LastModified>"
                        f"<conf:Author>{html.escape(g.user)}</conf:Author><conf:FileName>{html.escape(lib['package'])}</conf:FileName>"
                        f"<conf:FileVersion>{lib['version']}</conf:FileVersion><conf:FileUri></conf:FileUri>"
                        f"<conf:FlashSize>{size}</conf:FlashSize></conf:FileContainer>")
    rec = g.record(col, cid)
    try:
        fid = g.upload(rec.links["logicnodecollection"], data)
        path = g.short(rec.edit)
        g.update(rec, set_field(rec.xml, "FileUri", f"{path[path.index('/applications/'):]}/logicnodecollection/${fid}"))
    except Exception:
        g.delete(rec.edit)                         # never leave a library record without its file
        raise
    return cid


def _pick(libs: list[dict], block: str) -> tuple[dict, str]:
    want = block.strip().lower()
    every = [(b, t) for b in libs for t in b["nodes"]]
    # the type goes first: Gira's English names of Multiplexer and Demultiplexer are swapped
    hits = ([h for h in every if h[1].lower() == want] or [h for h in every if short(h[1]).lower() == want]
            or [(b, t) for b, t in every if _label(b["nodes"][t]).lower() == want])
    if len(hits) != 1:
        raise GpaError(f"several block types match {block!r}, use one of {[t for _, t in hits]}" if hits else
                       f"no installed block type {block!r}; see logic_block_types")
    return hits[0]


@tool("logic_block_types", "All logic block types installed with the Project Assistant, with their inputs, defaults, allowed "
      "values and outputs. Use it before logic_block_create.", {"search": dict(S, description="Part of the type or name")})
def logic_block_types(g: Gpa, search: str = ""):
    libs = libraries()
    key = tuple((b["package"], b["version"]) for b in libs)
    if key not in _catalogue:
        _catalogue[key] = describe(libs)
    lib_of = {t: b for b in libs for t in b["nodes"]}
    out = []
    for d in _catalogue[key]:
        lib = lib_of[d["type"]]
        name = _label(lib["nodes"][d["type"]])
        if search.lower() not in (d["type"] + " " + name).lower():
            continue
        e = dict(type=d["type"] if sum(short(t) == short(d["type"]) for t in lib_of) > 1 else short(d["type"]), name=name, library=lib["package"], version=lib["version"])
        if d["error"]:
            e["problem"] = d["error"]
        else:
            ins, outs = split_ports(d["ports"])
            e["inputs"] = [{k: v for k, v in dict(name=p["name"], type=p["type"], default=p["value"], allowed=p["allowed"]).items()
                            if v is not None} for p in ins]
            e["outputs"] = [p["name"] for p in outs]
        if short(d["type"]) in COPY_ONLY:
            e["copy_only"] = COPY_ONLY[short(d["type"])] + "; use logic_node_add"
        out.append(e)
    return out


@tool("logic_block_create", "Add a block of any installed type to a logic page, also when the project has no such block yet. "
      "Its library is added to the project if needed. For data point blocks use logic_node_add.",
      {"page": dict(S, description="Target page: name or id"),
       "block": dict(S, description="Type or English name, e.g. OnOffDelay (see logic_block_types)"), "x": N, "y": N,
       "values": {"type": "object", "description": "Input name -> value, e.g. {\"OffDelayBy\": \"00:05:00\"}. Times are "
                  "[days.]hh:mm:ss. Values such as InputCount change which inputs the block has."},
       "logic_editor_closed": EDITOR, "dry_run": DRY}, ["page", "block", "x", "y", "logic_editor_closed"], write=True)
def logic_block_create(g: Gpa, page: str, block: str, x: float, y: float, logic_editor_closed: bool,
                       values: dict | None = None, dry_run: bool = False):
    _need_closed(logic_editor_closed)
    _, p = _find_page(g, page)
    _, have = _containers(g)
    used = [c.get("FileVersion") or "" for c in have]
    libs = libraries(max(used, key=_version) if used else "")
    lib, type_name = _pick(libs, block)
    if short(type_name) in COPY_ONLY:
        raise GpaError(f"{short(type_name)} cannot be created from the library: {COPY_ONLY[short(type_name)]}. "
                       "Copy an existing one with logic_node_add.")
    container = next((c for c in have if c.get("FileName") == lib["package"]), None)
    if container is not None and container.get("FileVersion") != lib["version"]:
        version = container.get("FileVersion") or ""
        if not os.path.isfile(os.path.join(library_root(), lib["package"], version, "Manifest.json")):
            raise GpaError(f"the project uses {lib['package']} {version}, which is not installed on this PC")
        lib = _library(lib["package"], version)
        if type_name not in lib["nodes"]:
            raise GpaError(f"{short(type_name)} does not exist in {lib['package']} {version}, the version this project uses")
    d = describe([dict(lib, nodes={type_name: lib["nodes"][type_name]})], values)[0]
    if d["error"]:
        raise GpaError(f"{short(type_name)}: {d['error']}")
    ins, outs = split_ports(d["ports"])
    plan = dict(page=p.get("LogicPageName") or p.name, type=short(type_name), x=x, y=y,
                inputs={i["name"]: i["value"] for i in ins}, outputs=[o["name"] for o in outs])
    if container is None:
        plan["adds_library"] = f"{lib['package']} {lib['version']}"
    if dry_run:
        return dict(dry_run=True, would_add=plan)
    info = _guard(g, dry_run)
    cid = container.id if container is not None else add_library(g, lib)
    new_id = g.create(p.links["logicnodes"], node_record(lib, type_name, d["ports"], cid, x, y, g.user))
    return dict(added=dict(plan, id=new_id), **info)
