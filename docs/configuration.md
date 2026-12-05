# Configuration

STAMS keeps everything in one data directory:

| Path | Contents |
| --- | --- |
| `stams.toml` | Settings, described below |
| `stams.db` | SQLite database of element sets, transponders, source status, pass history, and received telemetry frames |
| `cache/` | Downloaded source files, one `<key>.txt` per feed |

`stams serve` uses the default data directory unless you pass `--data-dir`:

| Platform | Default data directory |
| --- | --- |
| macOS | `~/Library/Application Support/stams` |
| Linux | `$XDG_DATA_HOME/stams`, or `~/.local/share/stams` when unset |

If `stams.toml` does not exist, the server writes one with defaults and no
`[location]` table. The server logs a warning at every start while the location is
not set, and `GET /api/v1/passes`, `POST /api/v1/track`, and
`POST /api/v1/track/preposition` answer 409 until it is:

```json
{"detail": [{"field": "location", "message": "location is not set"}]}
```

`stams passes` prints that as `error: location: location is not set`. `stams demo`
writes its own `stams.toml`, with a location, into a fresh temporary directory and
refuses to run if one already exists in the directory you give it.

Settings can be changed while the server runs, either by editing `stams.toml` or
through `GET` and `PATCH /api/v1/settings`. A patch is merged into the current
settings, validated, and saved to `stams.toml`; an invalid patch is refused and
nothing changes.

The server checks `stams.toml` every 2 seconds. When its content has changed since
the server last read or wrote it, the server reloads it and applies the change the
same way as an API change, including the `settings.changed` event. If the edited file
is invalid, or has been removed, the server logs an error naming every refused
setting, keeps running with the settings it has, and checks again when the file next
changes. An API change made while an invalid or unreadable file is on disk is refused
with the same error and the file is left as it is.

A hand edit is picked up within 2 seconds. An API change made before then starts from
the file's contents, not from the settings in memory, so the hand edit is kept and
applied along with the change. This holds for routes that rewrite a whole list, such
as adding a device or changing one satellite. A `PATCH /api/v1/settings` that sends a
list still replaces that list.

Applying a change restarts only what the change touches:

| Section | Effect of a change |
| --- | --- |
| `[location]` | Pass prediction uses the new position |
| `[[sources]]` | The source refresh loop is rebuilt with the new sources |
| `[[decoders]]` | Only decoders whose table was added, removed, or changed reconnect; the others stay connected |
| `[[devices]]` | Only devices whose table was added, removed, or changed reconnect; the others stay connected |
| `[roles.preference]` | Used for the next role selection; no device reconnects |
| `[tracker]` | Used from the next track; a running track keeps the values it started with |
| `[server]` | Saved; takes effect after a restart |

Every other setting takes effect immediately.

Every table rejects keys it does not define, so a misspelled setting is an error
rather than being ignored. The error names the offending setting by its path: names joined with `.` and list
positions in brackets, such as `devices[0].driver` or `roles.preference.uplink[1]`.

Every HTTP 422 answer carries the same body, a list with one entry per refused field:

```json
{"detail": [{"field": "location.latitude", "message": "Input should be less than or equal to 90"}]}
```

A problem with the request itself is prefixed with where it was found, such as
`body.hz` or `path.name`. Loading a settings file reports every invalid setting, not
only the first.

## Top-level settings

| Key | Default | Meaning |
| --- | --- | --- |
| `ptt_policy` | `"never"` | `"never"` refuses every request to key a transmitter. `"manual"` and `"auto"` allow keying. Unkeying is always allowed. |
| `tick_rate_hz` | `1.0` | Greater than 0 and at most 5. How many times per second the tracker updates the rotator. |

## `[location]`

The station position used for pass prediction. Leaving it out is allowed: the server
starts, warns, and refuses pass prediction until it is set. Set it in the file or
with a patch that gives all four keys, such as
`PATCH /api/v1/settings` with `{"location": {"name": "Home", "latitude": 39.0, "longitude": -98.0, "elevation_m": 400}}`.

| Key | Default | Meaning |
| --- | --- | --- |
| `name` | required | Label for the station |
| `latitude` | required | Degrees north, -90 to 90 |
| `longitude` | required | Degrees east, -180 to 180 |
| `elevation_m` | required | Height above sea level in metres |

