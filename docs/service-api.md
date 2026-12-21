# The Gira Project Assistant local service

Notes on the interface this server uses. Observed on GPA 6.1.2; nothing here is documented by Gira.
Marked **verified** where it was exercised, **observed** where it was only seen in responses.

## Transport

- Windows service `GPAService`. HTTP through `http.sys`, bound to 127.0.0.1 only. *(verified)*
- Fixed ports: `49149` (manager) and `49150` (default instance, its `projects` feed is empty).
  Each open project gets its own port. Find it with `netsh http show servicestate view=requestq`.
- Base path `/service/configuration/`.
- HTTP Basic authentication is required, but any user name with an empty password is accepted.
  The user name is stored as `Author` on records you change. *(verified)*
- **Do not send HTTP to the service's other ports** (notifications on 49148, and a dynamic
  "client intercom" websocket port). Doing so crashed the service. *(verified, the hard way)*

## Reading

- `GET projects` returns an Atom feed with one entry: the open project. Its id is a session id
  and differs from the id of the saved project file.
- Every entry carries `<link qname="..." href="...">` elements to its child collections. Follow
  them; do not build paths by hand.
- A link is one of two kinds:
  - `type="application/atom+xml;type=feed"`: a collection of records. Each `<entry>` has `<id>`,
    `<content type="application/xml">` with the record, an `<etag>` and a `rel="edit"` link.
  - `type="application/xml;type=associations"`: a list of
    `<Association uid selfurl><End href cat uid sortindex/><End .../></Association>` linking two
    records (tile ↔ room, tile slot ↔ data point, ...).

## Structure

```
projects/$P
  projectparts/$PART/devices/$DEV/subdevices/$SUB/channels/$CH/knxdatapoints   KnxDataPoint
  typedelements/...                    TypedElement  (Type = Location | Trade | ..., nested)
  channelviews/$CV                     ChannelView   (a function / tile)
    datapointviews/$DPV                DataPointView (one slot of the tile)
      knxdatapoints                    association -> KnxDataPoint
    locations, trades, devices, users  associations
  applications/$APP/logic/$L/logicpages/$PAGE
    logicnodes                         LogicNode
    logicconnections                   LogicConnection
  users, usergroups, rights, changes, projectsettings, ...
```

- Every channel offers a `knxdatapoints` link, but only the channel of type `KnxGaChannel` holds
  KNX data points. An X1 has more than 1,500 other channels (timers, scenes, ...).
- Group addresses are integers: `main*2048 + middle*256 + sub`. `0` means none.
- A logic page's `DeviceId` is all zeros while it is a draft.

## Writing

- **Create:** `POST <collection>` with `Content-Type: application/atom+xml;type=entry` and an Atom
  entry whose `<content type="application/xml">` holds the record. Answer `201` with `Location`.
  The service **ignores the id you send**, also inside `EntityId`, and assigns its own. Take the id
  from `Location`. *(verified)*
- **Update:** `PUT <edit link>` with the same entry plus the record's current
  `<etag xmlns="http://service.schema.gira.de/configuration">`. Answer `200`. *(verified)*
- **Associations (links):** `POST <link href>` with `Content-Type: application/xml;type=associations`
  and `<Associations><Association uaid="..."><End href cat uid sortindex=""/></Association></Associations>`.
  `uaid` is the association type from the link element (`l2cv`, `tr2cv`, `cv2kd`, ...). Name **only the
  other record**. With both ends in the body the service also answers `201`, but stores a link from
  the record to itself. Always read the list back. *(verified)*
- **Delete:** `DELETE` on a record's edit link, or on an association's `selfurl`. Answer `200`. Deleting
  a tile also removes its slots and links; the rows stay in the database marked with an undo id.
  *(verified for tiles and links)*
- **New tiles:** creating a `ChannelView` does not create its `DataPointView` slots or any links.
  Create the slots, link them, then link location, trade, device and users. *(verified)*
- **Slot reference:** a linked slot also carries `DataPointUrn`, `<device prefix>:<LogicalName of the
  data point>`. In a real project all 271 linked slots matched, so keep it in step when linking, and
  do not change the `LogicalName` of a data point that is in use. *(observed)*
- The open GPA window receives every change and redraws.
- A record that refers to a missing record makes the window throw an unhandled exception.
  Create in dependency order: data point, then logic blocks, then connections.
- Drawing a connection in the editor creates the `LogicConnection` **and** sets
  `IsConnected="True"` on both ports in the two `LogicNode` records. Do both. `LineType` is
  `ElbowArrow`; `Segments` may be empty and the editor routes the line itself.
- Writing blocks and connections to a page that the Logic Editor is showing can crash the window
  even with correct ids and order.

## Logic details

- Block libraries are listed under `applications/$APP/filecontainers`; a block names its library in
  `FileContainerId`. *(observed)*
- A page runs only if `IsActive` is true and `DeviceId` is a real device. *(from fuetti/gira-gpa-mcp)*
- Several connections into one input are allowed; any source triggers it. *(from fuetti/gira-gpa-mcp)*
- Converter blocks (inverter, send-by-change, type converter) can hang on an output without a connection
  record, linked by `ParentNode`, `PreviousNode` and `NextNode`. *(from fuetti/gira-gpa-mcp)*
- The type fields of a KNX data point follow from `Knx2GdsTypeMapping.xml` and `knx_master.xml` in GPA's program
  folder and `definitions.xml` in a device package. *(method from fuetti/gira-gpa-mcp; verified here on 6.1.2)*

## Storage

- The open project lives in a SQLite working copy named after the session id, under
  `%ProgramData%\Gira\Gira Project Assistant\Service\Configuration\Db\`. It survives a crash of
  the window and is used again when the project is reopened.
- With a window, the saved project database (named after the project id) is only updated when GPA
  saves or closes the project. Without one, see below.

## Opening a project without the window

`POST http://127.0.0.1:49149/service/configuration/operations/GetPortForProject?baseurl=projects/$<project id>`
with `Content-Type: application/xml` and the body

```xml
<conf:Project xmlns:conf="http://service.schema.gira.de/configuration"><conf:EntityId>PROJECT_ID</conf:EntityId></conf:Project>
```

answers with `<Port>n</Port>`; the project is served there from then on. This is the only request that belongs on the
manager port. Project ids are the names of the `.db` files in the folder above; the `.mgpa` file next to each
holds the project's name and whether it has a password. The service does not ask for that password.

Without a window there is no save step: writes go to the `.db` file at once and survive a restart of the service.

For testing, a second service can run on a copy without administrator rights: `Service.WindowsService.exe
--DatabaseRootPath=... --MetadataRootPath=... --StartStandardService=False --ManagerPort=... --NotificationPort=...`.

## Logic block libraries

- Installed under `%ProgramData%\Gira\Gira Project Assistant\LogicNodes\<package>\<version>`. `Manifest.json`
  lists the block types; the DLL describes their inputs and outputs.
- A project holds its own copy of each library it uses: a `FileContainer` in the application's `filecontainers`
  (`FileName` = package, `FlashSize` = block DLL plus its `DependentFiles` in KB) with one binary child in
  `logicnodecollection`, the zipped package folder. Create the container, POST the zip as
  `application/octet-stream`, then set `FileUri` to the binary's path from `/applications` on.
- Inputs and settings are stored together in display order. Times are stored as `[days.]hh:mm:ss`, choices by name.

## Unknown

- How GPA assigns `sortindex` (the order of tiles in a room). New links here leave it empty.
- Behaviour on other GPA versions, with a HomeServer, or with several different projects open.
- Any way to start commissioning.
