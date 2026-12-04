# Writing a driver

Radios and rotators are plugins. A driver is a class that implements the `Radio`
protocol (`src/stams/drivers/radio.py`) or the `Rotator` protocol
(`src/stams/drivers/rotator.py`). `SimRadio` and `SimRotator` are the reference
implementations: when this page and a simulator disagree, fix the page.

## Built-in drivers

### `hamlib_rot`

Drives an az/el rotator through a Hamlib `rotctld` daemon over TCP, using the `+`
extended protocol. The daemon owns the serial port and the rotator model.

`connect()` opens the socket and issues one `p` (get position) to verify the link, so a
daemon that is up but cannot reach the rotator fails at connect time. Requests are
`+P <az> <el>` (one decimal), `+p`, `+S`, and `+K`. A target outside the configured
limits raises `CommandRejected` before anything is written. After each position
readback the health `last_value` reads `az=<A> el=<E>`.

| Setting | Default | Meaning |
| --- | --- | --- |
| `host` | `127.0.0.1` | Host running `rotctld` |
| `port` | `4533` | `rotctld` TCP port |
| `timeout_s` | `2.0` | Timeout for each connect, read, and write |
| `az_min_deg` | `0` | Lowest azimuth accepted |
| `az_max_deg` | `450` | Highest azimuth accepted |
| `el_min_deg` | `0` | Lowest elevation accepted |
| `el_max_deg` | `180` | Highest elevation accepted |
| `home_az_deg` | `0` | Azimuth of the home `park()` moves to, from `az_min_deg` to `az_max_deg` |
| `home_el_deg` | `0` | Elevation of the home `park()` moves to, from `el_min_deg` to `el_max_deg` |
| `park_to_home` | `false` | Whether `park()` skips `+K` and always moves to `home_az_deg` and `home_el_deg` |

`park()` sends `+K`. Some Hamlib backends, the GS-232 ones among them, have no park
function and answer `RPRT -11` or `RPRT -4`. The driver then sends `+P` to
`home_az_deg` and `home_el_deg` instead, so capabilities report `has_park` true and
parking works by one path or the other. The home position is in the device frame,
sent without calibration offsets. A home outside the limits fails validation when
the device is configured, at startup or when settings change, with a field error on the
home setting. `park()` returns the home after the fallback and None after `+K`, whose
home the daemon does not report, so a park by `+K` is verified by motion only and cannot
tell a rotator already at home from a jammed one. A park that falls back to the
configured home is followed to it, which is preferred. With `park_to_home` set,
`park()` sends `+P` to the home without trying `+K` and returns the home.

Set the four limit settings to match the rotator and the daemon's model. The tracker
plans each pass from them: it chooses an overlap path past north from `az_max_deg` and
a flip over the top from `el_max_deg`. Limits wider than the rotator really allows make
the tracker plan a path the daemon or the rotator refuses mid-pass, which aborts the
pass. Limits narrower than the rotator allows only lose overlap or flip passes.

The daemon ends each reply with `RPRT <code>`. A non-zero code maps as follows, for
this driver and for `hamlib_net`.

| `RPRT` code | Raised | Effect on the device |
| --- | --- | --- |
| `-4`, `-11` | `NotImplementedError` | Reported as not supported; stays connected |
| `-5`, `-6`, `-8`, `-13`, `-14` | `OSError` | Link fault; faulted and reconnected |
| any other | `CommandRejected` | Command refused; stays connected |

The peer closing the connection before `RPRT` raises `ConnectionError`, and a read that
exceeds `timeout_s` raises `TimeoutError`. Both are link faults.

### `hamlib_net`

Drives a radio through a Hamlib `rigctld` daemon, or an SDR application that answers
the same text protocol, over TCP. `profile` names the program on the other end and
sets which protocol and commands are sent.

| Setting | Default | Meaning |
| --- | --- | --- |
| `host` | `127.0.0.1` | Host running the daemon or the application |
| `port` | unset | TCP port; unset means `7356` for `gqrx` and `4532` otherwise |
| `timeout_s` | `2.0` | Timeout for each connect and each request |
| `profile` | `hamlib` | `hamlib`, `sdrpp`, `gqrx`, or `sdroxide` |
| `full_duplex` | `false` | Whether the radio transmits and receives at once |
| `coverage_mhz` | `[[0.1, 6000]]` | Tunable `[low, high]` ranges in MHz |