## `[server]`

| Key | Default | Meaning |
| --- | --- | --- |
| `bind` | `"127.0.0.1:8730"` | `HOST:PORT` to listen on. An IPv6 host needs brackets, as in `[::1]:8730`. |
| `allowed_hosts` | `[]` | Extra hostnames or addresses a request may name in its `Host` header, such as `["station.lan"]`. |

The `--bind` option of `stams serve` overrides this value. The control API has no
authentication. Binding a non-loopback address, such as `0.0.0.0:8730`, lets anyone
who can reach that port move the rotator, retune radios, and change settings.
STAMS prints a warning at startup when you do this. Keep it on loopback and put an
authenticating proxy or an SSH tunnel in front of it if you need remote access.

Because the API has no authentication, a web page open in your browser could
otherwise send a request to the station, such as parking the rotator, without any
preflight. STAMS refuses every request that is not GET, HEAD, or OPTIONS, and every
WebSocket handshake, with `403` when its `Origin` header names a different host or
port than its `Host` header. A request with no `Origin` is refused only when
`Sec-Fetch-Site` is `cross-site`. Clients that send neither header, such as `curl` and
the `stams` command line, are not affected. A reverse proxy in front of STAMS must pass
the original `Host` header through, or the browser's own requests will be refused.

A page can also rebind its own domain name to the station's address, which makes its
`Origin` and `Host` agree and lets it read responses. To stop that, every request and
WebSocket handshake, `GET` included, is refused with `403` unless the hostname in its
`Host` header is `localhost`, `127.0.0.1`, `::1`, the host of `bind`, or listed in
`allowed_hosts`. The port, letter case, and a trailing dot are ignored, and changes to
`allowed_hosts` apply without a restart. When `bind` is a wildcard such as `0.0.0.0` and
`allowed_hosts` is empty, any `Host` is accepted and only the `Origin` check applies, so
that station is exposed to DNS rebinding until you set `allowed_hosts`.

## `[[devices]]`

One table per radio or rotator.

| Key | Default | Meaning |
| --- | --- | --- |
| `name` | required | Unique name used by the API and CLI |
| `driver` | required | Driver plugin name |
| `settings` | `{}` | Driver-specific settings table |
| `roles` | `[]` | Any of `"uplink"`, `"downlink"`, `"rotator"` |
| `coverage` | unset | Tunable ranges per role, as `{ low_hz, high_hz }` |
| `az_offset_deg` | `0.0` | Azimuth calibration offset in degrees, from -180 to 180; rotators only, non-zero is rejected on any other device. Applies to manual commands and tracking: added to every command before the limit check, subtracted from every readback |
| `el_offset_deg` | `0.0` | Elevation calibration offset in degrees, from -180 to 180; rotators only, non-zero is rejected on any other device. Applies to manual commands and tracking: added to every command before the limit check, subtracted from every readback |

`PATCH /api/v1/devices/{name}` patches each top-level key it names. A `settings`
object in the patch replaces the stored `settings` table instead of merging into it,
so changing `driver` does not leave the old driver's keys behind.

A device with the `rotator` role is a rotator and is looked up among the rotator
drivers. Any other device is a radio. A device cannot be both. Names must be unique
and each `driver` must be an installed plugin; the server refuses to start otherwise.

The bundled drivers are `sim`, available as both a radio and a rotator, `hamlib_net`,
a radio reached through a Hamlib `rigctld` daemon or an SDR application that answers
its protocol, `icom_civ`, an Icom radio on a CI-V serial port, `hamlib_rot`, a
rotator reached through a Hamlib `rotctld` daemon, and
`gs232`, a rotator on a GS-232A or GS-232B serial controller. Run
`GET /api/v1/schema/drivers` for the settings of every installed driver.

Simulated radio settings:

| Key | Default | Meaning |
| --- | --- | --- |
| `full_duplex` | `true` | Whether the radio can transmit and receive at once |
| `coverage_mhz` | `[[144, 148], [430, 450]]` | Tunable `[low, high]` ranges in MHz |

`hamlib_net` radio settings:

| Key | Default | Meaning |
| --- | --- | --- |
| `host` | `127.0.0.1` | Host running the daemon or the application |
| `port` | unset | TCP port, 1 to 65535; unset means `7356` for `gqrx` and `4532` otherwise |
| `timeout_s` | `2.0` | Timeout for each connect and each request, greater than 0 |
| `profile` | `"hamlib"` | `"hamlib"` for `rigctld`, `"sdrpp"` for SDR++, `"gqrx"` for GQRX, `"sdroxide"` for SDRoxide |
| `full_duplex` | `false` | Whether the radio can transmit and receive at once |
| `coverage_mhz` | `[[0.1, 6000]]` | Tunable `[low, high]` ranges in MHz; set it to the radio's bands |

The `sdrpp` and `gqrx` profiles are receivers: they cover the downlink only, offer
the FM, AM, USB, LSB, and CW modes, have no PTT or subtone, and are never chosen for
the uplink. See `docs/drivers.md` for the commands each profile sends.

A rig behind `rigctld`, transmitting and receiving at once on two bands:

```toml
[[devices]]
name = "ic9100"
driver = "hamlib_net"
roles = ["uplink", "downlink"]

[devices.settings]
host = "127.0.0.1"
port = 4532
profile = "hamlib"
full_duplex = true
coverage_mhz = [[144, 148], [430, 450]]
```

SDR++ following the downlink as a second receiver. Its rigctl server is set to port
4534 here, since `rigctld` above holds 4532 and `rotctld` usually holds 4533:

```toml
[[devices]]
name = "sdrpp"
driver = "hamlib_net"
roles = ["downlink"]

[devices.settings]
profile = "sdrpp"
port = 4534
```

A downlink receiver that is not the primary downlink is tuned as a follower.

`icom_civ` radio settings:

| Key | Default | Meaning |
| --- | --- | --- |
| `port` | required | Serial device path, or a serialx URL such as `socket://host:port` |
| `baudrate` | `19200` | Serial speed, greater than 0; must match the radio's CI-V baud rate |
| `model` | `"ic9100"` | `"ic9100"`, `"ic7410"`, or `"generic"` |
| `address` | unset | CI-V address, `0x01` to `0xDF`; unset means `0x7C` for `ic9100` and `generic`, `0x80` for `ic7410` |
| `timeout_s` | `0.5` | Time allowed for each reply, greater than 0 |
| `filter` | `1` | IF filter, `1`, `2`, or `3`, sent with every mode change |

The model sets coverage: `ic9100` covers 1.8 to 54, 144 to 148, and 430 to 450 MHz and
transmits and receives at once in satellite mode; `ic7410` covers 1.8 to 54 MHz, and
`generic` covers 0.1 to 60 MHz and has no data mode and no subtone. Narrow it further
with `coverage`. See `docs/drivers.md` for the frames each call sends.

An IC-9100 holding both roles, receiving on MAIN and transmitting on SUB in satellite
mode:

```toml
[[devices]]
name = "ic9100"
driver = "icom_civ"
roles = ["uplink", "downlink"]

[devices.settings]
port = "/dev/serial/by-id/usb-Silicon_Labs_CP2102_IC-9100_02010101-if00-port0"
model = "ic9100"
```

An IC-7410 as the uplink for a 10 m pass, such as a satellite with a 29 MHz uplink,
with the downlink on another receiver. `coverage` limits it to the 10 m band:

```toml
[[devices]]
name = "ic7410"
driver = "icom_civ"
roles = ["uplink"]
coverage = { uplink = [{ low_hz = 28_000_000, high_hz = 29_700_000 }] }

[devices.settings]
port = "/dev/serial/by-id/usb-Silicon_Labs_CP2102_IC-7410_02010101-if00-port0"
model = "ic7410"
```

Simulated rotator settings:

| Key | Default | Meaning |
| --- | --- | --- |
| `slew_deg_s` | `6.0` | Slew rate on each axis, greater than 0 |
| `az_max_deg` | `450` | Highest reachable azimuth |
| `el_max_deg` | `180` | Highest reachable elevation |

`hamlib_rot` rotator settings:

| Key | Default | Meaning |
| --- | --- | --- |
| `host` | `127.0.0.1` | Host running `rotctld` |
| `port` | `4533` | `rotctld` TCP port, 1 to 65535 |
| `timeout_s` | `2.0` | Timeout for each connect and request, greater than 0 |
| `az_min_deg` | `0` | Lowest azimuth accepted |
| `az_max_deg` | `450` | Highest azimuth accepted |
| `el_min_deg` | `0` | Lowest elevation accepted |
| `el_max_deg` | `180` | Highest elevation accepted |
| `home_az_deg` | `0` | Azimuth of the home that `park` moves to, from `az_min_deg` to `az_max_deg` |
| `home_el_deg` | `0` | Elevation of the home that `park` moves to, from `el_min_deg` to `el_max_deg` |
| `park_to_home` | `false` | Whether `park` skips the daemon's park command and always moves to `home_az_deg` and `home_el_deg` |

Unless `park_to_home` is set, `park` sends the daemon's park command. A backend without one, such as the GS-232
backends, answers that it is unsupported, and the driver moves to `home_az_deg` and
`home_el_deg` instead. The home position is in the device frame: it is sent as given,
without the device's calibration offsets. A home outside the limits is rejected when
the device is configured, at startup or when settings change, as a field error on the
home setting. With `park_to_home` set, `park` never sends the daemon's park command and
always moves to the home, so the tracker follows the park to that position instead of
verifying it by motion alone.

```toml
[[devices]]
name = "g5500"
driver = "hamlib_rot"
roles = ["rotator"]

[devices.settings]
host = "127.0.0.1"
port = 4533
```

`gs232` rotator settings:

| Key | Default | Meaning |
| --- | --- | --- |
| `port` | required | Serial device path, or a serialx URL such as `socket://host:port` |
| `baudrate` | `9600` | Serial speed, greater than 0; the link is 8N1 |
| `variant` | `"B"` | `"A"` or `"B"`, the controller's position reply format |
| `timeout_s` | `0.4` | Timeout for each read, greater than 0 |
| `az_max_deg` | `450` | `360`, or `450` when overlap is enabled on the controller |
| `el_max_deg` | `180` | `90` or `180` |
| `home_az_deg` | `0` | Azimuth that `park` moves to, from 0 to `az_max_deg` |
| `home_el_deg` | `0` | Elevation that `park` moves to, from 0 to `el_max_deg` |

The home position is in the device frame: it is sent as given, without the device's
calibration offsets. A home outside the limits is rejected when the device is
configured, at startup or when settings change, as a field error on the home setting.

```toml
[[devices]]
name = "g5500"
driver = "gs232"
roles = ["rotator"]

[devices.settings]
port = "/dev/serial/by-id/usb-FTDI_FT232R_USB_UART_A1B2C3-if00-port0"
variant = "B"
```

## `[roles.preference]`

Device names in order of preference for each role. Role selection tries the named
devices first, then every other device that holds the role in the order they appear
in the file. A half-duplex device that holds the uplink is never chosen for the
downlink. Every name must be a configured device; removing a device that is still
listed here is refused until the name is taken out. Renaming a device with
`PATCH /api/v1/devices/{name}` and a new `name` renames it here and in every
satellite's `device_overrides` in the same save.

```toml
[roles.preference]
uplink = ["ic9100", "ic7410"]
downlink = ["ic9100", "ic7410"]
rotator = ["g5500"]
```

## `[[satellites]]`

Operator settings for one satellite.

| Key | Default | Meaning |
| --- | --- | --- |
| `norad_id` | required | Catalog number |
| `enabled` | `true` | Whether the satellite is tracked |
| `priority` | `0` | Ranks this satellite's passes when two overlap: the higher value wins. See [Scheduling](#scheduling) |
| `min_elevation_deg` | `10.0` | Lowest peak elevation worth tracking. The scheduler queues only passes that reach it. Pass listings use their own minimum: `stams passes --min-el`, 0 by default. |
| `default_transponder` | unset | UUID of the transponder to use. Otherwise the first active one with an uplink, then the first active one |
| `transponders` | `[]` | Per-transponder overrides, below |
| `cal_down_hz` | `0` | Downlink calibration offset in hertz, from -50000 to 50000. Added to the radio-frame downlink frequency after Doppler correction. A transponder's own `cal_down_hz` replaces this value for that transponder. |
| `cal_up_hz` | `0` | Uplink calibration offset in hertz, from -50000 to 50000. Added to the radio-frame uplink frequency after Doppler correction. A transponder's own `cal_up_hz` replaces this value for that transponder. |
| `device_overrides` | `{}` | Device name per role that wins over automatic selection; each name must be a configured device that holds that role |

