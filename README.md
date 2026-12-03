# STAMS

Satellite Tracking and Monitoring Station. STAMS runs an amateur radio
satellite ground station: it predicts passes, points an azimuth/elevation
rotator, keeps radios and SDR applications Doppler-tuned, runs passes
unattended, and ingests telemetry from external decoders.

## What it does

- Predicts satellite passes for your location from up-to-date orbital elements.
- Points an az/el rotator along the predicted track during a pass.
- Keeps radios and SDR applications Doppler-corrected on uplink and downlink.
- Runs scheduled passes unattended.
- Ingests telemetry frames from external decoders.

## Supported hardware

- Icom radios over CI-V
- Hamlib-compatible rigs and rotators
- Rotators with a GS-232 interface
- SDR applications that accept rigctl-style tuning commands

## Quick start

Requires Python 3.14 and [uv](https://docs.astral.sh/uv/).

```sh
uv sync
uv run pytest -q
```

## Running

```sh
uv run stams demo      # simulated radios and rotator, bundled elements, no network
uv run stams serve     # run against your own data directory and stams.toml
uv run stams passes    # upcoming passes from a running server
```

`stams demo` uses a small set of Celestrak element sets bundled with the package,
so its passes drift out of date; elements older than 30 days are marked stale.
Run `stams --help` for the satellite, source, device, rotator, and radio commands.
STAMS has no authentication, so it listens on `127.0.0.1` unless you pass `--bind`.

## Data sources

- Orbital elements: [Celestrak](https://celestrak.org/)
- Satellite and transmitter metadata: [SatNOGS DB](https://db.satnogs.org/),
  Libre Space Foundation, licensed CC BY-SA 4.0
- Satellite status and frequency information: [AMSAT](https://www.amsat.org/)
- Satellite frequency listings: JE9PEL