| Profile | Program | Protocol | Roles | PTT | Satellite mode | Subtone | Recording | VFO names | Modes |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `hamlib` | `rigctld` | extended (`+`) | uplink, downlink | `T` | `U SATMODE` | `C` | no | per `\chk_vfo` | all |
| `sdrpp` | SDR++ | plain | downlink | no | no | no | `AOS`, `LOS` | never | FM, AM, USB, LSB, CW |
| `gqrx` | GQRX | plain | downlink | no | no | no | `AOS`, `LOS` | never | FM, AM, USB, LSB, CW |
| `sdroxide` | SDRoxide | extended (`+`) | uplink, downlink | `T` | no | no | no | per `\chk_vfo` | all |

Capabilities follow the profile: `coverage` lists the `coverage_mhz` ranges for each
role in the table, so role selection never gives an `sdrpp` or `gqrx` device the
uplink. A missing PTT, subtone, or recording command raises `NotImplementedError`, and a mode the
profile does not list raises `CommandRejected` before anything is written.

#### Connect

The `hamlib` and `sdroxide` profiles send one plain `\chk_vfo` line, never `+\chk_vfo`,
because the daemon ends that reply without `RPRT` in either protocol. The reply is one
line: a bare `0` or `1`, `CHKVFO 1`, or `ChkVFO: 1`; the last word is read. `1` means
the daemon expects a VFO name in every command. A refusal of any `RPRT` code that is
not a link error counts as `0`. A link error, a timeout, a closed connection, or a
line that does not end in `0` or `1` fails `connect()`. The `sdrpp` and `gqrx`
profiles send nothing at connect. With the `sdroxide` profile, `connect()` also logs a
warning: turn off the application's own satellite tracking lock, or it retunes
against STAMS.

#### Extended profiles: `hamlib` and `sdroxide`

Every request after the probe is sent as `+<command>`, and its reply is `Key: value`
lines ending in `RPRT <code>`.

| Call | Wire command | Reply read |
| --- | --- | --- |
| `set_frequency` | `+F [vfo] <hz>` | `RPRT` only |
| `get_frequency` | `+f [vfo]` | `Frequency` |
| `set_mode` | `+M [vfo] <mode> <passband>` | `RPRT` only |
| `get_mode` | `+m [vfo]` | `Mode` name |
| `set_ptt` | `+T [vfo] 0` or `+T [vfo] 1` | `RPRT` only |
| `set_subtone` | `+C [vfo] <tenths of Hz>`, such as `+C 670` for 67.0 Hz; `+C 0` clears it | `RPRT` only |
| `configure` | `+U [vfo] SATMODE 1` when the radio holds both roles, `+U [vfo] SATMODE 0` for one | `RPRT` only |

`[vfo]` is present only when `\chk_vfo` answered `1`. It is `Main`, `Sub`, `VFOA`,
`VFOB`, or `currVFO` for the `main`, `sub`, `a`, `b`, and `current` VFOs; PTT and
satellite mode use `currVFO`. Without VFO names, a request for a named VFO is preceded
by `+V Main`, `+V Sub`, `+V VFOA`, or `+V VFOB`, and `current` sends nothing extra.
Every request on `sub` is then followed by `+V Main`, even when it is refused, so the
radio's dial keeps tuning Main between commands. `configure` ignores a satellite mode
command answered as unsupported.

The subtone goes on the uplink VFO from the last `configure`: `sub` when the radio
holds both roles, else the VFO of its uplink role, and `current` before any
`configure`. With both roles and no VFO names, a 67.0 Hz tone is
`+V Sub`, `+C 670`, `+V Main`; with VFO names it is `+C Sub 670`.

#### Receiver profiles: `sdrpp` and `gqrx`

These programs do not accept the `+` prefix, so every request is a plain line. A reply
that starts with `RPRT <code>` is that one line; a value reply is bare lines with no
`RPRT`. They have one VFO, accept any VFO, and never send a VFO name or `V`.

