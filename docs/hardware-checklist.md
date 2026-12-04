# Hardware checklists: Yaesu G-5500 with a GS-232B, and Icom IC-9100

Run this bench procedure once, with the antennas off the mast or clear of obstacles,
before leaving a G-5500 on a GS-232B under unattended control. The simulated rotator
and the byte-exact test peer prove the wire format, but only this procedure proves the
direction, offsets, and stall thresholds on real hardware.

Keep a hand on the controller's power switch for every step that moves the rotator.

## 1. Controller

1. Calibrate the controller's azimuth and elevation limits with the controller's own
   calibration procedure, and confirm its display agrees with a compass bearing and a
   level reading.
2. Enable 450-degree overlap on the controller by sending `P45` once over the serial
   link, or by the equivalent setting in the controller. Without it the controller
   stops at 360 degrees and `az_max_deg` must be `360`.
3. Set the serial link to 9600 baud, 8 data bits, no parity, 1 stop bit.

## 2. Configure the device

Add the rotator to `stams.toml` and start the server. Use `az_max_deg = 360` if overlap
is off.

```toml
[[devices]]
name = "g5500"
driver = "gs232"
roles = ["rotator"]

[devices.settings]
port = "/dev/serial/by-id/usb-FTDI_FT232R_USB_UART_A1B2C3-if00-port0"
variant = "B"
az_max_deg = 450
el_max_deg = 180
```

The device must reach the `connected` state. A wrong port, baud rate, or `variant`
fails at connect time because the driver reads the position once.

## 3. Read the position

```sh
stams rotor pos g5500
```

Expected: the azimuth and elevation match the controller's display to the whole degree.
This holds while `az_offset_deg` and `el_offset_deg` are 0, as they are by default. If
they do not match, stop here and recheck the calibration and the `variant`.

## 4. Confirm direction and offsets

Use the position from step 3 as the start, azimuth `A` and elevation `E`. Both moves
below add 10 degrees, so the start must satisfy `A <= 340` and `E <= 170`. If it does
not, first move to a position that does, for example `stams rotor goto g5500 180 20`,
read the position again, and use that as `A` and `E`.

```sh
stams rotor goto g5500 <A+10> <E>
stams rotor pos g5500
stams rotor goto g5500 <A+10> <E+10>
stams rotor pos g5500
```

Check each of these:

- The first move turns the antennas clockwise seen from above, toward higher compass
  bearings, and the readback is within 1 degree of azimuth `A+10` and elevation `E`.
- The second move raises the antennas, and the readback is within 1 degree of azimuth
  `A+10` and elevation `E+10`.

If the antennas point consistently off by a fixed amount from the controller's reading,
set `az_offset_deg` or `el_offset_deg` on the device to the controller's reading minus
the true antenna bearing or elevation. For example, a controller reading 183 degrees
while the antennas point at 180 degrees needs `az_offset_deg = 3`. Save the change in
`stams.toml`, which the running server picks up and reconnects the rotator for, or
restart the server.

With an offset set, `stams rotor goto` and `stams rotor pos` work in the antenna frame:
the offset is added to every command and subtracted from every readback, and the
tracker does the same. `stams rotor pos` then reports where the antennas point, which
differs from the controller's display by the offset. Repeat step 3 against the true
antenna bearing and elevation, then repeat this step.

## 5. Watch a long move

Command a move of at least 180 degrees in azimuth and poll the readback while the
rotator travels.

```sh
stams rotor goto g5500 270 20
stams rotor pos g5500
```

Repeat the `pos` command about every 5 seconds until the rotator arrives. Confirm both of
these:

- The readback advances steadily. The tracker's stall watchdog declares a stall when the
  readback is more than `stall_deg` (default 5 degrees) from the target and has moved
  less than `stall_min_motion_deg` (default 1 degree) over `stall_seconds` (default 15
  seconds).
- The slowest part of the travel moves more than `stall_min_motion_deg` in every
  `stall_seconds` window. If it does not, raise `stall_seconds` under `[tracker]`.

