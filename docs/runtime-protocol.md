# CDE2 Runtime and Protocol Guide

This document defines runtime ownership, component orchestration, persistent
configuration, and wire-data behavior. The supported daily entry is the root
Windows runner; component commands in this page are diagnostic interfaces, not
an alternative startup workflow.

For installation, use [windows-wsl-install.md](windows-wsl-install.md). For
build/test policy, use [build-test.md](build-test.md).

## Running the complete demo

Build first, then start from the Windows source root:

```powershell
.\cde2.ps1 build
.\cde2.ps1 start
```

`start` verifies the selected immutable installation and its Windows launcher. It stays in the foreground so `Ctrl+C` can stop components created by
this run. To suppress browser launch:

```powershell
.\cde2.ps1 start -NoBrowser
```

From another PowerShell, an idempotent owned-process shutdown is:

```powershell
.\cde2.ps1 stop
```

Closing a browser tab does not stop the runtime. Runtime-input, toolchain, or
configuration changes require a new `build`; changes limited to documentation
or tests update source provenance but may reuse the same immutable payload.
`start` never runs mutable source or silently rebuilds a stale payload.

Operator ownership follows its persistent state directory across immutable
builds. If `start` finds an older build owned by that directory, it authenticates
the exact instance, requests a graceful shutdown, waits for it to release its
state, and then starts the selected build. `stop` can likewise stop that owned
older build. A current compatible instance is still reused without restarting.
Legacy instance records additionally require proof from the recorded process
start time and its actual WSL state/configuration paths when the build path has
changed. A different state directory, mismatched instance or unverified port
owner is rejected; deleting the ownership record is not an upgrade procedure.

The Linux Operator journals each child launch under `child-runs/` in its state
directory before spawning it. The record binds the run ID to the boot ID,
Operator PID and birth time, and the child's PID, birth time and process group
once available. Startup and stop reconcile launches of a dead Operator.
Recovery verifies each process's inherited launch marker and signals it through
a PID file descriptor, including descendants left in the recorded group.

## Installed runtime model

A build produces three deliberately separate locations:

```text
Windows source checkout
  editable source + Windows Git authority only

WSL XDG data
  immutable Python/frontend/Jolt runtime payload, keyed by runtime digest

Windows sibling cde2_runtime
  current selection, launcher records, persistent user data, mutable cache,
  and local source packages
```

On the current workstation, the default Windows root is
`..\cde2_runtime` relative to the source checkout. The installed dispatcher is
`<InstallRoot>\cde2-runtime.ps1`; root `cde2.ps1` validates source/build
freshness before delegating to it. Mutable Operator state remains in native WSL
per-checkout state, not inside the immutable payload. Installed-runtime
ephemeris cache is also outside the payload, physically under
`<InstallRoot>\temp\ephemeris` by default or `<TempRoot>\ephemeris` when
explicitly overridden; `DataRoot` remains reserved for user-owned persistent
data, including formally adopted Rail inputs under logical `data/rails/`.

## Startup sequence and readiness

The Windows launcher starts the installed WSL runtime, which starts the loopback Operator and invokes
`workflow.startDemo`. The Operator performs fixed-port admission before
starting anything, then starts and verifies components in this order:

1. Start the `JoltConsumer` binary listener on `127.0.0.1:7780`.
2. Wait for the Dashboard JSONL listener on `127.0.0.1:7777` and its HTTP server.
3. Start `cde2.streams.rebound` on the installed `examples/inputs/many_body_100.bin`.
   It connects to both listeners and accepts timing and seek commands on `127.0.0.1:7778`.

Readiness requires the control listener's bind confirmation, a fresh body catalog
received by the Dashboard, and Jolt's first successful physics update on a full live snapshot.
The Windows launcher then prints both URLs and asks the Windows default browser
to open the Dashboard unless `-NoBrowser` was requested. If Windows rejects
the URL, the foreground runtime stays ready. The launcher prints the address
and saves the Windows error under `%LOCALAPPDATA%\CDE2\logs\runtime\*.browser.log`.
The Operator response fields `runId` and
`joltStreamerRunId` identify the same producer run.

If any step fails, only processes created by that workflow are rolled back, in
reverse order. An unknown fixed-port owner is reported and left untouched. Do
not change listeners to `0.0.0.0` or force-kill a process to bypass ownership
checks.

## Default endpoints

| Address | Role | Protocol |
|---|---|---|
| `127.0.0.1:7777` | Dashboard stream listener | TCP JSONL |
| `127.0.0.1:7778` | live REBOUND runtime control | request/response JSON |
| `127.0.0.1:7780` | JoltConsumer stream listener | CDE2 binary frames |
| `http://127.0.0.1:8787` | Operator UI/API | HTTP/WebSocket |
| `http://127.0.0.1:8788` | Dashboard UI/stream | HTTP/WebSocket |

Every endpoint is loopback-only.

## Live demo state and collision authority

```text
cde2.streams.rebound (one simulation, control :7778)
  ├─ display states / maneuver commands ↔ Dashboard :7777 → browser :8788/ws
  └─ physical body catalog and samples → JoltConsumer :7780 → contact logs
```

REBOUND owns orbital integration and trajectory generation. A body added in
the Dashboard enters Jolt's catalog at the same simulation time, including
while paused. Confirmed maneuvers affect subsequent live samples. A preview
runs in isolation. Jolt owns physical contact/collision detection.

With IAS15 and basic gravity, both full REBOUND producers treat a trailing block
of zero-mass particles as test particles when every preceding particle has
positive mass. The stream sets `N_active` after loading the scene or after the
first massless spawn into an all-massive scene. These particles still feel every
massive body and keep their original stream indices. An explicit archive
partition, a mixed mass ordering, or custom test-particle, variational, collision
or boundary settings retain their original behavior.

### Godot encounter snapshots

The authenticated loopback game connection carries JSON control lines and binary position frames in TCP order. Client commands still use UTF-8 JSON followed by LF.

| Server record | Contents and ordering |
|---|---|
| `op=catalog` (JSONL) | Starts a session, follows a reset, or replaces the roster after removal. `session` identifies the encounter. The ordered `bodies` array gives each row's `id`, `name`, `radius` and `primary`. The first catalog of each session also gives `ship_visuals` (stable ID bindings, type definitions and the default ship type). |
| `G3P1` (binary) | Four ASCII magic bytes, a little-endian uint32 body count, then that many catalog-ordered XYZ triples of little-endian IEEE 754 binary64 metres. Payload length is exactly `24 * count`; the count includes planets. The C++ sender writes directly from the accepted position buffer. |
| `op=state` (JSONL) | Commits the preceding position frame together with time, controls, fuel, encounter outcome, preview and events. After a catalog, its first position frame and state arrive before the client presents the new roster. HUD-only changes such as speed or preview readiness send just this line. |
| Error (JSONL) | A command error is delivered at its place in stream order. |