| Call | Wire command | Reply |
| --- | --- | --- |
| `set_frequency` | `F <hz>` | 1 line, `RPRT 0` |
| `get_frequency` | `f` | 1 line, the frequency in Hz |
| `set_mode` | `M <mode> <passband>`, exactly three words | 1 line, `RPRT 0` |
| `get_mode` | `m` | 2 lines, the mode then the passband |
| `set_recording(True)` | `AOS` | 1 line, `RPRT 0` |
| `set_recording(False)` | `LOS` | 1 line, `RPRT 0` |

`AOS` and `LOS` start and stop the application's own recorder. The `hamlib` and
`sdroxide` profiles do not understand them, so their `set_recording` raises
`NotImplementedError` and sends nothing.

Any non-zero `RPRT`, positive codes included, raises `CommandRejected` unless it is a
link error code. A value line where `RPRT` was expected is a link fault.

#### Modes, coverage, and health

Modes go out as `USB`, `LSB`, `CW`, `CWR`, `FM`, `AM`, and `PKTUSB` for data, with
passbands of 2400 Hz for SSB, 500 Hz for CW, 15000 Hz for FM, 6000 Hz for AM, and
3000 Hz for data. Reported modes map back through the same names, with `PKTUSB`,
`PKTLSB`, and `PKTFM` all read as data. A mode name the profile does not know raises
`CommandRejected`, and a reply with no frequency or mode is a link fault.

The `sdrpp` and `gqrx` profiles also read the receiver's own modes. `get_mode` returns
the nearest STAMS mode, or `None` when there is none:

| Profile | Reported mode | `get_mode` |
| --- | --- | --- |
| `sdrpp` | `WFM` | `fm` |
| `sdrpp` | `DSB`, `RAW` | `None` |
| `gqrx` | `WFM`, `WFM_ST` | `fm` |
| `gqrx` | `AMS` | `am` |
| `gqrx` | `CWL` | `cwr` |
| `gqrx` | `CWU` | `cw` |
| `gqrx` | `RAW` | `None` |

A frequency outside `coverage_mhz` raises `CommandRejected` before anything is
written. After each frequency set or readback, the health `last_value` reads
`main=<hz>`, followed by `sub=<hz>` once the sub VFO has been tuned or read. A
`current` VFO reading is filed under the VFO last selected with `V`, or under `main`
before any selection; the receiver profiles always report `main`.

`RPRT` codes, a closed connection, and timeouts map to errors as for `hamlib_rot`.

### `gs232`

Drives a Yaesu GS-232A or GS-232B rotator controller, such as the one on a G-5500,
over a serial port. The link is 8N1 at `baudrate`. Commands end with `\r`, and the
driver waits 50 ms after every write before it does anything else.

`connect()` opens the port and issues one `C2` (read position) to confirm the
controller answers, so a wrong port or baud rate fails at connect time. A missing port
raises `OSError`, and a silent controller raises `TimeoutError`.

| Command | Wire bytes | Reply handling |
| --- | --- | --- |
| Move | `W<az> <el>\r`, each three digits, for example `W123 045\r` | Waits up to `timeout_s` for one reply. Silence or a bare `\r` is success. A reply containing `?` raises `CommandRejected`. |
| Read position | `C2\r` | Reads through `\n`. A reply that does not parse raises `OSError`. |
| Stop | `S\r` | No reply is read. |

A controller that stays silent after `W` costs `timeout_s` on every move, because the
driver waits that long for a reply that never comes. While tracking, that wait is part
of each tick, so the effective tick rate falls below `tick_rate_hz` when `timeout_s` is
longer than the tick interval. Keep `timeout_s` short for such a controller.

Each command first drains pending input for up to 5 ms (`DRAIN_TIMEOUT_S`), so a late
reply to the previous command cannot be misread as the next answer, at the cost of 5 ms
per command.

Targets are rounded to whole degrees first and then checked against the limits. A
target outside them raises `CommandRejected` before anything is written. After each
position readback the health `last_value` reads `az=<A> el=<E>`.

The variants differ only in the `C2` reply. A GS-232B answers `AZ=123 EL=045\r\n`. A
GS-232A answers `+0123+0045\r\n`. Set `variant` to match the controller; a mismatch
shows up as an unparseable reply at connect time.

The controller has no park command, so `park()` moves to `home_az_deg` and
`home_el_deg` and capabilities report `has_park` false.

