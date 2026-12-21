"""Client for the local configuration service of the Gira Project Assistant (GPA).

The GPA window is a front end for a Windows service that serves the open project as Atom/XML over
HTTP on 127.0.0.1. This module talks to that service. It is unofficial: the interface is not
documented by Gira and may change with any GPA release.

Safety rules built in here (each one comes from a real crash):
  * Only ports that Windows http.sys lists for 127.0.0.1 are contacted, and only under
    /service/configuration/. The service also owns raw socket ports (notifications, client
    intercom); plain HTTP sent to those crashed the service.
  * Ids are always taken from the service's answer, never from what was sent.
"""
from __future__ import annotations

import base64
import datetime
import html
import os
import re
import sqlite3
import subprocess
import urllib.error
import urllib.request
import uuid

BASE_PATH = "/service/configuration/"
FIXED_PORTS = {49149, 49150}          # manager and default instance: no project behind them
_chosen: dict = {}                      # "port" and "id" of the project opened with open_project, for later calls
ATOM_ENTRY = "application/atom+xml;type=entry"
ASSOCIATIONS = "application/xml;type=associations"
NS = "http://service.schema.gira.de/configuration"
# Fields that must never leave the machine through a tool result.
SECRET_FIELDS = ("Password", "PinCode", "SdaAuthorizationKey", "SdaAuthorizationKeyName", "EmailAddress",
                 "LastSetSdaPortalEmail", "PasswordComment", "DevicePassword", "Key", "Secret", "Token")


class GpaError(RuntimeError):
    pass


# ---------------------------------------------------------------- small XML helpers (text based)
# Records are edited as text so that everything the service sent is returned unchanged on a PUT.

def field(xml: str, name: str) -> str | None:
    """Text of the first <conf:name> element, unescaped. None if absent."""
    m = re.search(rf"<conf:{name}(?:\s[^>]*)?>(.*?)</conf:{name}>", xml, re.S)
    if m:
        return html.unescape(m.group(1))
    return "" if re.search(rf"<conf:{name}(?:\s[^>]*)?/>", xml) else None


def set_field(xml: str, name: str, value) -> str:
    """Replace the text of the first <conf:name> element (keeps its attributes)."""
    val = html.escape(str(value), quote=False)
    pat = rf"<conf:{name}((?:\s[^>]*?)?)(?:>.*?</conf:{name}>|\s*/>)"
    if not re.search(pat, xml, re.S):
        raise GpaError(f"record has no field {name}")
    return re.sub(pat, lambda m: f"<conf:{name}{m.group(1).rstrip()}>{val}</conf:{name}>", xml, count=1, flags=re.S)


def root_name(xml: str) -> str:
    m = re.match(r"\s*<(?:conf:)?([A-Za-z0-9_]+)", xml)
    return m.group(1) if m else "?"


def redact(xml: str) -> str:
    for f in SECRET_FIELDS:
        xml = re.sub(rf"(<conf:{f}(?:\s[^>]*)?>)[^<]+(</conf:{f}>)", r"\1***\2", xml)
    return xml


def ga_to_int(text: str) -> int:
    """'1/4/30' -> 3102 (main*2048 + middle*256 + sub), the form GPA stores. '' or None -> 0."""
    if text in (None, "", "0"):
        return 0
    parts = [int(x) for x in str(text).split("/")]
    if len(parts) != 3 or not (0 <= parts[0] <= 31 and 0 <= parts[1] <= 7 and 0 <= parts[2] <= 255):
        raise GpaError(f"not a 3-level group address: {text!r}")
    return (parts[0] << 11) | (parts[1] << 8) | parts[2]


def ga_to_text(value) -> str | None:
    try:
        n = int(value)
    except (TypeError, ValueError):
        return None
    return None if n <= 0 else f"{n >> 11}/{(n >> 8) & 7}/{n & 255}"


def now() -> str:
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f0Z")


# ---------------------------------------------------------------- discovery

def discover_ports() -> list[int]:
    """Ports that http.sys serves on 127.0.0.1, minus the two fixed GPA ports.

    One port appears per project that is open in the Project Assistant."""
    try:
        out = subprocess.run(["netsh", "http", "show", "servicestate", "view=requestq"],
                             capture_output=True, text=True, timeout=30).stdout
    except (OSError, subprocess.SubprocessError) as e:
        raise GpaError(f"could not ask Windows for the service ports (netsh): {e}") from e
    return sorted({int(p) for p in re.findall(r"HTTP://127\.0\.0\.1:(\d+):", out, re.I)} - FIXED_PORTS - {manager_port()})


