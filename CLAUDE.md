# STAMS

Satellite Tracking and Monitoring Station: predicts passes, points an az/el
rotator, keeps radios and SDR applications Doppler-tuned, runs passes
unattended, and ingests telemetry from external decoders.

## Toolchain

Python 3.14, managed with `uv`. Every dependency is pinned with `==`.

```sh
uv sync                    # install
uv run pytest -q           # tests (asyncio_mode=auto, warnings are errors)
uv run ruff check          # lint
uv run ruff format --check # format check
uv run ty check            # type check
uv run mutmut run          # mutation testing of catalog/omm.py and station/roles.py
uv build                   # wheel and sdist into dist/
uv run python scripts/lock_age.py --min-days 7  # fail if a locked release is under 7 days old
uv run python scripts/lock_age.py --fail-on-stale-constraints  # also fail on a droppable constraint pin
```

A transitive package that is too young is held back with an exact pin in `[tool.uv] constraint-dependencies` (none today).
`lock_age.py` always prints a pin whose release has passed the cooldown, so it can be
dropped; `--fail-on-stale-constraints` turns that report into a failure.
Zero warnings from every tool is the bar before committing. Git hooks run
through `prek` (`prek install`, config in `.pre-commit-config.yaml`).

The web UI uses Node 24 and pnpm (version pinned by `packageManager` in
`web/package.json`). Every dependency is exact, and `web/pnpm-workspace.yaml`
sets a seven-day release cooldown and blocks install scripts.

```sh
pnpm --dir web install                      # install
pnpm --dir web run dev                      # dev server proxying /api to 127.0.0.1:8730
pnpm --dir web run check                    # oxlint, oxfmt --check, tsc --noEmit, vitest run
pnpm --dir web run build                    # build into src/stams/web/dist/
pnpm --dir web audit --audit-level=moderate # dependency audit
```

## Layout