A `[[satellites.transponders]]` table needs a `uuid` and may set `description`,
`uplink_low_hz`, `uplink_high_hz`, `downlink_low_hz`, `downlink_high_hz`,
`uplink_mode`, `downlink_mode`, `inverting`, `baud`, `subtone_hz`, `callsign`,
`status` (`"active"`, `"inactive"`, or `"invalid"`), `cal_down_hz`, `cal_up_hz`, and
`retune_threshold_hz`. Any value you set replaces what the sources report for that
transponder. When both edges of a link are set, the low
edge must not exceed the high edge; a single frequency sets both edges to the same
value.

| Transponder key | Default | Meaning |
| --- | --- | --- |
| `cal_down_hz` | unset | Downlink calibration offset in hertz for this transponder, from -50000 to 50000; replaces the satellite's `cal_down_hz`. `stams cal` and `PATCH /api/v1/track/calibration` set it for the running transponder |
| `cal_up_hz` | unset | Uplink calibration offset in hertz for this transponder, from -50000 to 50000; replaces the satellite's `cal_up_hz`. `stams cal` and `PATCH /api/v1/track/calibration` set it for the running transponder |
| `retune_threshold_hz` | unset | Greater than 0. Retune threshold in hertz for this transponder; replaces the `[doppler.retune]` value for its mode |

## `[[sources]]`

One table per element or transponder source. A fresh install lists all five.

| Key | Default | Meaning |
| --- | --- | --- |
| `name` | required | Source plugin name; it must be registered in exactly one of the element-source and transponder-source groups |
| `enabled` | `true` | Whether the source runs |
| `settings` | `{}` | Source-specific settings table |

| Source | Settings and defaults |
| --- | --- |
| `celestrak` | `groups = ["amateur", "cubesat", "satnogs", "stations"]` (each name may contain only letters, digits, `-` and `_`; anything else is rejected when settings load), `base_url = "https://celestrak.org/NORAD/elements/gp.php"` |
| `satnogs_tle` | `base_url = "https://db.satnogs.org/api"`, `service = "Amateur"` |
| `satnogs_transmitters` | `base_url = "https://db.satnogs.org/api"`, `service = "Amateur"` |
| `amsat` | `tle_url = "https://www.amsat.org/tle/current/nasabare.txt"`, `omm_url` unset |
| `je9pel` | `url = "https://www.ne.jp/asahi/hamradio/je9pel/satslist.csv"` |

See [data-sources.md](data-sources.md) for what each source fetches and how often.
`GET /api/v1/schema/sources` returns the settings schema of every installed source.

## `[[decoders]]`

One table per external decoder, such as gr-satellites or Direwolf, that STAMS receives
telemetry frames from. None are configured by default. Each frame is stored with the
pass being tracked when it arrived, if any, and the history lists how many frames each
pass collected.

| Key | Default | Meaning |
| --- | --- | --- |
| `name` | required | Unique name; stored with every frame the decoder delivers |
| `driver` | required | Telemetry source plugin name |
| `enabled` | `true` | Whether STAMS connects to the decoder |
| `settings` | `{}` | Driver-specific settings table |

| Driver | Settings and defaults |
| --- | --- |
| `kiss_tcp` | `host = "127.0.0.1"`, `port = 8100` (gr-satellites' `--kiss_server` default; Direwolf's KISS port is 8001), `timeout_s = 5.0` |
| `sim` | `interval_s = 10.0`, `length = 32` |

`GET /api/v1/schema/decoders` returns the settings schema of every installed driver.
The Station page lists decoders in a table with an enable switch, test, edit, and remove
actions, and an add dialog built from that schema; the Log page expands a pass's frame
count into its stored frames.

