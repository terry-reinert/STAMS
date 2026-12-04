# STAMS

Satellite Tracking and Monitoring Station, a service for amateur radio satellite
ground stations: pass prediction, rotator tracking of a pass, the satellite catalog,
device selection, and the HTTP API and command line. Rotators can be driven through a
Hamlib `rotctld` daemon or a GS-232 serial interface. Radios can be driven through a
Hamlib `rigctld` daemon or Icom CI-V, and SDR++, GQRX, and SDRoxide can be tuned as
receivers.

## What it does today

- Predicts passes for your location from orbital elements and transponder data
  downloaded from four public sources that need no login: Celestrak, SatNOGS DB,
  AMSAT, and JE9PEL.
- Keeps a satellite catalog in SQLite and applies your overrides from `stams.toml`,
  such as a corrected frequency or a chosen default transponder.
- Drives a simulated radio and a simulated rotator, so the API, command line, and
  device handling can be used without hardware.
- Tracks a pass with the satellite's rotator: `stams track` pre-positions the rotator
  before AOS, follows the satellite, parks or holds at LOS, and stops on a stall.
  `stams status` shows the track and `stams history` lists past passes and how each
  one ended. A pass still open when the service stopped is recorded as aborted with
  reason `service restarted` at the next start.
- Chooses which radio takes the uplink and which takes the downlink for a transponder,
  from each device's frequency coverage and your preference order.
- Doppler-corrects the selected radios through a transponder while a pass is tracked:
  `stams track --transponder` picks the transponder, the radios follow when you turn
  the dial, `stams dial` moves the downlink from the command line, and `stams cal`
  sets and saves the radio offsets for that transponder. `stams status` shows the
  receive and transmit frequencies.
- Serves a web UI: a dashboard with the pass list, a sky plot, and live tracking,
  plus station, satellites, and log pages.
- Serves an HTTP API with a WebSocket stream of live events, and a `stams` command
  line client for it.
- Schedules passes: with `stams auto on` it tracks each pass of an enabled satellite
  unattended, settles overlaps by priority and peak elevation, and lets you force or
  withdraw a pass (`stams schedule`, `stams schedule force NORAD`).
- Ingests telemetry over KISS TCP from external decoders: each frame is stored, filed
  with the pass being tracked, and streamed as an event. `stams telemetry` lists stored
  frames, `stams decoders list` shows each decoder's connection, and `stams decoders
  test NAME` reconnects one.
- Runs a self-contained demo with `stams demo`, which includes a simulated decoder
  that produces frames.

## Supported hardware

- Simulated devices: the `sim` radio and `sim` rotator drivers.
- Rotators: any az/el rotator reachable through a Hamlib `rotctld` daemon, with the
  `hamlib_rot` driver. See `docs/drivers.md`.
- Rotators: GS-232A and GS-232B serial interfaces, with the `gs232` driver. The Yaesu
  G-5500 with a GS-232B is the reference setup; see `docs/hardware-checklist.md`.
- Radios: any rig reachable through a Hamlib `rigctld` daemon, with the `hamlib_net`
  driver and the `hamlib` profile. See `docs/drivers.md`.
- Radios: Icom IC-9100, with satellite mode, and IC-7410 over CI-V, with the `icom_civ`
  driver. See `docs/drivers.md` and `docs/hardware-checklist.md`.
- Receivers: SDR++, GQRX, and SDRoxide through their rigctl-compatible servers, with
  the `hamlib_net` driver and the `sdrpp`, `gqrx`, or `sdroxide` profile.

## Planned

- Rotators with an EasyComm interface

## Quick start

Requires Python 3.14 and [uv](https://docs.astral.sh/uv/).

```sh
uv tool install git+https://github.com/terry-reinert/stams
stams demo     # simulated radios and rotator, bundled elements, no network
```

That install gives the API and the command line only; it has no web build. To get the web
UI, build a wheel that includes it and install that instead (needs Node 24 and pnpm):

```sh
pnpm --dir web install --frozen-lockfile && pnpm --dir web run build && uv build
uv tool install --force dist/stams-*.whl
```

`stams demo` listens on `http://127.0.0.1:8730`. With the web build installed, open
`http://127.0.0.1:8730/` in a browser for the web UI. `/api/docs` is the interactive API
reference, and `stams passes` in another terminal lists upcoming passes.

To run against your own station:

```sh
stams serve    # uses the default data directory and its stams.toml
```

The first run writes a default `stams.toml` without a station location, and pass
prediction is refused until you set one. Set your location and devices as described in
[docs/configuration.md](docs/configuration.md); the running server picks up edits to
the file within a few seconds. Run `stams --help` for the satellite, source, device, rotator, radio, and tracking
commands.

```sh
stams telemetry --limit 20      # newest stored telemetry frames
stams telemetry --pass-id 7     # frames filed with one pass
stams decoders list             # decoders and their connection state
stams decoders test gr-sats     # reconnect one decoder
```

`stams demo` uses a small file bundled with the package that holds Celestrak element
sets plus one synthetic object used for tests, and a few hand-written transponders so
passes are trackable. The transponder frequencies are plausible demo values, not current
settings for any real satellite. Its passes drift out of date;
elements older than 30 days are marked stale.
STAMS has no authentication, so it listens on `127.0.0.1` unless you pass `--bind`.

## Documentation

- [docs/configuration.md](docs/configuration.md): every `stams.toml` setting and its default
- [docs/data-sources.md](docs/data-sources.md): where element and transponder data comes from, how often, and what a halted source means
- [docs/drivers.md](docs/drivers.md): the contract for radio and rotator drivers, and how to register one as a plugin
- [deploy/stams.service](deploy/stams.service): systemd unit for an always-on station

## Development

```sh
uv sync
uv run pytest -q
```

The web UI lives in `web/` and needs Node 24 and pnpm:

```sh
pnpm --dir web install
pnpm --dir web run dev    # proxies /api to a running `stams serve` or `stams demo`
pnpm --dir web run check  # lint, format check, type check, tests
pnpm --dir web run build  # writes the files `stams serve` serves
```

Installing from the git URL gives the API and command line only. A wheel built with
`pnpm --dir web run build && uv build` includes the web UI.

See `CLAUDE.md` for the full toolchain and module map.

## Data sources

- Orbital elements: [Celestrak](https://celestrak.org/)
- Satellite and transmitter metadata: [SatNOGS DB](https://db.satnogs.org/),
  Libre Space Foundation, licensed CC BY-SA 4.0
- Satellite status and frequency information: [AMSAT](https://www.amsat.org/)
- Satellite frequency listings: JE9PEL

## License

STAMS is free software under the GNU General Public License, version 3 or later.
See [LICENSE](LICENSE).