| Setting | Default | Meaning |
| --- | --- | --- |
| `port` | required | Serial device path, or a serialx URL such as `socket://host:port` |
| `baudrate` | `9600` | Serial speed |
| `variant` | `B` | `A` or `B`, the controller's reply format |
| `timeout_s` | `0.4` | Timeout for each read |
| `az_max_deg` | `450` | `360`, or `450` when overlap is enabled on the controller |
| `el_max_deg` | `180` | `90`, or `180` for a mount that flips over |
| `home_az_deg` | `0` | Azimuth `park()` moves to, from 0 to `az_max_deg` |
| `home_el_deg` | `0` | Elevation `park()` moves to, from 0 to `el_max_deg` |

The home position is in the device frame, sent without calibration offsets. A home
outside the limits fails validation when the device is configured, at startup or when
settings change, with a field error on the home setting.

Use a stable port path such as `/dev/serial/by-id/usb-...` rather than `/dev/ttyUSB0`.
USB serial adapters are numbered in the order they are found, so a `ttyUSB` number can
change after a reboot or a replug and point the driver at another device. The
`by-id` path names the adapter itself.

The `az_max_deg` and `el_max_deg` settings must match the controller and the mount, for
the same reason as for `hamlib_rot`: the tracker chooses overlap and flip paths from
them, and a path beyond what the controller accepts is refused mid-pass.

See `docs/hardware-checklist.md` for the bench procedure on a G-5500 with a GS-232B.

### `icom_civ`

Drives an Icom transceiver over CI-V on a serial port, through serialx. The link is 8N1
at `baudrate`. The codec in `src/stams/drivers/civ.py` builds and parses the frames;
the driver in `src/stams/drivers/icom_civ.py` sends them.

| Setting | Default | Meaning |
| --- | --- | --- |
| `port` | required | Serial device path, or a serialx URL such as `socket://host:port` |
| `baudrate` | `19200` | Serial speed; must match the radio's CI-V baud rate |
| `model` | `ic9100` | `ic9100`, `ic7410`, or `generic` |
| `address` | unset | The radio's CI-V address, `0x01` to `0xDF`; unset means the model's default |
| `timeout_s` | `0.5` | Time allowed for each reply |
| `filter` | `1` | IF filter, `1` to `3`, sent with every mode change |

| Model | Default address | Coverage, both roles | Full duplex | Satellite mode | VFOs | Data flag |
| --- | --- | --- | --- | --- | --- | --- |
| `ic9100` | `0x7C` | 1.8 to 54, 144 to 148, 430 to 450 MHz | yes | `16 5A` | MAIN `07 D0`, SUB `07 D1` | `1A 06` |
| `ic7410` | `0x80` | 1.8 to 54 MHz | no | no | A `07 00`, B `07 01` | `1A 06` |
| `generic` | `0x7C` | 0.1 to 60 MHz | no | no | A `07 00`, B `07 01` | no |

Every model has PTT and frequency readback. `ic9100` and `ic7410` have subtone and offer
every mode. `generic` has no subtone, since an unknown radio may refuse the tone
commands, so `set_subtone` raises `NotImplementedError` there. It offers every mode
except data, which it has no flag for, and raises `CommandRejected` for data before
anything is written. Operators narrow coverage with the device's `coverage` setting, as
for any driver. A frequency outside coverage raises `CommandRejected` before anything is
written.

On `ic9100`, the `a`, `b`, and `current` VFOs all resolve to MAIN. On `ic7410` and
`generic`, `main` and `current` resolve to A and `sub` to B.

A frame is `FE FE <to> <from> <cmd> [sub] [data] FD`. STAMS sends from the controller
address `E0`. Commands `07`, `16`, `1A`, `1B`, and `1C` carry a sub-command byte. The
others, `03`, `04`, `05`, `06`, and `19` among them, do not. Frequencies are five BCD
bytes, two digits per byte, least significant byte first: 145.800 MHz is
`00 00 80 45 01`.