def manager_port() -> int:
    return int(os.environ.get("GPA_MANAGER_PORT") or 49149)


def database_dir() -> str:
    return os.environ.get("GPA_DB_DIR") or os.path.join(os.environ.get("ProgramData", r"C:\ProgramData"), "Gira",
                                                         "Gira Project Assistant", "Service", "Configuration", "Db")


def projects_on_disk() -> list[dict]:
    """Projects in the service's database folder, read from their small description files."""
    out, folder = [], database_dir()
    for f in sorted(os.listdir(folder)) if os.path.isdir(folder) else []:
        pid = f[:-3]
        if not re.fullmatch(r"[0-9a-fA-F]{8}(-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}\.db", f):
            continue
        try:
            with open(os.path.join(folder, pid + ".mgpa"), encoding="utf-8-sig") as h:
                x = h.read()
        except OSError:
            continue                    # a database without description is not offered by the window either
        out.append(dict(id=pid, name=field(x, "EntityName") or "", version=field(x, "Version"), last_modified=field(x, "LastModified"),
                        password_protected=bool(field(x, "Password"))))
    return out


def open_project(project_id: str, user: str) -> int:
    """Ask the service to serve a project, as the window does when it opens one. Returns the project's port."""
    if not any(p["id"] == project_id for p in projects_on_disk()):
        raise GpaError(f"no project {project_id} in {database_dir()}")       # the service must never see an unknown id
    port = manager_port()
    body = f'<conf:Project xmlns:conf="{NS}"><conf:EntityId>{project_id}</conf:EntityId></conf:Project>'
    r = urllib.request.Request(f"http://127.0.0.1:{port}{BASE_PATH}operations/GetPortForProject?baseurl=projects/${project_id}",
                               data=body.encode(), method="POST", headers={
                                   "Content-Type": "application/xml",
                                   "Authorization": "Basic " + base64.b64encode((user + ":").encode()).decode()})
    try:
        with urllib.request.urlopen(r, timeout=90) as f:
            text = f.read().decode("utf-8-sig", "replace")
    except urllib.error.HTTPError as e:
        raise GpaError(f"the service refused to open the project: HTTP {e.code} {_plain(e.read().decode('utf-8', 'replace'))}") from e
    except OSError as e:
        raise GpaError(f"the Windows service GPAService does not answer on port {port}; is it running? ({e})") from e
    m = re.search(r"<Port>(\d+)</Port>", text)
    if not m:
        raise GpaError(f"unexpected answer of the service: {_plain(text)}")
    _chosen.update(port=int(m.group(1)), id=project_id)
    return _chosen["port"]


class Record:
    """One Atom entry: the record XML plus what is needed to change it."""

    def __init__(self, entry_xml: str):
        self.id = re.search(r"<id>([^<]+)", entry_xml).group(1)
        m = re.search(r"<content[^>]*>(.*)</content>", entry_xml, re.S)
        self.xml = m.group(1) if m else ""
        m = re.search(r"<etag[^>]*>([^<]+)", entry_xml)
        self.etag = m.group(1) if m else None
        self.links: dict[str, str] = {}
        self.link_kinds: dict[str, str] = {}
        self.link_uaids: dict[str, str] = {}      # association type of a link, needed to create one
        self.edit = None
        for tag in re.findall(r"<link\b[^>]*>", entry_xml):
            a = dict(re.findall(r'(\w+)="([^"]*)"', tag))
            if a.get("rel") == "edit":
                self.edit = a.get("href")
            elif a.get("qname"):
                self.links[a["qname"]] = a.get("href", "")
                self.link_uaids[a["qname"]] = a.get("uaid", "")
                self.link_kinds[a["qname"]] = "associations" if "associations" in a.get("type", "") else "feed"

    @property
    def type(self) -> str:
        return root_name(self.xml)

    @property
    def name(self) -> str:
        return field(self.xml, "EntityName") or ""

    def get(self, name: str):
        return field(self.xml, name)