Read records at their boundaries: a binary XYZ component may contain the LF byte. Position updates follow accepted simulation time; between updates the receiver retains the last committed positions. A paused simulation with unchanged controls and preview produces no new state messages. The client also accepts the earlier full JSONL snapshots for replay. `remaining_delta_v_m_s` remains the player's ideal impulse budget, or null after removal. Maneuver execution requires a fresh preview and explicit confirmation. [Ship type catalog](../resources/ships/catalog.json) · [C++ position sender](../src/native/jolt_consumer/flight_core/godot_stream.cpp)

For each accepted step the game bulk-reads REBOUND positions and sends the Jolt process one binary frame with one little-endian FP64 row per spacecraft (radius, start XYZ, end XYZ). The native consumer chooses the sweep axis with the fewest overlapping intervals and also considers a frame translating with the fleet's median displacement when the best axis retains more than half the pairs. It checks touching bounds inclusively and performs the final relative sphere casts in the same process. Hits carry roster indices, a contact fraction and an end-overlap flag. A frame terminator and candidate count complete the reply. The game maps indices back to stable IDs and applies hits in simulation-time and ID order before advancing. [Frame bridge](../src/cde2/game/contacts.py) · [Native broad phase](../src/native/jolt_consumer/encounter_sweep.h) · [Performance review](parallel-performance.md)

### Dashboard delivery under load

#### sim_core orbital constellation

In Operator, choose **运行实时可视化 → 实时数据链 → 轨道来源 → sim_core 轨道星座** and start the realtime workflow. If the complete demo is running, use **停止演示组件** first. The default constellation has 10,000 maneuverable spacecraft orbiting Earth. The 512-row display limit includes Earth. The Physics step setting controls the integration interval in simulation seconds. The display clock initially publishes at 30 Hz. The component's Realtime option enables wall-clock pacing.

The streamer owns one native world. It packs a bounded roster into FP64 `CDE2KIN1` and sends a `create_bodies` on a roster change or a new TCP connection. Body IDs include their generation. The selection prioritizes the focus and flagship, then spacecraft in the camera interest sphere, then formation representatives. The frame header includes `tick`, `frame_sequence`, `total_sim_entities`, `displayed_entities` and the last event sequence. The Dashboard negotiates `cde2.kinematics.v1` and acknowledges each complete snapshot with `kinematic_received`. One frame can be outstanding and one newer frame can await delivery. The owner keeps stepping while a client is stalled or disconnected.

The catalog advertises `sim_core_protocol=cde2.sim-core.v1` and a per-run `stream_instance_id`. Dashboard commands use the reverse TCP channel. The independent loopback control socket accepts the same newline-delimited requests with a 1 MiB limit, 32 outstanding clients and a two-second deadline. Each command carries `type=command`, a `command_id` and the stream instance. Editor `request_id` is also accepted. Entity mutations carry a generation-qualified `entity_id` and `expected_revision`. The owner applies them at a boundary and replies with the command ID, entity ID, revision and success or error. A repeated mutation with identical contents returns its recorded reply. Reusing an ID with different contents fails. The WebSocket's immediate `command_ack` acknowledges dispatch. The owner sends `sim_core_ack`, `maneuver_result` or `runtime_timing` after processing.

The editor uses `maneuver.preview` and an explicit `maneuver.commit` or `maneuver.update`. Reference and interactive queries preserve the confirmable preview. Pause, prediction, orbital coast, timed thrust and relative-velocity matching use the same owner. `sim_core.predict` accepts up to 32 entity IDs and 4,096 result rows. The Dashboard requests forecast tracks for its selected bodies. Ordered `sim_core_events` carry contact, impulse, completion and fuel-depletion records. The browser resumes with `sim_core.events` and its last applied sequence. The producer keeps receipts and events in a process-private temporary database for the duration of the run. Operator's complete REBOUND/Jolt demo continues to use its own contact authority.

The Dashboard's `future_settings` command selects `adaptive_turns` (default 1.25 revolutions), `adaptive_horizon`, or `uniform`. `future_horizon` caps each forecast at seven days. `future_min_horizon` sets the earliest turns-based stop, and `future_turns=0` uses the full horizon. `future_max_angle_deg` accepts 0.5 to 45 degrees. The owner budgets up to 16,384 nodes across the selected spacecraft and their reference body. Each track has its own times and ends at its own turn, time, or node limit. The selected gravity reference covers the latest actual spacecraft endpoint.

Adaptive orbital tracks use `CDE2FT2\0` inside the existing binary envelope. The prefix is little-endian `<8sII` (magic, JSON byte count, aligned payload offset). Each track's `offset` and `count` address rows of seven little-endian doubles ordered as `t,x,y,z,vx,vy,vz`. Time is in simulation seconds. Position and velocity both include the stream's position scale. Equal times preserve the two tangents of an impulse in incoming/outgoing order. The Worker evaluates moving references at the same time and subdivides relative cubic curves using the camera's CSS pixel scale. Depth and vertex limits bound the work at extreme zoom. REBOUND, Rails and uniform forecasts use the four-double `CDE2FT1\0` format.

A legacy JSON subscriber to the compact kinematics stream uses a catalog prepared on first use and rebuilt after catalog or appearance changes. In the native backend the display library consumes the FP64 rows, computes orbit and gravity together, and writes the dynamic JSON fields. Modern subscribers receive the existing binary payload.

Each browser has one WebSocket sender and a bounded outbox, including the
feed-thread handoff. Unsent `state`, `maneuver_state`, and text/binary
`future_trails` snapshots are replaced by the latest of the same kind between
ordering barriers. A slow browser therefore may omit intermediate visual
samples; simulation integration, fuel accounting and executed maneuver history
are unaffected. Init, seek, maneuver events, command results and acknowledgments
retain their ordering and are never silently coalesced.

The outbox permits at most 256 messages and 64 MiB of encoded payload per
client; the single in-flight message counts against the same byte budget. A
send stalled for 10 seconds or an outbox overflow closes that client with
WebSocket code 1013; reconnect obtains the latest cached snapshot. Clients have
independent senders. Init clears old state/prediction caches so reconnect
cannot combine two stream generations, and a lost streamer connection clears
them as well.

### Streamer TCP delivery