| Call | Frames sent |
| --- | --- |
| `connect` | `19 00` (read ID); the reply's data must be `00 <address>` |
| `set_frequency` | `07 <vfo>`, then `05` with five BCD bytes |
| `get_frequency` | `07 <vfo>`, then `03`, reading five BCD bytes |
| `set_mode` | `07 <vfo>`, then `06 <mode> <filter>`, then `1A 06 01` for data or `1A 06 00` otherwise on models with the data flag |
| `get_mode` | `07 <vfo>`, then `04`, reading the mode byte |
| `set_ptt` | `1C 00 01` or `1C 00 00` |
| `set_subtone` | On the uplink band: `1B 00` with three BCD bytes of tenths of a hertz, big-endian (67.0 Hz is `00 06 70`), then `16 42 01`; `None` sends `16 42 00` |
| `configure` | `16 5A 01` when the radio holds both roles, `16 5A 00` for one, on `ic9100`; nothing on `ic7410` and `generic` |

Every command on a VFO sends its `07 <vfo>` first, even when that VFO is already
selected, so a band chosen at the front panel during a pass never redirects a write.
Every command on SUB is followed by `07 D0`, so MAIN stays selected and the radio's dial
tunes MAIN between commands.

The uplink band for `set_subtone` comes from the last `configure` call: SUB when the
radio holds both roles, else the VFO of its one role, and the current VFO before any
`configure`. With both roles on an IC-9100, a 67.0 Hz tone is
`07 D1; 1B 00 00 06 70; 16 42 01; 07 D0`, so the tone is set on the transmit band.

Mode bytes are `00` LSB, `01` USB, `02` AM, `03` CW, `05` FM, and `07` CW-R; data is USB
with the data flag on.

A pass in satellite mode on an IC-9100, downlink on MAIN and uplink on SUB, follows this
sequence:

```text
16 5A 01; 07 D0; 05 down; 06 mode; 07 D1; 05 up; 06 mode; 07 D0
```

On the wire every `05` and `06` is preceded by its own `07` select, each `06` is
followed by `1A 06 00`, and each SUB command by `07 D0`.

After each write the driver reads frames until one arrives from the
radio's address to `E0` within `timeout_s`. `FB` is success and `FA` raises
`CommandRejected`. A frame echoing the request, as some adapters return what the
controller wrote, is skipped. So is a frame to any other address, such as a transceive
broadcast to `00`, logged at debug, and a frame from the radio answering a different
command. A frame holding the collision byte `FC` is dropped. No reply within
`timeout_s` raises `TimeoutError`. As for `gs232`, pending input is drained for up to
5 ms before each command.

`connect()` fails with `OSError` naming both addresses when the ID reply carries
another address, and with `TimeoutError` when the radio does not answer.

Notes:

- `set_subtone(hz)` switches the tone encoder on with `16 42 01` after setting the
  frequency, and `set_subtone(None)` switches it off with `16 42 00`, leaving the tone
  frequency as it was. Tones outside 67.0 to 254.1 Hz raise `CommandRejected`.
- `get_mode` does not read the `1A 06` data flag, so a data mode reads back as USB. A
  mode STAMS has no name for, such as RTTY or DV, raises `CommandRejected`, so the
  device stays connected instead of faulting.
- On `ic9100`, the driver warns once per connection when SUB reads back more than
  1 kHz away from the last frequency STAMS set on SUB. The radio's own MAIN/SUB
  tracking is then probably on, and it must be turned off.
- `health()` `last_value` reads `main=<hz> sub=<hz>` on `ic9100` and `a=<hz> b=<hz>`
  on the other models, listing each VFO once it has been set or read.

See `docs/hardware-checklist.md` for the IC-9100 bench procedure.

## Registering a driver

Declare an entry point in your package's `pyproject.toml`. The entry-point name is
the value users put in `driver = "..."` in `stams.toml`.

```toml
[project.entry-points."stams.radios"]
my_radio = "my_package.radio:MyRadio"

[project.entry-points."stams.rotators"]
my_rotator = "my_package.rotator:MyRotator"
```

