# gira-gpa-mcp

An **unofficial** MCP server for the Gira Project Assistant (GPA). It lets an AI assistant read, check and
edit your GPA projects: tiles, KNX data points, rooms and logic pages for the Gira X1, G1 and related devices.
The GPA window does not have to be open; the Windows service that GPA installs is enough.

Building a Gira visualisation by hand means a lot of clicking. With this server you can ask for things like
"add a CO2 alert for every room", "what happens when 1/4/30 sends?" or "which data points are left over?",
and look at the result in GPA.

> **Not affiliated with Gira.** "Gira" is a trademark of Gira Giersiepen GmbH & Co. KG. This project uses an
> interface that Gira does not document or support. It can break with any GPA update, and a wrong write can
> crash the GPA window. Read [Safety](#safety) before you let it write.

**Contents:** [How it works](#how-it-works) · [Requirements](#requirements) · [Install](#install) ·
[First steps](#first-steps) · [Examples](#examples) · [Tools](#tools) · [Check codes](#check-codes) ·
[Settings](#settings) · [Safety](#safety) · [What has been tested](#what-has-been-tested) ·
[Troubleshooting](#troubleshooting) · [Development](#development) · [Thanks](#thanks) · [Licence](#licence)

## How it works

```mermaid
flowchart LR
  A["AI assistant"] <-->|MCP over stdio| B["gira-gpa-mcp"]
  B <-->|"HTTP on 127.0.0.1"| C["GPA Windows service"]
  D["GPA window"] <--> C
  D -->|"commissioning, by you"| E["Gira X1 / G1"]
```

The GPA window is a front end for a Windows service. The service offers each open project on a local port.
This server uses a project that is already open, or asks the service to open one, just as the window does.
It writes changes back the way the window does, so a window that has the project open shows them at once.

It never contacts your X1, G1 or KNX bus. Downloading the project to a device stays your own step in GPA.
The interface is described in [docs/service-api.md](docs/service-api.md).

## Requirements

- Windows with the Gira Project Assistant installed and its Windows service `GPAService` running. The project
  must be on this PC. The window may stay closed.
- Python 3.10 or newer. No other packages are needed.
- An MCP client, such as Claude Code or Claude Desktop, on the same PC.

## Install

```
git clone https://github.com/Miotosu-labs/gira-gpa-mcp.git
cd gira-gpa-mcp
python -m unittest discover tests
```

**Claude Code**

```
claude mcp add gira-gpa --env GPA_MCP_READONLY=1 --env PYTHONPATH=C:\path\to\gira-gpa-mcp -- python -m gira_gpa_mcp
```

**Claude Desktop** and other clients that use an `mcpServers` block:

```json
{
  "mcpServers": {
    "gira-gpa": {
      "command": "python",
      "args": ["-m", "gira_gpa_mcp"],
      "env": {
        "PYTHONPATH": "C:\\path\\to\\gira-gpa-mcp",
        "GPA_MCP_READONLY": "1"
      }
    }
  }
}
```

Both examples start read-only. Remove `GPA_MCP_READONLY` once you have seen it read your project correctly
and you have an exported copy of the project.

## First steps

1. Ask your assistant which projects there are (`project_list`) and to open one (`project_open`). Or open the
   project in GPA yourself.
2. Ask it to call `gpa_status`. It should name your project.
3. Ask for `project_check` to see leftovers and mistakes.
4. Before the first change, export your project in GPA.
5. Ask for a change with a preview first (`dry_run`), look at it, then let it write.
6. Look at the result in GPA, run GPA's own project check, and commission.

## Examples

| You ask | Tools the assistant would use |
|---|---|
| "Which tiles are in the kitchen, and what do they use?" | `location_list`, `function_list`, `function_get` |
| "What can happen when 1/4/30 sends a telegram?" | `logic_trace` (`from`) |
| "Why did the fan switch on? It listens to 0/2/50." | `logic_trace` (`to`) |
| "Draw the logic page 'Alerts'." | `logic_page_graph` |
| "What does the Hysteresis block do?" | `logic_block_help` |
| "Can I delete this data point?" | `datapoint_usage` |
| "Add a switch-off delay of 5 minutes to that page." | `logic_block_types`, `logic_block_create`, `logic_connect` |
| "Add a kWh tile for the washing machine." | `datapoint_create` (`dpt` 13.013), `function_create` |
| "Build a CO2 alert like the one in the office for the bedroom." | `datapoint_create`, `logic_node_add`, `logic_connect`, `logic_validate` |

A preview of a new data point:

```
datapoint_create {"name": "Washing machine energy", "dpt": "13.013", "read_ga": "0/7/4", "dry_run": true}

{"dry_run": true,
 "would_create": {"name": "Washing machine energy", "write_ga": null, "read_ga": "0/7/4",
                  "dpt": "13.013 DPT_ActiveEnergy_kWh", "device": "Gira X1"}}
```

If other data points already use that address, the preview names them.

## Tools

Things can be named by id or by name; data points also by group address. If a name fits more than one, the
tool lists the candidates instead of guessing.

### Look around

| Tool | What it does |
|---|---|
| `gpa_status` | Is the service reachable, which project is open, which write modes are on |
| `project_list` | Projects on this PC, and which are open |
| `project_open` | Open a project through the service, without the window. Later calls use that project |
| `project_get_info` | Devices, counts, logic pages, users |
| `device_list` | Devices and their channel types |
| `location_list` | Building structure and trades |
| `function_list` | Tiles, filtered by name, type or room |
| `function_get` | One tile: parameters, data points, room, trade, users |
| `datapoint_list` | KNX data points by name or group address |
| `datapoint_type_list` | KNX data point types your GPA knows, with unit and range |
| `logic_page_list` | Logic pages with their state and size |
| `logic_page_get` | Blocks, ports and connections of one page |
| `change_log_get` | The project's own change log |
| `record_list`, `record_get` | Low level: any collection of the service as raw records |

### Check and understand

| Tool | What it does |
|---|---|
| `project_check` | Leftovers and contradictions in the whole project, plus the logic findings |
| `logic_validate` | Mistakes on logic pages, each with a [code](#check-codes) |
| `logic_trace` | What a group address can cause, or what can make the logic send on it |
| `logic_address_list` | Every group address the running logic uses |
| `logic_page_graph` | A logic page as a Mermaid flowchart |
| `logic_block_types` | All installed block types with inputs, defaults, allowed values and outputs |
| `logic_block_help` | Gira's help text for a logic block, from your own GPA installation |
| `datapoint_usage` | Which tiles and logic blocks use a data point |

Traces are structural. They show what *can* happen; thresholds, delays and conditions are not evaluated.
"Unused" means not used by a tile or a logic page. Timers, scenes and other channels are not searched.

### Change

Every tool here except `backup_create` takes `dry_run: true` to show what it would do.

| Tool | What it does |
|---|---|
| `backup_create` | Checked copy of the open project's working database, in the folder of `GPA_MCP_BACKUP_DIR` |
| `datapoint_create` | New KNX data point, by type (`dpt`) or as a copy of an existing one (`like`) |
| `datapoint_update` | Rename, or change group addresses |
| `function_create` | New tile as a copy of one of the same type, with its slots and links |
| `function_update` | Rename a tile, change icon or parameters |
| `function_assign_datapoint` | Link a data point to a slot of a tile, or replace it |
| `function_delete` | Delete a tile; its data points stay |
| `logic_page_create` | New empty page as a draft that does not run |
| `logic_block_create` | New block of an installed type; adds its library to the project if needed |
| `logic_node_add`, `logic_node_update`, `logic_node_delete` | Copy, change or delete a block |
| `logic_connect`, `logic_disconnect` | Draw or remove a connection |
| `record_create`, `record_update`, `record_delete` | Low level, off by default |

Known limits:

- New tiles are copies, so the project must already contain one of that kind. They get no position within their
  room.
- Data point blocks and the comparator (`NumericCompare`) can only be copied with `logic_node_add`.
- Converters attached directly to an output can only be added or changed in GPA. As blocks of their own they work.
- Gira's English names of the multiplexer and demultiplexer are swapped. A type name goes before a name.
- Assigning a logic page to a device, and commissioning, still need the GPA window.

## Check codes

`logic_validate` reports errors (E), warnings (W) and, with `include_info`, notes (I). The rules come from
[fuetti's project](#thanks), where they were tuned on real projects.

| Code | Meaning |
|---|---|
| E001, E002 | Connection to a missing block or port |
| E003, E007 | Data point missing, or block without a data point |
| E004 | Block library missing from the project |
| E005 | Duplicate connection id |
| E006 | Feedback loop within a page |
| E008 | Converter attached to nothing |
| E009, E010 | Input not connected, or parameter not set |
| E011, E012 | Connection on a hidden port, or between types that do not fit |
| W001, W002 | A port's "connected" mark does not match the connections |
| W003, W015, W016 | Data point not writable or readable, disabled, or without a group address |
| W005, W013, W014 | Block connected to nothing, dead branch, or never triggered |
| W008 | Loop across data points and pages |
| W010, W012 | Connected input hidden by the input count, or port type differs from the data point |
| W017 | Switch that can only ever be set to on |
| I001 to I009 | Worth knowing, often intentional |

This does not replace GPA's own project check, which also knows device limits and rules inside the blocks.

## Settings

Environment variables:

| Variable | Effect |
|---|---|
| `GPA_MCP_READONLY=1` | All tools that change the project refuse. |
| `GPA_MCP_RAW_WRITE=1` | Allows `record_create` and `record_update`. |
| `GPA_MCP_EXPERIMENTAL=1` | Together with `GPA_MCP_RAW_WRITE`: allows `record_delete`. |
| `GPA_MCP_BACKUP_DIR` | Where backups go. Default: `Documents\gpa-mcp-backups`. |
| `GPA_MCP_NO_AUTO_BACKUP=1` | Skips the automatic backup before the first write of a session. |
| `GPA_USER` | Name recorded as "Author" on changed records. Default: your Windows user name. |
| `GPA_PORT` | Fixes which open project is used. `gpa_status` lists the ports. Switches `project_open` off. |
| `GPA_DB_DIR`, `GPA_LOGIC_NODES_DIR` | GPA's project folder and logic block folder, if they are not in the usual place under `%ProgramData%`. |
| `GPA_MANAGER_PORT` | The service's own port, if it is not 49149. Meant for testing. |
| `GPA_HELP_DIR` | GPA's `Help` folder, if it is not found by itself. |
| `GIRA_GPA_DIR`, `GIRA_META_PACKAGE` | GPA's program folder and a device package, if the data point types are not found. |

## Safety

Most of these rules come from something that went wrong during development.

1. **Export your project first.** The server also copies the working database before the first write of every
   session, but a GPA export is the backup you know how to restore. Both contain your whole project,
   including any passwords stored in it, so keep them private.
2. **Changes are stored at once.** There is no save step, and this server has no undo. A GPA window that has the
   project open shows them immediately.
3. **Leave the Logic Editor before logic writes.** Writing to a page that the editor is showing made the
   window close with an error. The logic tools therefore ask for `logic_editor_closed: true`.
4. **Nothing may refer to something that does not exist.** Such a record crashes the window. The normal tools
   check this; the raw tools cannot.
5. **Only the project's own port is used**, plus one fixed request to the service to open a project. Sending other HTTP to the service's other ports crashed it, and
   restarting it needs administrator rights.
6. **Secrets are masked.** Known password, PIN, key and e-mail fields are replaced by `***`. Names, rooms and
   group addresses are not, so your assistant's provider will see those.
7. **The project password is not checked by the service.** GPA's window asks for it, but in our test the service
   opened a protected project without it. `project_open` therefore stops at a protected project until you confirm
   that you know the password. That is a reminder, not protection: other programs on the PC can do the same, so
   keep the PC itself secure.
8. **Check before you commission.** Alarms, heating and access may depend on this project. Run GPA's project
   check and test what you changed.

Also read the licence terms of the Gira Project Assistant and decide whether this kind of use is acceptable
for you. Use at your own risk.

## What has been tested

Developed against **GPA 6.1.2** and one real project with a Gira X1, G1 panels and an S1. "Live" means on that
project, "simulated" means against a stand-in for the service in the test suite.

| Area | State |
|---|---|
| Reading, `project_check`, `logic_validate`, `logic_trace` and the other analysis tools | Live |
| Data point types | Derived fields match GPA's own for all 338 data points compared. Types 2.x and dates cannot be derived and are refused |
| `datapoint_update`: rename | Live |
| Tiles: create, link, change, delete | Live, with one tile type (`NumericFloatStatus`, one slot) |
| Logic: `logic_page_create`, `logic_node_add`, `logic_node_update`, `logic_connect`, `logic_disconnect`, `logic_node_delete` | Live, on a draft page with the four block types of a threshold alert. That page was not commissioned |
| `project_list`, `project_open` | With a second copy of the service and a copy of the project: open, change, stop the service, reopen, changes still there. Opening was also requested from the real service, for a project that was already open there |
| `logic_block_types` | All 47 types of this installation are read |
| `logic_block_create` | On that copy: 44 of the 47 types created and read back, including ones whose library was missing. The layout matches blocks stored by GPA for the three types we could compare. Not yet opened in the Logic Editor or commissioned |
| `datapoint_create` with `dpt` | Live, with type 1.001 |
| `datapoint_create` with `like` | Live preview; the same request created data points in an earlier script |
| `datapoint_update`: change group addresses | Not tested as a write |
| `record_create`, `record_update`, `record_delete` | Not tested |

If you try it with another GPA version or device, please open an issue and say what worked.

## Troubleshooting

| Problem | What to do |
|---|---|
| "No project is open" | Use `project_open`, or open the project in GPA. If that fails, check that the Windows service `GPAService` is running. |
| "Several projects are open" | Choose one with `project_open`, or set `GPA_PORT`. |
| "No longer served" | The service closed the project or was restarted. Call `project_open` again. |
| "The automatic backup failed" | Nothing was changed. Check that the backup folder exists and is writable. |
| "Several data points match" | Use the full name or the id from the message. |
| The GPA window closed with an error | Start GPA and open the project again. Look at the result before writing more. |
| The client cannot start the server | Check that `PYTHONPATH` points to the folder you cloned and that `python --version` works. |

## Development

```
python -m unittest discover tests
```

The tests do not need GPA and use made-up data only.

| File | Content |
|---|---|
| `gira_gpa_mcp/blocks.py` | Creating blocks from the installed libraries. Runs a built-in PowerShell script that loads Gira's own DLLs |
| `gira_gpa_mcp/client.py` | Opening a project, finding the port, reading and writing records, backup |
| `gira_gpa_mcp/tools.py` | Reading and changing |
| `gira_gpa_mcp/logic.py`, `analysis.py` | Live logic model, checks, traces, help |
| `gira_gpa_mcp/server.py` | MCP over stdio |
| `gira_gpa_mcp/third_party/fuetti/` | Code from fuetti's project, with its licence |

Reports from other GPA versions and devices are the most useful contribution right now. Please never post a
real project file, passwords or remote access ids in an issue.

## Thanks

Many thanks to **[fuetti](https://github.com/fuetti)** for
[fuetti/gira-gpa-mcp](https://github.com/fuetti/gira-gpa-mcp), a separate project that happens to have the same
name. This project builds on its work and includes parts of it under the MIT licence:

- the logic checks and their codes
- tracing group addresses through the logic
- deriving data point types from the GPA installation
- turning GPA's help pages into text

The ideas for the page graph and for draft pages also come from there. What was changed is noted at the top of
each file in [`third_party/fuetti`](gira_gpa_mcp/third_party/fuetti). Any mistakes in how it is used here are ours.

Which one should you use?

| | fuetti/gira-gpa-mcp | This project |
|---|---|---|
| Works on | A project file, or the project on an X1 | Projects in GPA on this PC |
| Covers | Logic pages and the data points they use | Tiles, rooms, data points and logic pages |
| Edits go to | A new file; experimental upload to the X1 | The project itself |
| Live values from the X1 | Yes | No |
| Needs GPA | No | Its Windows service; the window may be closed |

## Licence

MIT, see [LICENSE](LICENSE). The files in `gira_gpa_mcp/third_party/fuetti` are copyright (c) 2026 fuetti, also
MIT, see [their licence](gira_gpa_mcp/third_party/fuetti/LICENSE).