The REBOUND and Rail streamers write TCP JSONL through one bounded writer
thread (`cde2.runtime.delivery.TCPSink`). The simulation thread hands over a
detached copy of each packet and never waits on encoding or a socket; the
writer owns JSON/`CDE2BIN1` encoding, sending and the command reader. Pending
data, including the frame being sent, is limited to 256 packets and 64 MiB of
charged size, one encoded frame to 16 MiB, and one frame's send to 2 seconds.
Incoming commands are limited to 256 lines and 1 MiB.

`--tcp-delivery` selects the consumer contract:

- `reliable` (default) never coalesces or drops a packet. Exceeding a budget,
  a send deadline or a lost peer fails the stream explicitly on its next
  write; it never blocks integration.
- `display` is for the Dashboard. Operator-managed streamers use it whenever
  they target the Dashboard listener. Unsent `snapshot`, `maneuver_state` and
  `future_trails` are replaced by the latest of the same kind before encoding,
  but never across a reliable packet. Overflow, a stalled send or a lost peer
  closes that consumer session instead: its unsent packets are discarded, the
  run keeps integrating, and the writer reconnects in the background.

After a display reconnect, the next simulation boundary emits a fresh baseline
before any later packet: `create_bodies` (with `stream_instance_id`,
`context_revision`, `event_sequence` and a new `metadata_revision`), the
current `snapshot`, `maneuver_state` and `runtime_timing`. Nothing queued for
the previous consumer crosses that cut. Display snapshots omit per-body radius,
visual, tag and display-name metadata; each carries the `metadata_revision` of
the `create_bodies` it depends on, and the Dashboard rejects a snapshot whose
baseline it has not received. The live producer writes every physical sample
to a separate reliable Jolt connection, including during a display disconnect.

A display TCP writer marks its `create_bodies` baseline with
`tcp_delivery: "display"`. For that revision, the Dashboard reader checks for
already-readable data before converting, deriving fields and encoding for the
browser. It keeps the latest ordinary snapshot and maneuver status in wire
order, flushing when the socket has no more data ready or after an 8 ms drain
window. Exact-event samples, topology changes, predictions, binary frames and
control messages flush pending telemetry before delivery. Streams without the
marker and file replay retain per-packet processing. Velocity-derived display
acceleration uses the interval between delivered states.

The Dashboard WebSocket accepts a connection-local `display_subscribe` message
with `state_format` set to `cde2.live-state.v1`. On this connection an ordinary
enriched state can use binary FP64 rows. Other clients continue receiving JSON.
A reliable JSON `state_layout` precedes the first frame for a new layout. It
contains the format, a positive revision and each row's static metadata in wire
order, including its public index, identity, mass, radius and display fields.
A membership, ordering or metadata change publishes a new layout. A late
subscriber can bootstrap from a complete JSON snapshot before opting in.

A display producer can advertise `kinematic_format: cde2.kinematics.v1` in
`create_bodies`. The Dashboard opts in for that TCP session with a
`display_subscribe` reply naming the same format. A WebSocket subscriber can
also include this field. Ordinary kinematic frames pass through unchanged.
Each `CDE2KIN1` frame has a 24-byte prefix with four little-endian uint32s
(metadata revision, body count, JSON header length, aligned data offset).
The header contains the state time, authority and sampling metadata, including
a sparse `thrust_acceleration` map keyed by body ID in scaled stream units.
The payload has six little-endian FP64 values per body in the current topology's
wire order (position followed by velocity). TCP uses the existing `CDE2BIN1`
length envelope. A new session needs its own baseline and subscription. Exact
two-sided events remain ordered JSON. A successful time jump carries
`trajectory_break: true` on its destination snapshot. The snapshot is an
ordering barrier even when its seek acknowledgement follows it. Streams without
thrust telemetry report unknown non-gravitational acceleration. REBOUND supplies its system
energy in source units at `energy_time_s`, at most once per wall-clock second.

Each binary frame starts with the eight ASCII bytes `CDE2POS1`, then four
little-endian uint32 values for layout revision, row count, UTF-8 JSON header
length and data offset. The header is the original state object without its
bodies. Its end is padded to the next eight-byte boundary. Each row contains
`x y z vx vy vz ax ay az gax gay gaz ngax ngay ngaz` and the fourteen
orbit fields `a e inc Omega omega f P n h d v rhill r_peri r_apo`, all
little-endian doubles. Nonfinite slots decode to the JSON value null.
The entire frame uses one immutable layout and can replace older ordinary
frames within the same ordering boundary. Exact-event samples and frames
whose fields do not fit this schema travel as full JSON. Future-trail
binary messages keep their own magic and delivery rules.

For equatorial orbits the ascending node is set to zero. The argument of
periapsis is measured from inertial +X in the direction of motion. Circular
orbits use zero argument of periapsis and measure phase from the node or +X.
The periapsis distance uses angular momentum for every conic. Unbound orbits
have a null apoapsis and period. A numerically parabolic orbit also has a null
semimajor axis. The viewer subtracts its camera target in double precision
before transferring body and trajectory positions as Float32 GPU vertices.

The bundled Dashboard requests `state_protocol: "cde2.maneuver-state-delta.v1"`
on `maneuver.status`. A display TCP peer that accepts the request publishes a
full `maneuver_state` with a `state_revision`. Each subsequent
`maneuver_state_delta` carries the stream instance, context, event sequence,
authoritative `time_s`, previous `base_state_revision`, next `state_revision`,
and complete status rows for the changed craft IDs. A change to the context or
event sequence can have an empty row list. Coasting with unchanged status
needs no status packet. Position telemetry carries the advancing clock.

Deltas are ordering barriers in the bounded TCP and WebSocket queues.
Topology announcements and successful seeks publish fresh baselines. After a
TCP reconnect the producer resumes full packets until the new peer subscribes.
WebSocket subscribers joining mid-burn receive a materialized full baseline
with the time of its last authoritative maneuver sample. A newer position
sample can arrive before the next fuel update. Clients can resynchronize with
another `maneuver.status` request. On a negotiated feed, legacy WebSocket
clients receive a full state for each maneuver status change. Reliable TCP,
file output and command results retain the full-state schema.

