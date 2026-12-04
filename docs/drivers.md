# Writing a driver

Radios and rotators are plugins. A driver is a class that implements the `Radio`
protocol (`src/stams/drivers/radio.py`) or the `Rotator` protocol
(`src/stams/drivers/rotator.py`). `SimRadio` and `SimRotator` are the reference
implementations: when this page and a simulator disagree, fix the page.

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
