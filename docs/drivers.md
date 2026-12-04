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
| `home_az_deg` | `0` | Azimuth `park()` moves to when the daemon has no park command |
| `home_el_deg` | `0` | Elevation `park()` moves to when the daemon has no park command |

`park()` sends `+K`. Some Hamlib backends, the GS-232 ones among them, have no park
function and answer `RPRT -11` or `RPRT -4`. The driver then sends `+P` to
`home_az_deg` and `home_el_deg` instead, so capabilities report `has_park` true and
parking works by one path or the other. A home outside the limits raises
`CommandRejected` from that fallback.

Set the four limit settings to match the rotator and the daemon's model. The tracker
plans each pass from them: it chooses an overlap path past north from `az_max_deg` and
a flip over the top from `el_max_deg`. Limits wider than the rotator really allows make
the tracker plan a path the daemon or the rotator refuses mid-pass, which aborts the
pass. Limits narrower than the rotator allows only lose overlap or flip passes.

The daemon ends each reply with `RPRT <code>`. A non-zero code maps as follows.

| `RPRT` code | Raised | Effect on the device |
| --- | --- | --- |
| `-4`, `-11` | `NotImplementedError` | Reported as not supported; stays connected |
| `-5`, `-6`, `-8`, `-13`, `-14` | `OSError` | Link fault; faulted and reconnected |
| any other | `CommandRejected` | Command refused; stays connected |

The peer closing the connection before `RPRT` raises `ConnectionError`, and a read that
exceeds `timeout_s` raises `TimeoutError`. Both are link faults.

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
| `home_az_deg` | `0` | Azimuth `park()` moves to |
| `home_el_deg` | `0` | Elevation `park()` moves to |

Use a stable port path such as `/dev/serial/by-id/usb-...` rather than `/dev/ttyUSB0`.
USB serial adapters are numbered in the order they are found, so a `ttyUSB` number can
change after a reboot or a replug and point the driver at another device. The
`by-id` path names the adapter itself.

The `az_max_deg` and `el_max_deg` settings must match the controller and the mount, for
the same reason as for `hamlib_rot`: the tracker chooses overlap and flip paths from
them, and a path beyond what the controller accepts is refused mid-pass.

See `docs/hardware-checklist.md` for the bench procedure on a G-5500 with a GS-232B.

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
`stams.transponder_sources`, and `stams.telemetry_sources`; those are not covered here.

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
     `CommandRejected` reading `<name>: not supported`.
   - Let I/O errors propagate (`OSError`, `TimeoutError`) for link faults. Do not
     catch them to return a default.
4. **`health()` is synchronous and returns cached state.** Update the cached
   `DeviceHealth` as `connect()`, `close()`, and calls succeed or fail. `health()`
   never touches the link.
5. **`capabilities` may depend on settings.** Build it in `__init__` from the
   settings, for example coverage ranges or whether a park command is enabled.
6. **`settings_model` is a pydantic model.** Its JSON schema is served at the driver
   schema route and rendered by the UI as the device form, so give fields types,
   defaults, and descriptions. `__init__` receives an instance of it.

## How the supervisor treats exceptions

`DeviceSupervisor` (`src/stams/station/supervisor.py`) serializes calls to a device
and classifies what they raise.

| Raised | Result |
| --- | --- |
| `CommandRejected` | Re-raised to the caller. The device stays connected. |
| `NotImplementedError` | Re-raised as `CommandRejected("<name>: not supported")`. The device stays connected. |
| Anything else | The device is marked faulted, closed, and reconnected with backoff. |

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