- `src/stams/` package (src layout, `uv_build` backend)
- `src/stams/catalog/` element-set models and OMM/TLE parsers (Alpha-5 catalog numbers)
- `src/stams/config.py` settings models, `stams.toml` load and atomic save, driver and device-reference validation, and `validate_decoders` for `[[decoders]]` names and drivers
- `src/stams/errors.py` `field_path`, `FieldError`, and `ConfigError`: the one field-path format behind every 422 body
- `src/stams/db.py` SQLite connection setup and schema, dropping an unused first-draft `telemetry` table on open
- `src/stams/catalog/store.py` SQLite persistence for elements, transponders, source status; writes serialized by one lock, and each source's records replaced wholesale
- `src/stams/catalog/catalog.py` merged `Satellite` view: JE9PEL callsign fill-in, operator overrides, search, and `configs` giving each configured satellite's settings by catalog number
- `src/stams/sources/base.py` source protocols, `SourceHalted`, `SourceUnavailable`, and the cached polite HTTP fetcher
- `src/stams/sources/registry.py` entry-point plugin discovery for the five plugin groups
- `src/stams/sources/celestrak.py` Celestrak OMM CSV element source, one download per group per two hours
- `src/stams/sources/satnogs.py` SatNOGS DB transmitter source and TLE element source, daily downloads
- `src/stams/sources/amsat.py` AMSAT bare-TLE element source with optional OMM JSON feed, daily downloads
- `src/stams/sources/je9pel.py` JE9PEL semicolon CSV transponder source with content-derived ids, weekly downloads
- `src/stams/sources/refresh.py` interval-driven source refresh loop with persisted halt status, and `statuses` adding each source's `interval_s` to the stored status; the loop stops when cancelled even if a fetch replaced the cancellation with an error
- `src/stams/station/roles.py` band-aware `select_devices` choosing uplink, downlink, followers, rotator, and `select_rotator` for a satellite
- `src/stams/station/frame.py` conversion between the antenna frame and a rotator's device frame using its calibration offsets
- `src/stams/station/supervisor.py` per-device connection lifecycle, serialized calls, backoff reconnect, and a `connection` number that changes on every connect
- `src/stams/station/station.py` `Station` holding all devices, role selection, the PTT policy guard, the manual rotator commands and readback in the antenna frame with their limit check, `rotator_for` a satellite, `assignment_for` giving each selected radio its roles and VFOs, and `replace_devices` restarting only changed devices
- `src/stams/drivers/radio.py` radio types and the `Radio` driver protocol, whose `set_recording` starts or stops an application's recorder and whose `recording` capability says which radios have one
- `src/stams/drivers/rotator.py` rotator types and the `Rotator` driver protocol, whose `park` returns the device-frame home or None when unreported
- `src/stams/drivers/health.py` device connection state and health snapshot
- `src/stams/drivers/errors.py` `CommandRejected`, raised for refused input, and its subclass `CommandUnsupported`, which the supervisor raises when a driver raises `NotImplementedError`; neither faults the device
- `src/stams/drivers/hamlib_client.py` line client for a Hamlib daemon: `request` in the `+` extended protocol and `request_lines` in the plain one, with `RPRT` code mapping
- `src/stams/drivers/gs232.py` `gs232` rotator driver for GS-232A/B serial controllers
- `src/stams/drivers/hamlib_rot.py` `hamlib_rot` rotator driver over that client
- `src/stams/drivers/hamlib_net.py` `hamlib_net` radio driver over that client, with `hamlib`, `sdrpp`, `gqrx`, and `sdroxide` profiles setting capabilities and commands; `hamlib` and `sdroxide` speak the extended protocol with VFO names per a plain `\chk_vfo` probe, `sdrpp` and `gqrx` the plain protocol with no probe, sending a bare `AOS` or `LOS` for `set_recording` (the other profiles have no recorder)
- `src/stams/drivers/civ.py` pure CI-V frame codec: BCD frequencies, `build_frame`, `parse_frames`, the sub-command table, and mode bytes
- `src/stams/drivers/icom_civ.py` `icom_civ` radio driver over CI-V with `ic9100`, `ic7410`, and `generic` models, IC-9100 satellite mode, the tone on the uplink band, a band select before every VFO command, and the reply matching that skips echoes and transceive frames
- `src/stams/drivers/sim_radio.py` in-memory simulated radio with a command log and `turn_dial`
- `src/stams/drivers/sim_rotator.py` simulated rotator slewing on an injectable clock, with `jam`
- `src/stams/telemetry/kiss.py` KISS codec: `encode` and the incremental `KissDecoder`, which keeps the whole command byte, drops a frame with an invalid escape and counts it in `dropped`, and forgets partial input on `reset`
- `src/stams/telemetry/base.py` `RawFrame` (decoder timestamp or receipt time, and the frame bytes) and the `TelemetrySource` protocol: `connect`, `close`, an uncapped cancellable `read` raising `ConnectionError` or `OSError` when the link ends, and cached `health`
- `src/stams/telemetry/kiss_tcp.py` `kiss_tcp` source over a decoder's KISS TCP port: a timestamp frame stamps the next data frame, the port nibble is ignored, other commands are skipped, and `connect` forgets partial input
- `src/stams/telemetry/store.py` `TelemetryStore` writing each received frame to the `telemetry` table with its pass and catalog number (both null outside a pass) and `recent` returning `TelemetryRecord`s newest first, optionally for one pass; the raw bytes are served as lowercase hex
- `src/stams/telemetry/sim.py` `sim` source emitting numbered frames on an injectable sleep and clock
- `src/stams/telemetry/supervisor.py` `DecoderSupervisor`: validates a decoder's settings, connects its source with backoff (`DEFAULT_BACKOFF_S`, read at construction), reads frames into a callback, faults, closes, and reconnects when a read fails with delays that restart only after a frame is read, keeps reading when the callback raises, and shows its frame count, plus what the source's `health()` reports such as dropped frames, as `last_value`
- `src/stams/telemetry/telemetry.py` `build_decoders`, `DecoderOut`, and `Telemetry`: owns the decoder supervisors, starts the enabled ones, `replace_decoders` restarting only changed ones, and `on_frame` filing each frame to the pass in an active track state (else no pass), storing it, and publishing `telemetry.frame`
- `src/stams/predict/observer.py` ground observer built from a configured location, and `LocationUnset`
- `src/stams/predict/propagate.py` skyfield propagation, look angles, and range rate (positive when receding)
- `src/stams/predict/passes.py` pass prediction (AOS, peak, LOS) and per-second look angles for one pass
- `src/stams/doppler/frames.py` pure frame arithmetic: `Passband` mapping between uplink and downlink in the satellite frame, Doppler scaling to and from radio frequencies, and `mode_for`
- `src/stams/doppler/engine.py` `DopplerController`: per-tick correction with calibration, retune thresholds, and dial-turn intent detection that ignores Doppler drift and lagging readbacks, returning a `TuneDecision`, and `reset_readback` forgetting a side's radio frequency after a reconnect
- `src/stams/doppler/radios.py` `RadioControl` over the selected uplink, primary downlink, and followers through their supervisors: `configure` and `tune` each trying every radio asked for before raising `RadioError`, which names every failed radio, plus `set_recording` over the recording-capable radios (an unsupported command is not a failure), modes, subtone, dial readback, and each radio's supervisor `connection` number; a radio missing from the station is a `RadioError` too
- `src/stams/tracker/__init__.py` rotator and radio tracking package
- `src/stams/tracker/path.py` `plan_path` choosing normal, overlap, or flip pointing for a pass
- `src/stams/tracker/watchdog.py` `MotionWindow` of timed readbacks, and `StallWatchdog` tripping on no progress or failed readbacks, with `arrived` within `stall_deg`
- `src/stams/tracker/park.py` `ParkSettle` verifying a park with an unreported home by motion: moved past `stall_min_motion_deg`, then still for 2 s, else unverified after `stall_seconds`
- `src/stams/tracker/rotor.py` `RotatorControl` applying calibration offsets, limit clamping, and the deadband; `park` making the driver's reported home the commanded position
- `src/stams/tracker/history.py` `PassHistory` recording each tracked pass, its transponder, devices by role (followers as `follower:<name>`), outcome, retune count, and stored telemetry frame count in the `passes` table, and `skip` recording a pass the scheduler did not run as `skipped`
- `src/stams/tracker/track.py` `Track`, one pass prepared for tracking, and `prepare_track` choosing its rotator and pointing plan, its transponder (named, else the default), and unless `with_radios=False` that transponder's `RadioControl` and `DopplerController` with calibration and retune threshold
- `src/stams/tracker/status.py` `TrackState`, the published `TrackStatus` model with transponder, radios, frequencies, calibration offsets, retune count, and tuning mode, `TrackBusy`, `TrackIdle`, and `TrackOrigin` (`manual` or `scheduler`, carried as `origin` on the status)
- `src/stams/tracker/snapshot.py` `snapshot` building a `TrackStatus` from the tracker's track, radio step, and readings
- `src/stams/tracker/radio_step.py` `RadioStep`: configures each of a pass's radios once (retrying only the ones that failed, and again after a radio's supervisor reconnects, when its side's readback is reset so the radio is retuned rather than followed), then each tick reads the dials, ticks the Doppler controller, and tunes the configured radios; a failing radio is logged, alerted once per pass, and rested for `radio_retry_seconds`, no radio failure stops a pass, `aos` and `los` start and stop the recorders once per pass (`los` only after `aos` sent), and tuning `off` sends no radio command, `aos` and `los` included
- `src/stams/tracker/tracker.py` `Tracker` state machine: arm, preposition, track, park or hold at LOS, abort on stall, with parking followed by readback until the rotator is home (or verified by motion, for a native park with an unreported home) and a `stop` while parking completing the pass as `park cut short: <reason>` rather than aborting it, with the radio step after the rotator step while prepositioning and tracking, its `aos` after entering TRACKING and its `los` when the track finishes; `set_dial` and `set_calibration` for the running track, `next_tick` waiting for a tick to complete, and `require_tuning` checking there is one to tune and its pass is not over; `tick` is the unit of work
- `src/stams/scheduler/schedule.py` `ScheduledPass`, `ScheduleStatus`, and the pure `resolve` deciding each predicted pass's status (`candidate`, `queued`, `forced`, `skipped`, `running`, `done`) and settling overlaps by force, priority, peak elevation, and AOS
- `src/stams/scheduler/scheduler.py` `Scheduler` loop: predicts passes when marked dirty by `invalidate` (publishing `schedule.updated` after the first prediction that succeeds, a retry included, even when the table is unchanged) or every half hour, each satellite on its own with a failed one keeping its previous passes and retried after `PREDICT_RETRY_SECONDS` (60 s), resolves the table, starts each due pass on the tracker as a `scheduler` track and only then records skipped passes in the history (a failed write is logged once and retried every `PREDICT_RETRY_SECONDS`), waiting for a manual track and preempting an automatic one only for a forced pass; `force` forces a pass or withdraws that, and `ScheduleRejected` and `PassNotInTable` refuse a force
- `src/stams/api/events.py` `EventHub` fanning service events out to subscriber queues and keeping the last 500 (never the lossy `track.tick` and `telemetry.frame`, which a full queue drops or evicts first) for `recent`
- `src/stams/api/app.py` `create_app(service)` FastAPI app under `/api/v1`: error mapping, lifespan, an OpenAPI document that lists a 422 only on routes with parameters or a body, and the single-page-app fallback serving the web build's files and answering `index.html` for any other non-`/api` GET or HEAD path, 404 for an unknown `/api` path with any method, and 405 with `Allow: GET, HEAD` for a write to a client route
- `src/stams/api/origin.py` `OriginGuard` middleware answering 403 to any request whose `Host` is not loopback, the bind host, or in `server.allowed_hosts` (any host when the bind is a wildcard with none listed), and to a state-changing request or WebSocket handshake whose `Origin` host and port differ from `Host`, or that has no `Origin` and `Sec-Fetch-Site: cross-site`
- `src/stams/api/deps.py` `get_service` dependency and device lookup returning 404
- `src/stams/api/schemas.py` `SatelliteOut`, `DeviceOut`, `ErrorOut` response models
- `src/stams/api/routes_catalog.py` satellite and pass routes, and `GET /passes/{norad_id}/path` sampling a pass's look angles
- `src/stams/api/routes_station.py` device CRUD, manual control, rotator position, PTT, and role routes, the selection route taking an optional `transponder` uuid
- `src/stams/api/routes_track.py` track start (with an optional transponder), stop, status, dial, calibration, and preposition routes, and pass history
- `src/stams/api/routes_schedule.py` `GET /schedule` listing the scheduler's table (409 naming `location` while unset) and `POST /schedule/force` forcing or unforcing a pass (409 naming `location` while unset, 404 for no such pass, 409 when rejected)
- `src/stams/api/routes_sources.py` source status, refresh, clear, and driver, source, and decoder schema routes
- `src/stams/api/routes_telemetry.py` `GET /telemetry` (`limit` 1 to 500, optional `pass_id`, newest first), `GET /decoders`, and `POST /decoders/{name}/test` (404 for an unknown name)
- `src/stams/api/routes_settings.py` settings get and patch routes
- `src/stams/api/routes_events.py` `WS /events` stream with ping and pong, and `GET /events/recent` returning the kept events oldest first
- `src/stams/settings_watch.py` settings-file stamps (mtime, size, SHA-256) used to detect external edits, taken from the written bytes after a save
- `src/stams/service.py` `Service` composition root: settings, database, catalog, sources, station, observer, the tracker and pass history on their own database connection, `start_track` with an optional transponder (`TransponderNotFound` when the satellite lacks it) and `preempt`, which stops a running scheduler-started track as `preempted by operator` and never cuts a manual one, `set_dial`, `set_calibration` saving the offsets as the running transponder's override and applying them live (both reply with the status after the next tick, bounded by two tick periods), `stop_track`, `preposition`, `track_status`, and `pass_path` sampling a pass, `update_settings` and `modify_settings`, the settings-file watcher, selective apply of changed sections (a running track is stopped when its rotator or one of its radios is replaced; a `location`, `satellites`, or `scheduler` change marks the scheduler's predictions dirty, as does a catalog update), `passes`, `telemetry` (the decoders, their `decoder.health` events, `decoders`, `retest_decoder`, and `telemetry_frames`) started after the scheduler and stopped before it, the `decoders` section applied by restarting only changed decoders, and the `scheduler` started after the tracker and stopped before it, with `schedule` returning its table and `force_pass` forcing a pass or withdrawing that
- `src/stams/cli/client.py` `ApiClient` sync HTTP client and `ApiError`
- `src/stams/cli/main.py` `stams` typer app: `serve`, `demo`, and HTTP client subcommands, `track`, `dial`, `cal`, `stop`, `status` (with the track's origin), `history`, `schedule` with `force` and `unforce`, `telemetry` (hex preview of each frame), `decoders` with `list` and `test`, and `auto on|off` among them
- `src/stams/cli/server.py` bind parsing, loopback warning, uvicorn launch, and demo settings and seeding
- `src/stams/demo_elements.csv` packaged Celestrak element sets that `stams demo` loads
- `src/stams/demo_transponders.json` packaged hand-written transponder records that `stams demo` loads
- `web/` React web UI built by Vite: `src/api` the HTTP and event-stream client, `src/store.tsx` the shared live state (`useStation` for the station, `useTrack` for the track status that changes on every tick, `useFrames` for the live telemetry frames, `useSchedule` for the scheduler's table, fetched once per `schedule.updated` event and after a reconnect, with `next` the first queued or forced pass whose AOS is ahead, and a `reconnects` counter that keys refetches after the event stream reconnects), `src/hooks` data hooks, `src/lib` shared helpers (`cn` in `utils.ts`), `src/components` app components grouped by page (the Station page's decoders table and dialog, the Log page's frames per pass), `src/pages` one module per page, `src/test` test helpers, and `src/components/ui` generated shadcn components, exempt from lint, format, and the function limits; `@/` is the alias for `web/src`
- `src/stams/web/dist/` web build output: ignored by git, packed into the wheel
- `scripts/lock_age.py` stdlib-only check that every `uv.lock` release is older than the cooldown, and report constraint pins that have aged past it
- `tests/api/test_web_smoke.py` fetches the real built UI through the app; skipped unless `src/stams/web/dist/index.html` exists (CI builds it first)
- `tests/` tests, mirroring the package structure; `tests/conftest.py` installs a session-wide guard that makes any socket connect to a non-loopback address raise `RuntimeError`, so tests must use `MockTransport` or `respx`, never the network
- `ruff.toml` lint rules: complexity <= 8, <= 5 positional args, 100-char
  lines, absolute imports only, Google-style docstrings
- `.github/workflows/ci.yml` CI: lock age, lint, types, Node and pnpm setup, `pnpm audit`, the web check and build, tests, `uv build`, a wheel-contents check for the web build, pinned pip-audit, systemd unit verification, and `prek run --all-files`; actions are pinned to full commit SHAs
- `deploy/stams.service` systemd unit running `stams serve --data-dir /var/lib/stams` as the `stams` user
- `docs/configuration.md` every `stams.toml` setting and its default
- `docs/data-sources.md` source URLs, intervals, cache files, attribution, and halt handling
- `docs/hardware-checklist.md` bench procedures for a G-5500 with a GS-232B and an IC-9100 over CI-V
- `docs/drivers.md` driver contract for plugin authors, telemetry sources included: entry points, timeouts, error classes, testing

## Plugins

Drivers and sources load through entry points declared in `pyproject.toml`. The
groups are `stams.radios`, `stams.rotators`, `stams.element_sources`,
`stams.transponder_sources`, and `stams.telemetry_sources`. The built-in plugins are `sim` for radios, rotators, and telemetry sources,
`hamlib_net` and `icom_civ` for radios, `hamlib_rot` and `gs232` for rotators,
`kiss_tcp` for telemetry sources, and `amsat`, `celestrak`, `satnogs_tle` for elements and `je9pel`,
`satnogs_transmitters` for transponders.

## Documentation rule

Docs, docstrings, and comments describe STAMS on its own terms. Never name
other satellite tracking, rotator, or radio control software, and never refer
to prior versions or earlier projects.