```toml
[[decoders]]
name = "gr-satellites"
driver = "kiss_tcp"

[decoders.settings]
host = "127.0.0.1"
port = 8100
```

## `[scheduler]`

| Key | Default | Meaning |
| --- | --- | --- |
| `horizon_hours` | `48` | Default length of the window searched for passes, the window `stams track` picks its pass from, and the span the schedule table covers; greater than 0 and at most 168 |
| `auto` | `false` | Whether the scheduler queues passes and tracks them unattended. `stams auto on` and `stams auto off` set it |
| `lead_seconds` | `120` | Greater than 0. How many seconds before AOS the tracker pre-positions the rotator. The scheduler starts a pass this long before its AOS and counts the lead as part of the pass when it checks for overlaps |
| `park_at_los` | `true` | Whether the tracker parks the rotator at loss of signal |

At loss of signal with `park_at_los` set, the tracker sends one park command and stays
`parking` while the rotator drives home, reading it back every tick. When the driver
reports its home, as a move to `home_az_deg` and `home_el_deg` does, the readback feeds
the stall watchdog: the pass is recorded `completed` with reason `parked` once the
readback is within `stall_deg` of home, and `aborted` with the watchdog's reason if the
rotator stalls or stops answering on the way. A rotator that refuses the park, for
example a daemon answering its park command with an error, still ends the pass
`completed`, with reason `park refused: <message>`.

A native park that does not report its home is verified by motion alone. The pass is
`parked` once a readback has moved more than `stall_min_motion_deg` from where the park
started and the readbacks over the following 2 s span less than that on both axes. If no
readback moves that far within `stall_seconds`, the pass ends `completed` with reason
`park unverified: no motion in <stall_seconds> s` and a warning in the log. STAMS cannot
tell a rotator that was already home from a jammed one, so this is not an abort. A
native park that moves and then jams short of home is still recorded `parked`, because
motion alone cannot tell that from arriving home. A park that moves to a configured
home, as `gs232` always does and `hamlib_rot` does when the daemon has no park command or `park_to_home` is set,
is preferred because the tracker can follow it home.

A pass the scheduler decided not to run is recorded `skipped` with the reason. A running
automatic pass that the operator or a forced pass cuts short is recorded `aborted` with
reason `preempted by operator` or `preempted by <satellite>`.

A track stopped while it is `parking` was followed to LOS, so it is recorded `completed`
with reason `park cut short: <why>`, such as `park cut short: preempted by <satellite>`,
`park cut short: stopped by operator`, or `park cut short: service stopping`. Every stop
halts the rotator, so the rest of the park is abandoned and the rotator stays where it
halted until the next track or a manual command moves it. A track stopped before LOS is
recorded `aborted` with the stop's reason.

## Scheduling

The scheduler keeps a table of the passes of every enabled satellite over
`horizon_hours`, with a status for each. It predicts them again every 30 minutes, and
at once when the catalog, the location, the satellite list, or the `[scheduler]` settings
change. Each satellite is predicted on its own. A satellite whose prediction fails keeps
its previous passes, and its prediction is tried again after 60 seconds; the first
failure is logged as an error, repeats at debug level, and the recovery at info level.
`stams schedule` and `GET /api/v1/schedule` show the table, with a reason beside each
pass that is a candidate or skipped. Every change is published as a `schedule.updated`
event. After a catalog or settings change, the first prediction that succeeds is published
too, even when the table came out the same; when the whole prediction fails, that is the
retry 60 seconds later.

| Status | Meaning |
| --- | --- |
| `candidate` | Predicted but not tracked: the satellite is not enabled, `auto` is off, the peak is below `min_elevation_deg`, or the pass is not trackable |
| `queued` | Tracked unattended: the satellite is enabled and trackable, the peak reaches `min_elevation_deg`, and `auto` is on |
| `forced` | Tracked because the operator forced it, whether or not `auto` is on |
| `running` | The tracker is tracking it now |
| `done` | Started once and ended |
| `skipped` | Not tracked: it lost an overlap, its start failed, or it waited for a manual track until its LOS |

With `auto` off nothing is queued. Turning it off stops further queuing, but a running
pass finishes.