The Dashboard feed bounds a JSONL line or binary payload to 16 MiB. It emits
`{"type": "stream_delivery", "connected": true, "stream_instance_id": ...}`
after the first baseline of each streamer connection and `connected: false`
when that connection ends. Commands whose response may have been lost in
between are reported as delivery-unknown; see
[native-maneuvers.md](native-maneuvers.md#分块交付与结果查询).

Trajectory geometry reuses GPU buffer capacity. Growing a trail disposes the
old geometry before allocating the replacement; clearing/removing a trail
disposes its current geometry. Updating a BufferAttribute must not abandon an
older allocation on every frame.

Regression coverage is in `tests/unit/test_dashboard_delivery.py` (blocked
client, high-rate feed, ordering, binary predictions, reconnect and queue/send
limits) and `tests/frontend/dashboard.spec.ts` (actual WebGL allocations).
The managed-WSL diagnostic `tools/benchmarks/dashboard_soak.py` accepts explicit
`--rail`, `--flight-core` and `--output` paths and reports separate windows of
Rail/enrichment/JSON timings and RSS. It reads the selected Rail without
adopting it or changing runtime configuration; it does not model a live dynamic
spacecraft, GPU, or browser queues.

Read authoritative contact events in the Jolt/Operator log. Forwarding those
events to the Dashboard event feed is future work.

## Operator configuration and path semantics

The active schema is v4. Its mutable default is:

```text
<per-checkout WSL state>/installed-runtime/operator/config-v4.wsl.json
```

The Operator persists configuration atomically. Existing v1/v2/v3 files may be
read once as migration sources; they are retained and never modified or
deleted. Browser local storage contains UI preferences, not process commands or
runtime authority.

Portable relative paths resolve by prefix:

- `examples/...` resolves inside the immutable payload's tracked examples;
- `resources/...` resolves inside the immutable payload's tracked first-party
  resources;
- `third_party/ephemeris/kernels/...` resolves to the manifest-verified,
  machine-local upstream kernel store under the selected EphemerisRoot
  (default `<SourceRoot>\third_party\ephemeris`) and is exposed read-only to
  ephemeris tooling;
- `temp/ephemeris/...` resolves to disposable ephemeris cache: direct
  source-maintainer commands use `<SourceRoot>\temp\ephemeris`, while the
  installed runtime defaults to `<InstallRoot>\temp\ephemeris` and honors an
  explicit `<TempRoot>\ephemeris` mapping. Ephemeris conversion writes its JSON
  snapshot, REBOUND input, and candidate Rail here;
- `data/...` resolves inside the configured external persistent-data root and
  must not be used as the automatic ephemeris cache. A Rail explicitly adopted
  for long-term streamer/Jolt use lives under logical `data/rails/`;
- `bin/...` resolves inside the immutable artifact root;
- other relative component paths resolve inside the immutable app root.

Do not edit files inside the payload to change a command. Use Operator config
or rebuild the source that defines a default. Do not point a runtime component
at an unverified kernel, a download `.part`, or an arbitrary file outside these
roots.

## Runtime controls and maneuvers

The Dashboard sends typed commands through the stream store. The demo uses
one REBOUND control target for timing and seek. Runtime commands include

- time scale;
- output FPS;
- pause/resume;
- seek where the selected stream supports it;
- create-body, appearance and maneuver commands;
- future-trail parameters.

Vue components must use `useStreamStore().sendCommand()` rather than write raw
WebSocket payloads. A committed maneuver must reach the runtime that owns the
dynamic entity, update authoritative state/velocity, and return in subsequent
streamed state. Frontend-only offsets are previews.

The body editor previews changes on the current and seek-preview models in both
the Dashboard and its attached popout. Drafts travel over the window sync channel.
Save sends `set_visual` with the stable `body_id`, a `request_id` and the complete
`visual` object. REBOUND and Rail apply the edit even while paused and send a
reliable `body_visuals` packet with `ok`, the same `request_id`, and a `bodies`
array of `{idx, body_id, visual}` entries. A rejected edit carries an empty array
and an `error`. New Dashboard clients receive the latest edits after their
initial state. A new streamer connection includes the current visuals in its
`create_bodies` baseline. Appearance edits preserve trajectory samples and
maneuver revisions.

`add_body`, `set_visual` and the stream catalog accept these optional visual fields.
`icon_size_px` selects a camera-facing diamond with that diameter in CSS pixels
(4–96). Omit it to draw the scaled geometry. `geometry_color` sets the sRGB
`#RRGGBB` color of the body's model or map icon, including its seek preview.
`orbit_color` sets the color of its history and predicted orbit in the same
format. Each color defaults independently to the theme's group color.
Maneuver overlays keep their planning colors. Collision
radius and dynamics come from the body's physical properties.

Native maneuvers execute in vendored REBOUND IAS15 for both physical REBOUND
scenes and dynamic Rail overlays. Kinematic SPICE/Rail bodies cannot maneuver.
Physical units come from input metadata or explicit `streamer.inputUnits`;
display scaling never determines force or propellant units.

Plans contain stable segment/node IDs, impulses and finite burns, linear
thrust curves, and spherical direction curves. Direction modes include RTN/VNB
relative to a selected body, an inertial vector, and a fixed inertial target
point. The native module owns event boundaries and physical dry/fuel mass.

A preview runs in an isolated, bounded process using an authoritative
snapshot. Confirmation refers to its opaque token and exact plan revision.
Running revisions specify a future effective time; the previous plan keeps
executing until that boundary. Expired or stale confirmations are rejected.
Already spent fuel and executed history cannot be rewritten.

On disconnect, the Dashboard discards local previews and pending requests.
Reconnection queries authoritative state and never automatically resubmits a
commit; a commit, update or abort whose response was lost is looked up by
`request_id` with `maneuver.result`. Saving/loading a plan never arms it. Operator v4 migrates v1–v3 files
read-only and translates an explicit old `future.gmatUnits` to `inputUnits`.

The protocol, persistence and renderer-independent KSP-style node interface
are specified in [native-maneuvers.md](native-maneuvers.md).

## Adopted orbital policies (P6)

The accepted default combination is native IAS15 with accepted-step display
sampling, `linear-v1` Rail and `single-v1` grouping. Hermite and dependency
grouping remain explicit experiments: P4/P5 passed correctness checks but failed
their frozen performance exits. See [P6 adoption and rollback](orbital-mechanics-p6.md).

Internal prediction requests may explicitly select `exact-output-stops` for
compatibility; physical reference queries always use isolated exact propagation.
Unknown request or snapshot numerical policies fail explicitly. Prefix caches
include sampling policy and backend; a native failure never silently switches
to Python, another interpolator, or another grouping policy. Numerical context
changes invalidate old previews and require fresh confirmation. Existing JSON,
`CDE2BIN1/CDE2FT1`, legacy Rail reads and C ABI v1 remain supported.

Editing or cancelling a prediction invalidates its worker generation. The
resident worker checks the generation at integration and delivery boundaries.
Its mailbox drops stale results. A timeout or crash retires the worker. Dragging
a node can reuse a checkpoint strictly before its new boundary when the base
snapshot, preceding plan segments, backend and sampling policy match.

## JSONL stream protocol

The visualization protocol contains one JSON object per line.

### `init`

An `init` packet defines the gravity constant, body metadata, and optional
absolute-time basis:

```json
{
  "type": "init",
  "G": 6.6743e-11,
  "bodies": [
    {
      "idx": 0,
      "id": "Earth",
      "m": 5.97219e24,
      "r": 6378137.0,
      "tags": {"group": "planet"}
    }
  ],
  "time_basis": {
    "type": "seconds_since_epoch",
    "unit": "s",
    "epoch_utcgregorian": "21 May 2026 00:00:00.000",
    "epoch_et_seconds_tdb": 832723269.183,
    "source": "spice"
  }
}
```

### `state`

High-rate frames retain relative time:

```json
{
  "type": "state",
  "t": 12.5,
  "bodies": [
    {"idx": 0, "x": 0, "y": 0, "z": 0, "vx": 0, "vy": 0, "vz": 0}
  ]
}
```

Do not replace `t`/`time` with Unix timestamps or ISO 8601 strings. Absolute
time is optional, low-frequency stream metadata in `time_basis`; CDE2-owned
epochs use `UTCGregorian` in `epoch_utcgregorian`.

### Future trails

Physical `future_trails` use the same native IAS15 snapshot model as maneuver
preview and include confirmed future burns and revisions. Prediction runs
asynchronously in a separate supervised persistent worker, bounded by `future_max_points`.
Unitless demonstration scenes retain ordinary copied-REBOUND future trails.
Large planetary and satellite Rail bodies remain kinematic and are sampled
from their validated rail instead of receiving maneuvers.

Operator-managed streamers use `--future-wire-format auto`: TCP future trails
use the existing `CDE2BIN1 <byte-count>\n` envelope and `CDE2FT1` payload; regular
state/control messages remain JSONL. The payload stores Float64 relative seconds
and positions. Dashboard forwards these bytes through grouping and WebSocket
without decoding/re-encoding the point tree. File/stdout output and explicitly
selected `--future-wire-format json` retain JSON compatibility.

Physical future-trail scaling and packet construction run in the prediction
worker before its result is delivered. The flight loop only consumes the completed
packet after checking the context revision. This prevents dense prediction
serialization from blocking live integration; sample budgets and physics are
unchanged. `tools/benchmarks/rail_delivery.py` measures isolated Rail → Dashboard
→ WebSocket arrival gaps with real dynamic-body creation, while `rail_epoch.py`
separates integration cost from elapsed simulation time. Run these diagnostics
through the managed WSL execution path; they are not substitutes for release gates.

### Replay fixtures

Synthetic collision packets are allowed in explicitly documented
`examples/replays/` or tests. They are fixtures, never production collision
authority.

## Binary Jolt protocol

The demo enables the live output of `cde2.streams.rebound` with
`--jolt-port 7780 --jolt-dt <simulation-seconds>`. The Operator takes this
interval from `jolt.physics_dt`. It is independent of display FPS and
Dashboard connectivity. Sampling includes the full simulation, even when the
Dashboard hides the central body. Positions, velocities and sphere radii use
metres and seconds for a physical input with declared units. An unlabelled
archive keeps its native units. Both positions and radii are independent of the
Dashboard's display scale settings.

All fields are little-endian with no padding.

| Frame | Contents |
|---|---|
| Live catalog `0x4A4F4C54` | uint32 count, then one entry per slot. Each entry is uint16 ID byte length, float32 positive sphere radius, then the UTF-8 ID bytes. IDs must be nonempty, unique and free of ASCII control characters below 0x20. Maximum 65,536 bodies and 16 MiB of ID bytes per catalog. |
| Live snapshot `0x4A4F4C44` | float64 simulation time, uint32 count, then one 52-byte row per slot in order. Each row holds a uint32 slot and six float64 values in `x y z vx vy vz` order. Live times are nondecreasing. Commands can publish a new state at the same time. |
| Discontinuity `0x4A4F4C52` | No payload. The immediately following snapshot supplies the destination poses of a seek. A missing or invalid snapshot terminates the stream with an error. |
| End `0x4A4F4C45` | float64 final simulation time. |

The first catalog and each replacement take effect with the next complete,
validated snapshot. Omitted IDs leave the world. Surviving IDs keep their
Jolt bodies and contact history even if the slot changes. Jolt uses
double-precision world positions and reports the two stable IDs in
`body_a.body_id` and `body_b.body_id` of a `cde2.jolt.collision_begin.v1`
event. Its `simulation_time_s` and `step` identify the completed sample. For
streamed contacts, `contact_time_s` gives the first contact along the sampled
segment. An endpoint-only contact uses the sample time. Begins within a sample
are emitted in contact-time order, with slot indices breaking ties.

In stream mode the default worker pool starts with one background worker.
At catalog boundaries Jolt sizes the pool to one worker per 512 bodies,
rounded up and limited by available hardware threads. An explicit
`--threads` value fixes the worker count for the run.

Native IAS15 supplies physical samples from each accepted trajectory window.
Without native dense output, REBOUND advances to each physical sampling time.
Between consecutive samples Jolt sweeps the two spheres using their relative
linear motion. The consumer computes relative positions in double precision
and clips long casts into the target's local frame. Curved paths are represented
by the sequence of sampled chords. A continuous pass produces one begin, including
when the bodies are already separated at the end of the interval. First poses,
radius changes and same-time updates are evaluated at their endpoint. Seek sends
the discontinuity marker, publishes its destination and restarts the sampling grid there.

The standalone `cde2.streams.binary` producer and existing recordings use
the fixed create frame `0x4A4F4C42`, followed by f64 snapshots or legacy
`0x4A4F4C53` snapshots with six float32 values per row, and the same end
frame. `--snapshot-format f32` writes the legacy snapshot format.
Both snapshot formats support the discontinuity marker. Older recordings
without the marker treat increasing sample times as continuous motion. Omitted
slots in a partial fixed-catalog snapshot hold their last supplied pose.

## SPICE rails and dynamic overlays

Large solar-system bodies should be converted to `CDE2TRK1` candidates,
explicitly adopted as durable Rail inputs, and sampled as kinematic bodies or
trigger volumes. Dynamically created spacecraft, probes, debris, and player
entities remain runtime-propagated.

Rail gameplay detects contact between two spacecraft and between a spacecraft
and the surface of a celestial body. The flight-object groups are `ship`,
`spacecraft` and `probe`. Other Rail entries with
a positive physical radius provide prescribed surfaces. A zero-radius entry
remains available as an origin or trajectory reference. A pure celestial
catalog skips contact queries. All celestial trajectories follow the original
ephemeris through an encounter. When a Rail contains both a planetary system
barycenter and a positive-radius track for the planet itself, only the planet
supplies that surface. A barycenter with a radius can stand in for a planet
whose track is absent. This uses the `spice_target` codes or standard planet
and barycenter names in the catalog. [NAIF body IDs](https://naif.jpl.nasa.gov/pub/naif/toolkit_docs/C/req/naif_ids.html)

The ratio of `--radius-scale` to `--position-scale`
converts stored radii to Rail position units. Both scales must be positive
and finite. The radius scale defaults to the position scale, so applying a
common scale preserves physical contact. Jolt checks candidate contacts
against double-precision sphere centres and radii with zero speculative
distance. A Rail `collision_begin` includes `penetration_depth` in the
file's position units. It is the penetration at the reporting substep for a
contact still in progress, and zero for a completed passage or tangency.

Standalone Rail also checks continuous motion between collision substeps,
including the final partial physics step. Each traversed pair of Rail knots
is checked once. Swept sphere bounds filter candidate pairs. Linear tracks
use their relative line segment, and cubic Hermite tracks use the extrema
of the squared relative distance to find every entry, including grazing
contact. Jolt confirms contact at a point on that same trajectory. The
consumer releases cached entries as simulation time advances.

The live Rail streamer starts one local `JoltConsumer --rail-flight-contacts`
child when the first flight object with a physical radius is present. The
streamer supplies the same spacecraft states used for the Dashboard, together
with the contemporaneous ephemeris. The sampler splits at accepted IAS15 step
ends, Rail knots and maneuver boundaries. A spacecraft follows the cubic
Hermite reconstruction of its endpoint positions and velocities in each
interval. The Rail retains its stored linear or Hermite policy. The
compatibility integrators supply output endpoint states. Display size, FPS
and trajectory decimation do not scale physical geometry.

The local stdin protocol uses little-endian fields. `C` carries a uint32
UTF-8 JSON byte count and a catalog array in stable source-index order.
Each entry contains `body_id`, `radius`, `group`, `interpolation`, and
optionally `spice_target`. `S` and `R` carry a float64 simulation time
and one contiguous `(body_count, 6)` float64 position/velocity array in
Rail units. A catalog append takes effect with a complete same-time pose.
A same-time velocity update starts the outgoing arc of an impulse. `R`
establishes the destination pose of a seek. Native collision records with
both source IDs go to the streamer's diagnostic log. EOF closes the child.

`simulation_time_s` and `step` identify the reporting substep time and its
enclosing physics step. `contact_time_s` gives the first touch for that
contact episode. Multiple entries within one substep are emitted in contact
time order, with source indices breaking ties. An initial overlap is reported
at the initial pose.

Upstream BSP/TLS inputs are not caches: their local authority is the ignored,
read-only `third_party/ephemeris/kernels/` directory and every accepted file
must match the tracked kernel manifest. CDE2-authored body constants remain in
`resources/ephemeris/body_constants.json`. Partial downloads, conversion JSON
snapshots, REBOUND outputs, candidate Rail files, and tests use logical
`temp/ephemeris/{downloads,outputs,rails,tests}` and may be deleted and rebuilt.
They never enter the immutable payload, Git, or a source ZIP.

Conversion and adoption are separate transactions. `ephemeris.convert` writes
only disposable candidates under `temp/ephemeris/`; it never overwrites a Rail
that components already consume. The explicit "adopt generated Rail" action
must validate the complete candidate, stage a copy inside the selected
DataRoot, and atomically replace the canonical durable target under
`data/rails/`. Only after promotion succeeds may the Operator update both
streamer and Jolt to the durable path. A missing, invalid, interrupted, or
failed promotion leaves the previous durable Rail and configuration unchanged.
The adopted Rail remains external user/machine data and is excluded from Git,
the immutable payload, and source releases.

For rail streams, `--dynamic-backend rebound` is the normal overlay backend.
Rail bodies provide external gravity but remain kinematic. `rk4` and `constant`
are explicitly selected debug modes; native failures never select them automatically. See
[resources/ephemeris/README.md](../resources/ephemeris/README.md) for data
preparation.

## Prediction process boundary

Only the authoritative streamer accepts a committed maneuver. Prediction
processes receive immutable snapshots, have bounded sampling and a timeout,
and cannot mutate live spacecraft or plan storage. A failed or crashed preview
returns a structured error; its owned process is reaped and the streamer
continues. See [native-maneuvers.md](native-maneuvers.md).

Editor predictions return from the persistent worker as ordered binary chunks
of at most about 256 KiB of states, each written within 2 seconds, followed by
a terminal manifest. The service's reader thread validates and assembles one
generation at a time within 32 MiB and 262144 body states. A worker that cannot
complete a frame stops rather than appending to a partial frame, and the
service reports it as a crash and replaces the worker. Rejected, duplicated,
reordered, stale-generation or incomplete chunks never publish a complete
result.

### Accepted IAS15 trajectory sampling (P3)

Native IAS15 JSONL display streams advance to deterministic simulation-time
control windows, truncated at physical events. Real-time windows span
`0.05 * time_scale` simulation seconds. A sealed trajectory can end earlier at
its storage limit or a maneuver boundary. Non-real-time and formal prediction windows
span at most 300 seconds. Interactive prediction retains 30-second advancement
checks and its cooperative work budget. Output counts, display FPS and camera
changes do not select integration endpoints. Exact isolated reference queries
and the explicitly labelled `exact-output-stops` compatibility policy retain
their previous behavior. Compatibility mode is not P3 structural acceptance.

`sampling_kind: ias15-accepted-trajectory-v1` identifies the accepted-step
polynomial policy. Predictions carry a `trajectory_id` derived from their full
physical snapshot, plan, interval and numerical policy. Live block identities
are scoped to the stream instance, context revision and accepted-step sequence.
`sample_kinds` identifies each prediction-grid row: 0 = exact accepted state,
1 = display polynomial query, 2 = exact event, 3 = isolated exact/reference or
compatibility query. Live snapshots use the singular `sample_kind` field.
`authoritative_time_s` identifies committed physics time; JSONL `time` and
Dashboard `t` remain the requested display time. Maneuver freshness uses the
authoritative time.

`trajectory_events` contains ordered `{time_s, kind: "exact-event", continuous,
left, right}` records. Each side maps body IDs to `[position, velocity]` vectors,
in SI for maneuver predictions and stream-scaled units for snapshot/future
packets. Both sides are mandatory and count against point/byte budgets separately
from the requested display grid. Insufficient budget fails the request. Native
sampling does not extrapolate outside its sealed coverage. Event snapshots are
reliable ordering barriers through both TCP and WebSocket delivery; historical
and predicted geometry split at the two sides, including continuous force or
revision boundaries. History compaction preserves retained event-side points.

Dashboard and Operator timing commands add `output_scope: "display"`. The live
producer applies `output_fps` to its display stream. Its Jolt samples stay on
the configured simulation-time grid across FPS changes, time-scale changes and
pause/resume. Standalone binary producers ignore display-scoped FPS and retain
their direct unscoped controls. Responses with `output_role: "physical"` do not overwrite Dashboard
display FPS. `CDE2BIN1`, `CDE2FT1`, P2 generation/sequence/coverage validation,
preview confirmation, fuel commitment, revision boundaries and Jolt contact
authority remain unchanged. Partial prediction chunks never acquire a token.

Implementation and measured acceptance are recorded in
[orbital-mechanics-p3.md](orbital-mechanics-p3.md).

### Independent Rail groups (P5, opt-in)

The default is `single-v1`. Maintainer Rail-stream diagnostics can explicitly
select `--rail-grouping rail-dependencies-v1 --rail-group-workers 1` (or 2/4
workers); the corresponding WSL process environment overrides are
`CDE2_RAIL_GROUPING` and `CDE2_RAIL_GROUP_WORKERS`. These are numerical diagnostic
settings, not new root runner commands or an Operator adoption action. A
Windows-shell environment variable is not implicitly forwarded into WSL.

Only native IAS15 Rail sessions with zero internal gravitational mass and no
foreign force callback qualify. Stable-ID dependency components include active
and pending-plan dynamic references; shared kinematic Rail sources create no
edge. Unknown dependencies and pairwise distance termination conservatively
join the bodies. Ordinary coupled REBOUND sessions retain their shared solver.
Each component owns its full integrator, force workspace and Rail query cache;
only read-only file pages are shared. More than 256 components coalesce into
one group, and the grouped numerical session rejects more than 4096 particles.

All components checkpoint and commit at the same existing control/event boundary.
Any failure restores every complete integrator; the parent accepted-state mirror,
fuel ledger, history and previously sealed trajectory remain unchanged. Reaching
a per-group trajectory resource bound before the common endpoint fails the
transaction instead of publishing mixed epochs. Staged trajectory quotas sum
to at most 16 MiB, with another 16 MiB for the previous sealed window. Each group
also retains at most 4096 accepted steps. Snapshots carry `rail_grouping` and
complete `group_states`, stable particle mappings and force signatures. Policy
changes invalidate preview context; topology changes happen only at accepted
boundaries and preserve unaffected complete workspaces. Queries require all
groups' accepted coverage and never advance a group for a display timestamp.

An opt-in process reuses at most three native background threads plus its caller.
Workers own distinct simulations; invocations of that pool serialize. The
existing isolated preview and future processes each stay on one numerical lane,
so a runtime reserves at most four live plus two prediction lanes. This is a
fixed concurrency reservation, not OS scheduler priority or a global budget for
multiple runtime instances. Prediction process supervision remains responsible
for cancellation/crash isolation. Parallel correctness is tested, but parallel
performance promotion requires a demonstrated sequential grouping benefit.
See [P5 implementation and acceptance](orbital-mechanics-p5.md).

## Maintainer diagnostics

The root commands remain preferred. When isolating a stream module, run it in
the managed WSL shadow with an explicit source import path. For example, this
prints JSONL to the terminal without starting the Dashboard:

```powershell
.\tools\wsl\run.ps1 -WorkspaceRoot $PWD.Path -DevArguments @(
  "exec", "--", "bash", "-lc",
  'export PYTHONPATH="$PWD/src"; exec python -m cde2.streams.rebound --input examples/inputs/many_body_100.bin --include-static-source --t-end 1 --dt-out 0.2 --mode stdout'
)
```

To isolate the verified Jolt listener after a build:

```powershell
.\tools\wsl\run.ps1 -WorkspaceRoot $PWD.Path -DevArguments @(
  "run-jolt", "--config", "Release", "--", "--port", "7780"
)
```

These commands operate in the development shadow and do not represent the
installed full-demo lifecycle. Do not use Linux Git or modify their working
directory.

## Frontend state boundaries

- `stream` owns WebSocket/worker/reconnect/snapshot transport.
- `workspace` owns persisted layout, viewer, trajectory, and popout state.
- `runtime` owns timing, seek, maneuver, and create-body actions.
- `events` owns the bounded event feed.
- Panels are registered through typed `PANEL_MANIFEST` and the component map.
- The orbit view is not a panel: `OrbitPanel` is a full-screen scene layer
  rendered once behind the toolbar and panel grid (one WebGL context across
  breakpoints). Only panels, the toolbar and floating docks take pointer input;
  empty grid space reaches the scene. The camera frames the largest panel-free
  grid area (`domain/sceneSafeArea.ts`) through an orthographic view offset, and
  the canvas renders only when the scene, camera or maneuver overlay changes.
- Appearance (`src/appearance.ts`) owns the dark/light theme, the
  reduced-transparency choice and the glass settings (tint opacity, frost,
  refraction on/off, strength, chromatic aberration, lens map, elasticity,
  quality). They are stored per origin under `cde2.theme`, `cde2.transparency`
  and `cde2.glass*` keys and followed by popouts through `storage` events. CSS
  tokens live in `src/theme.css`; canvas, WebGL, SVG and chart colors come from
  `SCENE_PALETTES` in `domain/visualTheme.ts`. Theme changes recolor existing
  materials and allocate no GPU buffers.
- Glass surfaces use the `v-liquid-glass` directive (`domain/liquidGlass.ts`),
  a Vue port of liquid-glass-react (MIT; lens maps and license in
  `domain/liquidGlassMaps.ts`). Its SVG filter (lens-map displacement, split
  per color channel) runs in each surface's own `backdrop-filter` and is
  Chromium-only; other engines keep frost, tint and rims. Do not give an
  ancestor of a glass surface `backdrop-filter` or rounded `overflow` clipping:
  either makes it a backdrop root and the glass sees nothing behind it.
- Refraction is re-filtered on every scene frame, which a GPU absorbs but a
  software WebGL renderer cannot. Quality `auto` starts at `full` (`frost` when
  WebGL reports a software rasterizer) and steps down to `chrome` (dock, HUD and
  menus only) and then `frost` when scene frames are measurably slow; Glass
  settings → Quality overrides it. Large panels split color only when enabled.
- On desktop the panels are either gridstack tiles or free-floating windows
  (`cde2.layoutMode`). Windows (`WindowWorkspace.vue`, `domain/windowLayout.ts`)
  overlap in last-touched order, snap their position and edges to a workspace
  grid (`cde2.snapSize`; Alt places freely) rather than to each other, and
  persist in `cde2.windowLayout.v1`. The scene frames the largest window-free
  region the same way it frames the largest tile-free region.
- Popouts synchronize same-origin snapshots through `BroadcastChannel`.
- Viewer geometry/appearance is independent of collision shape.

Production frontend assets are served only from the selected immutable
payload. There is no tracked root `static/`.

## Versioned Rail ephemeris (P4)

Interpolation is part of the file's physical identity. `CDE2TRK1` retains each
legacy consumer's linear interpolation and boundary behavior. Missing policy,
`linear_or_hermite_runtime`, and `linear-v1` mean the same legacy policy; other
policy names fail explicitly. There is no per-consumer interpolation override.

Hermite files use `CDE2TRK2`, JSON `schema: cde2.trajectory_rails.v2`, `version: 2`,
and `interpolation: hermite-v1`. Old readers reject the distinct magic. Both
formats have eight magic bytes, a little-endian uint32 JSON byte length, UTF-8
JSON, and little-endian Float64 data in `[frame][body][x,y,z,vx,vy,vz]` order.
The header is bounded to 4 MiB. V2 requires two or more knots, positive finite
representable intervals, finite states, consistent counts/coverage, unique body
IDs, explicit position/velocity/time/mass units, frame/observer/aberration mode,
absolute epoch and ET/TDB epoch, and source provenance. The last knot is exactly
`t_end_seconds`; the preceding knots are `t_start_seconds + i*sample_dt_seconds`.
`duration_seconds` equals end minus start. Outside-coverage queries fail, and
runtime startup and complete predictions validate their requested coverage first.

The opt-in SPICE generator records the **actual representable ET offsets** for
the interval and final time; `requested_sample_dt_seconds` and
`requested_duration_seconds` retain the requested values. A shortened final
interval uses its actual endpoint difference. If uniform knot offsets cease to
be representable at that absolute ET, generation fails explicitly. The legacy
generator's timing and linear interpretation remain unchanged.

For an interval of length `h`, use `u=(t-t0)/h`, `d=p1-p0`, `c1=h*v0`,
`c2=3*d-2*c1-h*v1`, and `c3=-2*d+c1+h*v1`. Then
`p=p0+u*(c1+u*(c2+u*c3))` and `v=(c1+u*(2*c2+3*u*c3))/h`.
Exact knots return the stored state. Local time and position differences reduce
cancellation; velocity is the derivative of the same position polynomial.
The result is C1, with no claim of C2 continuity. See the
[NAIF Hermite definition](https://naif.jpl.nasa.gov/pub/naif/toolkit_docs/C/cspice/hrmint_c.html)
and [CSPICE ET/state conventions](https://naif.jpl.nasa.gov/pub/naif/toolkit_docs/C/cspice/spkezr_c.html).

`streams/rail_table.py` owns Python parsing, validation and reference evaluation.
Jolt and flight core share `rail_interpolation.h` and strict v2 metadata parsing.
The existing C ABI remains; `cde2_fc_rail_v2` adds the versioned coverage contract,
and the old entry rejects new magic. Every simulation owns its writable state
and current-interval coefficient cache; read-only file mappings share OS pages.
Selected-body display/reference reads do not alter the force callback cache.
Reverse, repeated and non-monotonic IAS15 trial queries have the same semantics.

One opened descriptor supplies the header, full content SHA-256, validated data
and native mapping. A sealed descriptor includes digest, format/policy, coverage,
time basis, units and frame. Workers compare the expected descriptor after
opening a file; snapshots and force calls do not repeatedly hash a live Rail.
Private frozen-snapshot transport carries the access path outside the physical
identity, with a `CDR4` length-prefixed UTF-8 access envelope. Changing a path to
identical bytes does not change the physics identity. Content or policy changes
invalidate prefix/preview/future/trajectory generations; confirmation of a token
from an old physical context fails.

Generation defaults to `--rail-interpolation linear-v1`; the explicit alternative
is `hermite-v1`. Operator persists the same choice as
`ephemeris.railInterpolation`, filling missing old configuration with `linear-v1`.
The choice applies only when generating a candidate in logical `temp/ephemeris/`.

Adoption and managed starts share the command lock. An active streamer or Jolt
using the target Rail, or active generation, causes a stop-before-adoption error.
Adoption validates the whole candidate and derives time/units from its header,
stages and verifies it inside DataRoot, and commits the Rail plus configuration.
The adjacent `*.rail-transaction.json` journal retains the old configuration and
a checked backup of the old Rail. Pending transactions roll both files back;
committed transactions finish cleanup. Rollback completion is journaled before
removing its backup, so recovery itself is repeatable. Cancellation waits for
filesystem work and rollback before releasing startup/config locks. Startup
recovers the journal before loading configuration. No running hot switch or
automatic adoption is provided. P4 measurements and limitations are recorded in
[orbital-mechanics-p4.md](orbital-mechanics-p4.md).

## Troubleshooting

### `start` says the build is stale

Run the exact command it prints, normally:

```powershell
.\cde2.ps1 build -Config Release
```

Do not edit manifests or switch `current.json` manually.

### A fixed port is occupied

Run `cde2.ps1 stop`. If `doctor` still reports an owner, inspect that PID; CDE2
will not stop it without ownership evidence.

### Dashboard opens but shows no stream

Inspect Operator state/logs for both `dashboard` and `streamer`. Complete
`start` waits for the first body catalog received by the Dashboard.

### Jolt is ready but the Dashboard has no collision event

This is the current documented limitation. Inspect Jolt/Operator logs for the
authoritative event; Dashboard event routing is future work.

### `import rebound` fails

Follow the two sequential vendored installation steps in
[windows-wsl-install.md](windows-wsl-install.md). Do not install PyPI
`rebound`.

### Native maneuver requests fail

Check `maneuver_capabilities.reason`, physical input units, IAS15 selection,
the dynamic target, scene frame, available fuel and time coverage. An expired
preview needs a later effective time or paused planning. A crashed/timed-out
preview can be requested again; it does not require restarting the streamer.
