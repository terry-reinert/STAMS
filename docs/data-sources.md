# Data sources

STAMS downloads orbital elements and transponder data from public services. Every
download goes through one fetcher that identifies itself with a `User-Agent`
header, keeps a copy on disk, and stops at the first sign of trouble.

## Sources

| Source | Provides | URL | Interval | Cache files in `<data_dir>/cache/` |
| --- | --- | --- | --- | --- |
| `celestrak` | Element sets, OMM CSV | `https://celestrak.org/NORAD/elements/gp.php?GROUP=<group>&FORMAT=CSV` | 2 hours per group | `celestrak-<group>.txt` for each group |
| `satnogs_tle` | Element sets | `https://db.satnogs.org/api/tle/?format=json` | 24 hours | `satnogs-tle.txt` |
| `satnogs_transmitters` | Transponders | `https://db.satnogs.org/api/transmitters/?format=json&service=Amateur` | 24 hours | `satnogs-transmitters.txt` |
| `amsat` | Element sets, bare TLE bulletin | `https://www.amsat.org/tle/current/nasabare.txt` | 24 hours | `amsat-tle.txt`, and `amsat-omm.txt` when `omm_url` is set |
| `je9pel` | Transponders, and callsigns for transponders other sources report | `https://www.ne.jp/asahi/hamradio/je9pel/satslist.csv` | 7 days | `je9pel.txt` |

The URLs are the defaults; each can be changed in the source's `settings` table
(see [configuration.md](configuration.md)). Celestrak downloads the groups
`amateur`, `cubesat`, `satnogs`, and `stations` by default. Group names may contain
only letters, digits, `-` and `_`; other names are rejected when settings load.

### Celestrak change check

Before downloading a group whose cache file has passed the two-hour interval, STAMS
reads Celestrak's file index at `/SpaceData/jsonDir.php` on the same host as
`base_url`. If the index lists the group's file as modified no later than the cache
file's own timestamp, STAMS keeps the cached copy, marks it fresh, and skips the
download. The index is fetched at most once per refresh and cached as
`celestrak-index.txt` for the same two hours.

The check only saves a download. If the index cannot be reached or read, STAMS logs a
warning and downloads the group as usual. A non-200 response from the index still
halts the source, like any other request.

STAMS reads the index as a JSON list of objects with `name` (`<group>.csv`) and
`lastmod` (an ISO 8601 time, UTC when no zone is given). This layout is an
assumption, not taken from Celestrak documentation. If the real index differs, the
warning above appears and every stale group is downloaded.

STAMS caches the raw text of each response, exactly as received, in the file named
above. A cache file younger than the source's interval is used instead of a new
request, so restarting the server does not trigger a download. The database holds
the parsed records.

JE9PEL data does not create satellites. A JE9PEL transponder whose downlink center
is within 5 kHz of a transponder from another source fills in that transponder's
missing callsign and is then dropped. A JE9PEL transponder with no such match is
kept as a transponder of its own. Operator overrides in `stams.toml` take precedence
over every source.

Each successful download replaces that source's transponders: a transponder the
source no longer lists is removed from the database. A download that yields no
records at all replaces nothing: the stored records stay, the status message starts
with `empty:` (and says how many records were skipped, if any), and the source is
retried at its next interval without halting. A response whose body is empty or only
whitespace is treated the same way as an unreachable server: it is never cached, and
the status message starts with `unavailable:`. A SatNOGS response that is not a JSON
list is likewise not cached. A cache file dated in the future is treated as stale.
JE9PEL lines carry no
identifier, so STAMS builds one from the catalog number, the low edges of the uplink
and downlink, and the mode. It stays the same when lines are added or removed, so an
override keyed by it keeps its target.

## Politeness

Celestrak asks that each group be fetched no more than once every two hours, and
STAMS enforces that interval per group. Deleting cache files defeats it, so leave them in place.
SatNOGS and AMSAT are fetched once a day, and JE9PEL once a week. A manual
`stams sources refresh NAME` skips the wait for the next scheduled run, but a cache
file younger than the interval is still used instead of a new request.

## Halted sources

A source halts when a request returns any HTTP status other than 200. A halted
source makes no further requests. Its status shows `halted`, with the URL and status
code in the error message, and the last good records stay in the database.

A request that never reaches the server, such as a DNS failure, refused connection,
or timeout, does not halt the source. The status message starts with `unavailable:`,
the error is recorded, and the source is retried at its next interval. A station that
boots before its network is up recovers on its own.

Other failures, such as a response that cannot be parsed, are recorded in the
source's status and retried at the next interval. Individual records that cannot be
parsed are skipped and counted in the status message. This covers JE9PEL rows with a
non-numeric or infinite frequency and SatNOGS element records whose three lines do not
parse on their own; each SatNOGS record is parsed separately, so one bad record never
affects its neighbours.

A halt is meant to make a person look at the problem before the service sends more
traffic, for example after a rate-limit response. Check the error, then clear the
halt so the source runs at the next refresh pass:

```sh
stams sources status
stams sources clear celestrak
```

The same operations are `GET /api/v1/sources` and
`POST /api/v1/sources/{name}/clear`. Clearing a halt does not bypass the cache, so
a source whose cache file is still fresh does not contact the server again.

## Attribution and licenses

- **Celestrak** element sets are from [Celestrak](https://celestrak.org/).
- **SatNOGS DB** satellite and transmitter data comes from
  [SatNOGS DB](https://db.satnogs.org/), operated by the Libre Space Foundation, and
  is licensed under [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/).
  Material you share that is derived from it must credit SatNOGS DB and keep the same
  license.
- **AMSAT** element sets are from [AMSAT](https://www.amsat.org/).
- **JE9PEL** frequency listings are compiled and published by JE9PEL. STAMS
  downloads them for your own use and does not redistribute them.