Install the package into the same environment as STAMS and restart the service. A plugin that fails to import stops start-up with an error
naming the plugin and its group, and the original error is chained.
STAMS also loads source plugins from `stams.element_sources`,
`stams.transponder_sources`, and `stams.telemetry_sources`. Telemetry sources are
covered under [Telemetry sources](#telemetry-sources); the other two are not covered here.
A source plugin name must be registered in only one of `stams.element_sources` and
`stams.transponder_sources`. A `[[sources]]` entry whose name appears in both is refused
at start and on a settings update, with an error naming the plugin and both groups.

A device's `roles` choose the registry its driver is looked up in. A device with the
`rotator` role uses `stams.rotators`. Any other device, including one with no roles,
uses `stams.radios`. A device cannot combine the rotator role with an uplink or
downlink role.

## The contract

1. **No I/O in `__init__`.** The constructor stores validated settings and builds
   in-memory state, nothing more. Settings validation builds a throwaway `Station`,
   which constructs every driver, so a constructor that opens a port or socket runs
   whenever a user edits settings. `connect()` opens the link.
2. **Every network or serial operation has a timeout.** `DeviceSupervisor.stop()`
   waits for an in-flight call and does not cancel it. A read with no timeout can
   hang shutdown. Apply the timeout to connect, read, write, and close.
3. **Refusals and faults are different errors.**
   - Raise `stams.drivers.errors.CommandRejected` when the device refuses the input:
     frequency out of coverage, unsupported mode, position out of range.
   - Raise `NotImplementedError` for an optional capability the device lacks, such
     as `set_subtone` on a radio without CTCSS. The supervisor turns it into a
     `CommandUnsupported` (a `CommandRejected`) reading `<name>: not supported`.
   - Let I/O errors propagate (`OSError`, `TimeoutError`) for link faults. Do not
     catch them to return a default.
   - `set_recording(on)` starts or stops the application's own recorder at AOS and LOS.
     `capabilities.recording` defaults to false, so a radio without a recorder leaves it
     out. A radio with it false raises `NotImplementedError`; STAMS
     only calls radios whose capability is true, and treats a `CommandUnsupported`
     refusal as no recorder rather than a failure.
   - A radio's `configure` never raises `NotImplementedError`. It does what the radio
     supports, such as switching satellite mode, and skips the rest: a radio without
     satellite mode sends nothing. A refusal or link fault from `configure` keeps
     STAMS from tuning that radio until a retry succeeds.
   - `get_mode` returns `None` when the radio reports a mode STAMS has no name for.
     Raise `CommandRejected` only for a mode name the driver does not recognise at all.
   - List in `capabilities.modes` only the modes `set_mode` accepts. STAMS sends a pass's
     mode only when the radio lists it; otherwise it logs a warning, leaves the mode as
     it is, and tunes the radio anyway.
4. **`health()` is synchronous and returns cached state.** Update the cached
   `DeviceHealth` as `connect()`, `close()`, and calls succeed or fail. `health()`
   never touches the link. The API and UI report the supervisor's connection state,
   not `driver.health()`.
5. **`capabilities` may depend on settings.** Build it in `__init__` from the
   settings, for example coverage ranges or whether a park command is enabled.
6. **`settings_model` is a pydantic model.** Its JSON schema is served at the driver
   schema route and rendered by the UI as the device form, so give fields types,
   defaults, and descriptions. `__init__` receives an instance of it.
7. **A rotator's `park()` returns where it is going.** Return the home position in
   the device frame when the driver knows it, as a move to configured home settings
   does, or None when a native park command does not say. At loss of signal the
   tracker follows the readback until it is within `stall_deg` of that home, with the
   stall watchdog running. For None it can verify the park only by motion: the
   readback must move more than `stall_min_motion_deg` and then hold still for 2 s.
   It cannot tell a rotator already at home from a jammed one, and records such a
   park as unverified. Prefer returning a known home.

## How the supervisor treats exceptions

`DeviceSupervisor` (`src/stams/station/supervisor.py`) serializes calls to a device
and classifies what they raise.

| Raised | Result |
| --- | --- |
| `CommandRejected` | Re-raised to the caller. The device stays connected. |
| `NotImplementedError` | Re-raised as `CommandUnsupported("<name>: not supported")`, a subclass of `CommandRejected`. The device stays connected. |
| Anything else | The device is marked faulted, closed, and reconnected with backoff. |

While the device is not connected, the supervisor raises `DeviceUnavailable` without
touching the driver, and the API answers 409. Drivers never raise it themselves.

Anything else includes bugs in your driver, so a stray `KeyError` reconnects the
device. Validate input and raise `CommandRejected` before touching the link.

The tracker may also fault a device through the supervisor when the stall watchdog
trips; the device is then closed and reconnected like a link fault.

## Testing a driver

Test against a byte-exact fake of the device's wire protocol rather than mocking
your own methods. Run a fake server on a local socket, or a fake serial port, that
asserts the exact bytes the driver writes and replies with captured device
responses. Cover these cases:

- The constructor does no I/O. Patch `socket.socket` and `builtins.open` to raise,
  as `tests/drivers/test_contract.py` does for the simulators.
- A fake that never replies makes the call raise `TimeoutError` within the timeout.
- Out-of-range input raises `CommandRejected` and sends nothing.
- A dropped link raises an `OSError` and `health()` reports the fault.
- `isinstance(driver, Radio)` or `isinstance(driver, Rotator)` holds, since the
  protocols are runtime checkable.

`tests/drivers/test_sim_radio.py` and `tests/drivers/test_sim_rotator.py` show the
shape of the behavioral tests.

## Telemetry sources

A telemetry source delivers frames from an external decoder such as gr-satellites or
Direwolf. Register one under the `stams.telemetry_sources` entry-point group:

```toml
[project.entry-points."stams.telemetry_sources"]
my_decoder = "my_package.decoder:MyDecoderSource"
```

The class satisfies the runtime-checkable `TelemetrySource` protocol in
`stams.telemetry.base`. It is built as `MyDecoderSource(name, settings)` with no other
arguments, so any clock or sleep function must be a keyword-only argument with a default.

- No I/O in `__init__`: the constructor only stores validated settings. `connect()`
  opens the link.
- `connect()` and `close()` have a timeout. `read()` may wait without limit, because
  the supervisor cancels it to stop; do not wrap it in a timeout.
- `read()` raises `ConnectionError` or `OSError` when the link ends. The supervisor then
  reconnects with backoff, so `connect()` must forget any partial input from the
  previous link.
- `health()` is synchronous and returns cached state. `read()` does not set a fault when
  the link ends; the supervisor does. A `last_value` the source reports, such as a count of
  dropped frames, is appended to the supervisor's `<n> frames`.
- `settings_model` is a pydantic model whose JSON schema the UI renders.

`read()` returns a `RawFrame`: `raw` holds the frame's bytes exactly as the decoder
produced them, and `received_at` is the decoder's own timestamp when it sent one,
otherwise the time the source received the frame.

### Built-in sources

`kiss_tcp` connects to a decoder's KISS port (`host`, `port` 8100 by default, which is
gr-satellites' default; Direwolf listens on 8001; `timeout_s` for connect and close).
It decodes KISS framing with `stams.telemetry.kiss.KissDecoder`, which accepts bytes in
any split. A timestamp frame (low nibble `0x9`) of eight big-endian bytes, milliseconds
since the Unix epoch, gives the `received_at` of the data frame that follows it and of
that frame only. A timestamp frame of any other length is ignored. A data frame is any
command whose low nibble is `0x0`, so the port nibble, such as Direwolf's channel, is
ignored. Every other command is skipped. A frame with an invalid escape is dropped and
counted in `KissDecoder.dropped`, and so is a frame whose payload exceeds 65536 bytes,
which is discarded up to the next frame end so a stalled decoder cannot grow memory.
The first drop on a connection is logged as a warning and later ones at debug. `health()`
reports `last_value` such as `1 dropped`, and the supervisor adds its own count of
delivered frames, so the decoder's status reads `12 frames` or `12 frames, 1 dropped`.
When the decoder closes the connection, `read()`
raises `ConnectionError`.

`sim` emits a frame every `interval_s` seconds (default 10) of `length` bytes (default
32): `STAMS` and a six-digit frame counter, padded with zero bytes. It needs no decoder.

### Testing a source

Test against a fake decoder on a loopback socket, as for drivers.
`tests/telemetry/fakes.py` has `FakeKissServer`: `send(data)` writes raw bytes to every
client, `send_frame(payload, timestamp=...)` sends a KISS data frame, optionally
preceded by a timestamp frame, `disconnect_clients()` closes every connection, and
`connections` counts clients. Cover the constructor doing no I/O, frames split across
reads, a closed link raising `ConnectionError`, a failed or timed-out connect setting a
faulted `health()`, and `read()` being cancellable. `tests/telemetry/test_kiss_tcp.py`
shows the shape.