## 6. Run a simulated pass

List upcoming passes with `stams passes`, then start the next pass of a satellite that
is currently visible or about to rise:

```sh
stams track <NORAD>
stams status
```

To choose a later pass, copy its `AOS (local)` value from `stams passes` into
`--aos`. The time is read as local time and must reach the command as one argument, so
quote it or join the date and time with `T`. For a pass listed with AOS
`2026-12-03 19:01:38`:

```sh
stams track <NORAD> --aos "2026-12-03 19:01:38"
stams track <NORAD> --aos 2026-12-03T19:01:38
```

`stams stop` aborts the track and halts the rotator, and `stams history` shows how the
pass ended.

Confirm all of these:

- The rotator pre-positions before AOS and the antennas follow the satellite.
- No stall is reported in the pass record.
- At LOS the tracker parks the rotator. Because the controller has no park command, the
  rotator moves to `home_az_deg` and `home_el_deg`, which default to 0 and 0. The pass
  record reads `parked` only once the readback is within `stall_deg` of home.

## 7. Record the result

Note the controller firmware, the `variant`, the offsets, and the stall settings that
worked, so the next bench run can start from them.

## IC-9100 over CI-V

Run this once before tracking with an IC-9100 on the `icom_civ` driver. The byte-exact
test rig proves the frames, but only this procedure proves the radio's menu settings and
which band moves.

### 1. Radio menu

1. Set the USB serial function to CI-V, so the USB port carries CI-V frames.
2. Set the CI-V baud rate to 19200, fixed rather than auto.
3. Set CI-V transceive off, so the radio does not broadcast every dial change.
4. Leave the CI-V address at `7C`, the IC-9100 default.
5. Turn MAIN/SUB tracking off. With it on, tuning MAIN drags SUB along and fights the
   Doppler correction; the driver warns once per connection when it sees SUB move.

### 2. Configure the device

```toml
[[devices]]
name = "ic9100"
driver = "icom_civ"
roles = ["uplink", "downlink"]

[devices.settings]
port = "/dev/serial/by-id/usb-Silicon_Labs_CP2102_IC-9100_02010101-if00-port0"
model = "ic9100"
```

The device must reach the `connected` state. A wrong port, baud rate, or address fails
at connect time because the driver reads the radio's ID once.

### 3. Tune MAIN and SUB

```sh
stams radio freq ic9100 main 145900000
stams radio freq ic9100 sub 435300000
```

Expected: the MAIN display moves to 145.900 MHz and the SUB display to 435.300 MHz, and
the radio's dial still tunes MAIN afterwards. If the wrong band moves, stop here and
recheck the menu settings.

### 4. Confirm the transmit band, then key up

Do this before any other key-up. Connect a dummy load to the SUB band's antenna
connector, or set the radio to its lowest power.

1. Turn satellite mode on at the radio, as STAMS does for a pass that uses both bands.
2. Confirm the TX indicator sits on the SUB band, not on MAIN. STAMS receives on MAIN
   and transmits on SUB; if the indicator is on MAIN, stop here.
3. With `ptt_policy = "manual"` in `stams.toml`, key up briefly through the API and
   unkey at once, watching the SUB band's power meter:

```sh
curl -X POST http://127.0.0.1:8730/api/v1/devices/ic9100/ptt -H 'content-type: application/json' -d '{"on": true}'
curl -X POST http://127.0.0.1:8730/api/v1/devices/ic9100/ptt -H 'content-type: application/json' -d '{"on": false}'
```

Expected: the radio transmits on SUB at low power or into the dummy load, and stops on
the second command. Set `ptt_policy` back to `"never"` unless the station is meant to
key up.

### 5. Track an FM satellite

Start one pass of an FM satellite with `stams track <NORAD>`, then run `stams status`
several times during the pass.

Confirm all of these:

- Satellite mode turns on at the start of the pass.
- The downlink and uplink frequencies in `stams status` match the MAIN and SUB displays
  and change as the Doppler shift changes.
- No warning about SUB moving appears in the server log.
