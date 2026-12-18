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
- **Associations:** GPA's client uses the content type `application/xml;type=associations` and
  deletes by association uid. This server posts the same shape that `GET` returns. *(not verified)*
- **Delete:** `DELETE` on the edit link. *(not verified)*
- The open GPA window receives every change and redraws.
- A record that refers to a missing record makes the window throw an unhandled exception.
  Create in dependency order: data point, then logic blocks, then connections.
- Drawing a connection in the editor creates the `LogicConnection` **and** sets
  `IsConnected="True"` on both ports in the two `LogicNode` records. Do both. `LineType` is
  `ElbowArrow`; `Segments` may be empty and the editor routes the line itself.
- Writing blocks and connections to a page that the Logic Editor is showing can crash the window
  even with correct ids and order.

## Storage

- The open project lives in a SQLite working copy named after the session id, under
  `%ProgramData%\Gira\Gira Project Assistant\Service\Configuration\Db\`. It survives a crash of
  the window and is used again when the project is reopened.
- The saved project database (named after the project id) is only updated when GPA saves or
  closes the project.

## Unknown

- Whether creating a `ChannelView` also creates its `DataPointView` slots.
- The exact request for creating and deleting associations.
- Behaviour on other GPA versions, with a HomeServer, or with several projects open.
- Any way to start commissioning.
