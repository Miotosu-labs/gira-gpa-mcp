# gira-gpa-mcp

An **unofficial** MCP server for the Gira Project Assistant (GPA). It lets an AI assistant read and
edit the project you have open in GPA: tiles, KNX data points, rooms and logic pages for the
Gira X1, G1 and related devices.

Building a Gira visualisation by hand means a lot of clicking. With this server you can ask for
things like "add a CO2 alert for every room", "show me every tile that uses 1/4/30" or "rename
these twenty data points", and review the result in the GPA window.

> **Not affiliated with Gira.** "Gira" is a trademark of Gira Giersiepen GmbH & Co. KG. This project
> uses an interface that Gira does not document or support. It can break with any GPA update, and
> a wrong write can crash the GPA window. Read [Safety](#safety) before you let it write.

## Status

Early. Developed against **GPA 6.1.2** with a Gira X1, four G1 and an S1.

| Area | State |
|---|---|
| Reading (project, devices, rooms, tiles, data points, logic, change log) | Tested |
| KNX data points: rename, change group addresses | Tested |
| KNX data points: create | Tested as a preview; the same request built 10 data points in an earlier script |
| Logic pages: add blocks, set values, draw connections | Tested as a preview; the same requests built 44 blocks and 33 connections in an earlier script. Needs the Logic Editor closed |
| Tiles: create, place in a room, link data points, change parameters, delete | Tested with one tile type (`NumericFloatStatus`, one slot) |
| Tiles: order within a room | Not set; new tiles have no sort position |
| Deleting other records (`record_delete`) | **Experimental**, untested, off by default |
| Commissioning (download to the device) | Not possible; do it in the GPA window |

"Preview" means run with `dry_run`, which does everything except send the write.

If you try it on another GPA version or device, please open an issue and say what worked.

## Requirements

- Windows with the Gira Project Assistant installed, and **your project open in it**.
- Python 3.10 or newer. No other packages are needed.

## Install

```
git clone https://github.com/Miotosu-labs/gira-gpa-mcp.git
cd gira-gpa-mcp
python -m unittest discover tests
```

Add it to your MCP client. For Claude Desktop or Claude Code (`mcpServers` in the config):

```json
{
  "mcpServers": {
    "gira-gpa": {
      "command": "python",
      "args": ["-m", "gira_gpa_mcp"],
      "cwd": "C:\\path\\to\\gira-gpa-mcp",
      "env": { "GPA_MCP_READONLY": "1" }
    }
  }
}
```

Start read-only, as shown. Remove `GPA_MCP_READONLY` once you have seen it read your project
correctly and you have a saved copy of the project.

## Settings (environment variables)

| Variable | Effect |
|---|---|
| `GPA_MCP_READONLY=1` | All writing tools refuse. |
| `GPA_MCP_EXPERIMENTAL=1` | Allows the experimental tool `record_delete` (which also needs `GPA_MCP_RAW_WRITE`). |
| `GPA_MCP_RAW_WRITE=1` | Allows the low-level `record_create` / `record_update` / `record_delete`. |
| `GPA_MCP_BACKUP_DIR` | Where backups go. Default: `Documents\gpa-mcp-backups`. |
| `GPA_MCP_NO_AUTO_BACKUP=1` | Skip the automatic backup before the first write of a session. |
| `GPA_USER` | Name recorded as "Author" on changed records. Default: your Windows user name. |
| `GPA_PORT` | Which project to use when several are open. |

## Tools

**Read**

| Tool | What it does |
|---|---|
| `gpa_status` | Is the service reachable, which project is open, which write modes are on |
| `project_get_info` | Devices, counts, logic pages, users |
| `device_list` | Devices and their channel types |
| `location_list` | Building structure and trades |
| `function_list` / `function_get` | Tiles; one tile with parameters, data points, room, users |
| `datapoint_list` | KNX data points by name or group address |
| `logic_page_list` / `logic_page_get` | Logic pages; blocks, ports, connections, dangling connections |
| `change_log_get` | The project's own change log |
| `record_list` / `record_get` | Any collection of the service, as raw records |

**Write**

| Tool | What it does |
|---|---|
| `backup_create` | Checked copy of the open project's working database |
| `datapoint_create` / `datapoint_update` | KNX data points |
| `function_update` | Rename a tile, change icon or parameters |
| `logic_node_add` / `logic_node_update` / `logic_connect` | Logic blocks and connections |
| `function_create` / `function_assign_datapoint` / `function_delete` | Create a tile as a copy of one of the same type, link its slots, delete it |
| `record_create` / `record_update` / `record_delete` | Low level, off by default |

Every writing tool takes `dry_run: true` to show what it would do.

## Safety

Each rule here comes from something that went wrong during development.

1. **Save a copy of your project first** (GPA: export the project). The server also copies the
   working database before the first write of every session, but a GPA export is the backup you
   know how to restore.
2. **Changes are live.** Every write appears in the open GPA window at once and becomes part of
   the project when GPA saves. There is no undo through this server.
3. **Leave the Logic Editor before logic writes.** Writing blocks and connections to a page that
   the editor is showing made the window throw "The source logic node of the connection could
   not be found" and close. The data was fine after restarting GPA, but you lose your place. The
   logic tools therefore demand `logic_editor_closed: true`.
4. **Never refer to something that does not exist.** A connection to a missing block, or a block
   pointing at a missing data point, throws an unhandled exception in the window. The tools check
   this; the raw tools cannot.
5. **The service picks the ids.** It ignores the id you send for a new record. Always use the id a
   tool returns.
6. **Only the project's HTTP port is used.** The service also listens on raw socket ports
   (notifications, client intercom). Sending HTTP to those crashed the Windows service, and
   restarting it needs administrator rights. The server only contacts ports that Windows lists for
   `http.sys` on 127.0.0.1 and only under `/service/configuration/`.
7. **Secrets are masked.** Passwords, PINs, keys and e-mail addresses in records are replaced by
   `***` before a tool returns them.
8. **Check before you commission.** Run the project check in GPA and look at what changed before
   downloading to a device.

Also read the licence terms of the Gira Project Assistant yourself and decide whether this kind of
use is acceptable for you. Use at your own risk.

## How it works

The GPA window is a front end for a Windows service (`GPAService`). For each open project the
service serves the project as Atom/XML over HTTP on a local port. This server finds that port,
reads the feeds and writes records back the way the window does. Details:
[docs/service-api.md](docs/service-api.md).

## Related project

[fuetti/gira-gpa-mcp](https://github.com/fuetti/gira-gpa-mcp) has the same name but is a separate,
independent project. According to its README it analyses, validates and edits logic pages from a
project file or from the project running on an X1, saves edits to a new file, and has an
experimental upload to the X1. This project instead works on the project that is open in the
Project Assistant, including tiles and data points, and never contacts the X1 itself.

## Contributing

Reports from other GPA versions and devices (HomeServer, X1 only, L1) are the most useful thing
right now. Please never post a real project file, passwords or remote access ids in an issue.

## Licence

MIT. See [LICENSE](LICENSE).