Two passes overlap when their spans, each starting `lead_seconds` before AOS, intersect.
Only one runs. The stronger pass is chosen by, in order: forced before queued, higher
`priority`, higher peak elevation, earlier AOS, then lower catalog number. The other is
`skipped` with a reason naming the winner, and is never partly run. Its history row is
written when its AOS arrives. A skipped pass whose history row cannot be written is logged
once, tried again every 60 seconds, and never delays the start of another pass. A row
still unwritten when a new prediction drops its pass, after its LOS, is given up and
logged.

The scheduler starts a pass `lead_seconds` before its AOS. A queued pass waits for a
running manual track and for a rotator that is still parking. A forced pass stops an
automatic track that is running, recorded `aborted` with reason `preempted by <satellite>`,
or `completed` with reason `park cut short: preempted by <satellite>` when it is already parking.
A running forced pass is never stopped this way: a later forced pass that overlaps it is
`skipped` with reason `overlaps <satellite> (forced, earlier)`.
The scheduler never stops a manual track; a pass still waiting for one at its LOS is
`skipped`. An operator can stop an automatic pass to track another with `POST
/api/v1/track` and `preempt: true`, or `stams track --preempt`; it is recorded `aborted`
with reason `preempted by operator`, or `completed` with reason `park cut short: preempted
by operator` when it is already parking. The web dashboard asks before doing this.

`stams schedule force NORAD` forces a satellite's first open pass, and `--aos` picks a
pass by its AOS; the `AOS (UTC)` column of `stams schedule`, for example
`2026-12-03T18:00:37Z`, can be pasted there as printed. `stams schedule unforce
NORAD` withdraws a force; without `--aos` it targets the forced pass. The same is
`POST /api/v1/schedule/force` with `norad_id`, `aos`, and `forced`, which answers 404
for a pass not in the table and 409 for a pass that is not trackable, already started,
over, or already skipped for good. Like `GET /api/v1/schedule`, it answers 409 naming
`location` while the location is unset. Forced marks are kept in memory only, so a
restart clears them.

## Telemetry

Each enabled decoder is connected when the service starts and reconnected with backoff
(1, 2, 5, 10, then 30 seconds) after its link ends or a connect fails. The delays keep
growing across reconnects and start over from 1 second only once a frame has been read
on a connection, so a peer that accepts and at once closes is retried as slowly as one
that refuses. Every frame it delivers is stored
in the `telemetry` table. A frame that arrives while a track is armed, prepositioning,
tracking, or parking is filed with that pass and its satellite's catalog number; a frame
at any other time is stored without a pass.

Two events carry telemetry. `telemetry.frame` is published for every stored frame with
the stored record, and is not kept in `GET /api/v1/events/recent`. `decoder.health` is
published with the decoder's `name`, connection state, and message whenever the state
changes. The count of frames received, with the count a decoder dropped as invalid, since the
decoder was configured is shown by `GET /api/v1/decoders` and sent with no event.

Stored frames are read with `GET /api/v1/telemetry?limit=50&pass_id=`, newest first:
`limit` is 1 to 500 and `pass_id`, when given, is at least 1 and keeps only that pass's
frames. `GET /api/v1/decoders` lists every decoder with its health, and
`POST /api/v1/decoders/{name}/test` disconnects and reconnects one (404 for an unknown
name; a disabled decoder stays disconnected). The command line equivalents are
`stams telemetry [--limit N] [--pass-id ID]`, `stams decoders list`, and
`stams decoders test NAME`. `stams demo` configures a `sim` decoder named `decoder`.

## `[tracker]`

These settings are read once when a track starts. A change applies from the next
track; a track already running keeps the values it started with.

| Key | Default | Meaning |
| --- | --- | --- |
| `deadband_deg` | `2.0` | Greater than 0. Angular error below which the rotator is not commanded |
| `deadband_bands` | `[]` | Elevation-dependent deadbands with distinct `min_elevation_deg`, each `{ min_elevation_deg, deadband_deg }` with `min_elevation_deg` from 0 to 90 and `deadband_deg` greater than 0. The band with the highest `min_elevation_deg` at or below the target elevation wins; below every band `deadband_deg` applies |
| `flip_elevation_deg` | `75.0` | Greater than 0 and at most 90. Peak elevation above which the tracker flips the pass |
| `stall_deg` | `5.0` | Greater than 0. A rotator is stalled when its readback is more than `stall_deg` from the commanded position and has moved less than `stall_min_motion_deg` over `stall_seconds` |
| `stall_min_motion_deg` | `1.0` | Greater than 0. Minimum motion in degrees over `stall_seconds` that counts as moving |
| `stall_seconds` | `15.0` | Greater than 0. Length in seconds of the window over which motion is measured |