class Gpa:
    """Connection to one open project."""

    def __init__(self, port: int | None = None, user: str | None = None):
        # The service accepts any user name with an empty password; the name ends up as "Author".
        self.user = user or os.environ.get("GPA_USER") or os.environ.get("USERNAME") or "mcp"
        self._port = port or (int(os.environ["GPA_PORT"]) if os.environ.get("GPA_PORT") else None)
        self._project = None
        self._cache: dict[str, str] = {}
        self._resolved = None           # looked up once per connection (netsh is slow)

    # ---- transport
    @property
    def port(self) -> int:
        if self._resolved is None:
            self._resolved = self._resolve_port()
        return self._resolved

    def _resolve_port(self) -> int:
        ports = discover_ports()
        if not self._port and _chosen and _chosen["port"] not in ports:
            raise GpaError("the project opened with project_open is no longer served; call project_open again")   # never fall back to another one
        if not ports:
            raise GpaError("No project is open. Open one with project_open (see project_list) or in the Project Assistant. "
                           "If that fails, check that the Windows service GPAService is running.")
        if self._port:
            if self._port not in ports:
                raise GpaError(f"port {self._port} is not a project port; open projects are on {ports}")
            return self._port
        if _chosen:
            return _chosen["port"]
        if len(ports) > 1:
            raise GpaError(f"several projects are open (ports {ports}); choose one with project_open, or set GPA_PORT")
        return ports[0]

    def _url(self, path: str) -> str:
        base = f"http://127.0.0.1:{self.port}{BASE_PATH}"
        if path.startswith("http"):
            if not path.startswith(base):
                raise GpaError(f"refusing to contact {path!r}: outside the project service")
            return path
        if ".." in path or "\\" in path:
            raise GpaError(f"bad path {path!r}")
        return base + path.lstrip("/")

    def request(self, method: str, path: str, body: str | None = None, ctype: str | None = None):
        if method != "GET":
            self._cache.clear()
        r = urllib.request.Request(self._url(path), method=method,
                                   data=body.encode("utf-8") if body is not None else None)
        r.add_header("Authorization", "Basic " + base64.b64encode((self.user + ":").encode()).decode())
        if body is not None:
            r.add_header("Content-Type", ctype or "application/xml")
        try:
            with urllib.request.urlopen(r, timeout=90) as f:
                return f.status, f.headers, f.read().decode("utf-8-sig", "replace")
        except urllib.error.HTTPError as e:
            return e.code, e.headers, e.read().decode("utf-8", "replace")
        except urllib.error.URLError as e:
            raise GpaError(f"the project service did not answer: {e.reason}") from e

    def get(self, path: str) -> str:
        """GET with a cache that lives as long as this object (one tool call) and is dropped on any write."""
        key = self.short(path)
        if key not in self._cache:
            st, _, text = self.request("GET", path)
            if st != 200:
                raise GpaError(f"GET {key}: HTTP {st} {_plain(text)}")
            self._cache[key] = text
        return self._cache[key]

    def short(self, path: str) -> str:
        return path.split(BASE_PATH)[-1]

    # ---- reading
    def records(self, path: str) -> list[Record]:
        return [Record(e) for e in re.findall(r"<entry>.*?</entry>", self.get(path), re.S)]

    def record(self, collection: str, rec_id: str) -> Record:
        for r in self.records(collection):
            if r.id == rec_id:
                return r
        raise GpaError(f"no record {rec_id} in {self.short(collection)}")

    def associations(self, path: str) -> list[dict]:
        """Association list -> [{uid, selfurl, ends:[{cat, uid, href}]}]."""
        out = []
        for attrs, body in re.findall(r"<Association\b([^>]*)>(.*?)</Association>", self.get(path), re.S):
            a = dict(re.findall(r'(\w+)="([^"]*)"', attrs))
            ends = [dict(re.findall(r'(\w+)="([^"]*)"', e)) for e in re.findall(r"<End\b([^>]*)/>", body)]
            out.append(dict(uid=a.get("uid"), uaid=a.get("uaid"), selfurl=a.get("selfurl"), ends=ends))
        return out

    def project(self) -> Record:
        if self._project is None:
            recs = self.records("projects")
            if not recs:
                raise GpaError("the service lists no project")
            self._project = recs[0]
        return self._project

    @property
    def root(self) -> str:
        return f"projects/${self.project().id}"

    # ---- writing
    @staticmethod
    def _entry(rec_id: str, xml: str, etag: str | None = None) -> str:
        tag = f'<etag xmlns="{NS}">{etag}</etag>' if etag else ""
        return ('<?xml version="1.0" encoding="utf-8"?><entry xmlns="http://www.w3.org/2005/Atom">'
                f'<id>{rec_id}</id><title type="text"></title><content type="application/xml">{xml}</content>{tag}</entry>')

    def create(self, collection: str, xml: str) -> str:
        """POST a new record and return the id the service assigned.

        The service ignores any id in the request (also inside EntityId), so the id in `xml` is
        only a placeholder. Never refer to a new record by anything but the returned id."""
        placeholder = str(uuid.uuid4())
        if field(xml, "EntityId") is not None:
            xml = set_field(xml, "EntityId", placeholder)
        st, headers, text = self.request("POST", collection, self._entry(placeholder, xml), ATOM_ENTRY)
        if st != 201 or not headers.get("Location"):
            raise GpaError(f"create in {self.short(collection)} refused: HTTP {st} {_plain(text)}")
        return headers["Location"].rsplit("$", 1)[1]

    def upload(self, collection: str, data: bytes) -> str:
        """Store a file in a binary collection, read it back, and return the id the service assigned."""
        auth = {"Authorization": "Basic " + base64.b64encode((self.user + ":").encode()).decode()}
        url = self._url(collection)
        self._cache.clear()
        try:
            with urllib.request.urlopen(urllib.request.Request(url, data=data, method="POST", headers={
                    **auth, "Content-Type": "application/octet-stream"}), timeout=90) as f:
                new_id = (f.headers.get("Location") or "").rsplit("$", 1)[-1].split(".")[0]
            with urllib.request.urlopen(urllib.request.Request(f"{url}/${new_id}.bin", headers=auth), timeout=90) as f:
                same = f.read() == data
        except OSError as e:
            raise GpaError(f"storing a file in {self.short(collection)} failed: {e}") from e
        if not same:
            raise GpaError(f"the service returned a different file than was stored in {self.short(collection)}")
        return new_id

    def update(self, rec: Record, xml: str) -> None:
        """PUT a changed record. `rec` must be freshly read: its etag guards against lost updates."""
        if not rec.edit or not rec.etag:
            raise GpaError("record cannot be edited (no edit link or etag)")
        st, _, text = self.request("PUT", rec.edit, self._entry(rec.id, xml, rec.etag), ATOM_ENTRY)
        if st != 200:
            raise GpaError(f"update of {rec.type} {rec.id} refused: HTTP {st} {_plain(text)}")

    def delete(self, path: str) -> None:
        st, _, text = self.request("DELETE", path)
        if st not in (200, 202, 204):
            raise GpaError(f"delete of {self.short(path)} refused: HTTP {st} {_plain(text)}")

    def associate(self, rec: Record, link: str, target_href: str, category: str, target_id: str) -> None:
        """Link `rec` to another record through one of its association links.

        The body names ONLY the other record: the owner follows from the URL. With both ends in the
        body the service also answers 201 but stores a link from the record to itself, so the
        result is always read back."""
        path = rec.links[link]
        body = (f'<?xml version="1.0" encoding="utf-8"?><Associations xmlns="{NS}"><Association uaid="{rec.link_uaids[link]}">'
                f'<End href="{html.escape(self.short(target_href))}" cat="{category}" uid="{target_id}" sortindex="" />'
                '</Association></Associations>')
        before = {a["uid"] for a in self.associations(path)}
        st, _, text = self.request("POST", path, body, ASSOCIATIONS)
        if st not in (200, 201, 204):
            raise GpaError(f"link in {self.short(path)} refused: HTTP {st} {_plain(text)}")
        new = [a for a in self.associations(path) if a["uid"] not in before]
        if not any(e.get("uid") == target_id for a in new for e in a["ends"]):
            for a in new:
                self.request("DELETE", a["selfurl"])
            raise GpaError(f"the service stored a wrong link in {self.short(path)}; it was removed again")

    def unlink(self, path: str) -> int:
        """Remove all associations in a link list; returns how many."""
        assocs = self.associations(path)
        for a in assocs:
            self.delete(a["selfurl"])
        return len(assocs)

    # ---- backup of the working copy
    def working_copy(self) -> str | None:
        """Path of the SQLite working copy of the open project, if it is in the usual place."""
        name = f"{self.project().id}.db"
        if os.path.isfile(os.path.join(database_dir(), name)):
            return os.path.join(database_dir(), name)
        base = os.path.join(os.environ.get("ProgramData", r"C:\ProgramData"), "Gira")
        for dirpath, _dirs, files in os.walk(base):
            if name in files:
                return os.path.join(dirpath, name)
        return None

    def backup(self, target_dir: str) -> str:
        src = self.working_copy()
        if not src:
            raise GpaError("working copy of the open project not found under %ProgramData%\\Gira")
        os.makedirs(target_dir, exist_ok=True)
        dst = os.path.join(target_dir, f"gpa-{self.project().id[:8]}-{datetime.datetime.now():%Y%m%d-%H%M%S}.db")
        con = sqlite3.connect(f"file:{src}?mode=ro", uri=True)
        try:
            out = sqlite3.connect(dst)
            with out:
                con.backup(out)
            ok = out.execute("pragma integrity_check").fetchone()[0]
            out.close()
        finally:
            con.close()
        if ok != "ok":
            raise GpaError(f"backup written to {dst} but its integrity check says: {ok}")
        return dst


def _plain(text: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", text or "")).strip()[-300:]