## `[doppler]`

Doppler correction settings, used while a pass is tracked. During a pass,
`stams dial <hz>` or `PATCH /api/v1/track/dial` moves the satellite-frame downlink,
and `stams cal --down HZ --up HZ` or `PATCH /api/v1/track/calibration` sets the radio
offsets for the running transponder. The offsets are saved as that transponder's
`cal_down_hz` and `cal_up_hz` under its `[[satellites]]` entry, which is created when
missing. The reply of either carries the track status after the next tick, so its
radio frequencies already show the change. When no tick completes within two tick
periods, the reply carries the current status instead. Both work from arming until LOS; once the
rotator is parking they answer 409.
A dial frequency must be greater than 0 and, for a transponder with downlink edges,
within 50 kHz of them; an offset must be within 50 kHz either way. Anything else
answers 422 naming the field.

When tracking begins at AOS, STAMS tells each selected radio whose application has a
recorder to start recording, and tells it to stop when the pass ends or is stopped.
Only the SDR++ and GQRX profiles of `hamlib_net` have one. Nothing is sent while the
rotator is prepositioning, for a pass that never reaches AOS, or when `tuning` is
`"off"`. A recorder command that fails is handled like any other radio failure.

A radio that refuses or fails a command during a pass is logged, reported once per
pass as a `track.alert` event, and left alone for `radio_retry_seconds`. The pass
goes on with the other radios. A radio that reconnects during a pass, for example
after a power cycle, gets its role, mode, and tone commands again before it is next
tuned. Whatever frequency it comes back on is not taken as a dial turn: it is set
back to the Doppler-corrected frequency. A failed reconfigure is handled like any
other radio failure.

| Key | Default | Meaning |
| --- | --- | --- |
| `tuning` | `"full"` | Which links are retuned: `"full"`, `"downlink_only"`, `"uplink_only"`, or `"off"`. With `"off"` STAMS leaves the radios alone during a pass: no role, mode, tone, frequency, or recording commands are sent |
| `master_dial` | `"downlink"` | Which link an operator's dial turn drives: `"downlink"`, `"uplink"`, or `"both"` |
| `intent_threshold_hz` | `20` | Greater than 0. Smallest dial movement in hertz treated as an operator's intent to retune rather than drift |
| `radio_retry_seconds` | `10.0` | Greater than 0. Seconds to wait before retrying a radio that refused or failed a command |

### `[doppler.retune]`

A radio is retuned only when its frequency is off by more than the threshold for its
mode. Modes share four groups. A transponder's `retune_threshold_hz` replaces the
group value for that transponder.

| Key | Default | Modes | Meaning |
| --- | --- | --- | --- |
| `ssb_hz` | `50` | LSB, USB | Greater than 0 |
| `cw_hz` | `50` | CW, CWR | Greater than 0 |
| `fm_hz` | `500` | FM, AM | Greater than 0 |
| `digital_hz` | `20` | DATA | Greater than 0 |

## Example

```toml
ptt_policy = "never"

[location]
name = "Home"
latitude = 39.0
longitude = -98.0
elevation_m = 400

[server]
bind = "127.0.0.1:8730"

[[devices]]
name = "ic9100"
driver = "sim"
roles = ["uplink", "downlink"]

[[devices]]
name = "g5500"
driver = "sim"
roles = ["rotator"]

[roles.preference]
uplink = ["ic9100"]
downlink = ["ic9100"]
rotator = ["g5500"]

[[satellites]]
norad_id = 25544
min_elevation_deg = 5.0

[[sources]]
name = "celestrak"
settings = { groups = ["amateur", "stations"] }

[[sources]]
name = "satnogs_tle"
```
