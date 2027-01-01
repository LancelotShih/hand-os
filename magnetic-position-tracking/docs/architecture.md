# Architecture

On the Pi, the tracker captures ambient field with the coil off and estimates
position from the remaining field with the coil on. PCB mode (`--pcb`) uses
the ICM-20600 for orientation and the MMC5983MA for magnetic measurements.
Legacy ICM-20948 mode is the CLI default and uses its integrated AK09916 for
position. The Pi does not control the coil current.

## From chip readings to XYZ

See the [codebase block diagrams](block-diagrams.md) for the full application,
including browser controls, saved state, and output paths.

1. **[Hardware](sensor-acquisition.md)** reads and timestamps the IMU and
   magnetometer over I²C, since the readings arrive at different times.
2. **[Orientation](orientation-estimation.md)** turns gyro and accelerometer
   readings into a history of board poses without using the coil-sensitive
   magnetometer as a live heading input.
3. **[Calibration](magnetometer-calibration.md)** uses a coil-off tumble to
   estimate offset, gains, and mounting alignment, then saves those corrections
   for live tracking.
4. **[Tracking](magnetic-tracking.md)** applies the saved corrections, rotates
   each magnetic sample using its measurement-time pose, and subtracts the
   coil-off ambient reference from the averaged field in map axes.
5. **[Position](coil-position-tracking.md)** searches the coil model for XYZ
   candidates that match the residual field, using the previous position
   when available to choose between matches.

Start with the [bench guide](user-guide.md) or see the
[component map](#components-and-dependencies) for implementation ownership.
[Developer conventions](CLAUDE.md) and [historical reviews and plans](trash/)
are also available.

## Scope and operating conditions

The confirmed working target is about 5 mm accuracy within 15 cm of the coil,
at 10-20 position updates per second. These are targets, not guarantees made
by the solver or the tests. Tracking relative to a moving palm-mounted coil
would require an additional way to account for the coil's changing pose.

The model assumes a fixed ambient field, stable coil output, rigid sensor
mounting, and a still board during each coil-off capture. A compatible
recapture can use a different location and pose within the uniform working area.

## Running the application

Use the system `python3` on the Pi, with `smbus2` installed. All commands below
run from `magnetic-position-tracking/`:

```bash
./earth_cancel.py          # ICM only
./earth_cancel.py --pcb    # ICM-20600 and MMC5983MA on switch 0x71, channel 0
```

Open `http://<this-pi's-ip>:8000`. The laptop inference stream requires
`websockets>=14`. To enable it, install the requirements in a virtual
environment and launch with that environment's Python.

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python earth_cancel.py --pcb
```

Operational settings and file paths are in
`magtrack_src/config.py`; some algorithm bounds and display constants live in
their own modules.

Rest the board for about a second so the tracker can estimate what the gyroscope
reports when the board is not turning. This is its zero-rate estimate, called
`bias` in the code.
Saved calibration loads automatically. Use **Tracking setup** at the top of
the page in this order:

1. With the coil off and the board still, choose **Measure ambient using saved
   axes** to reuse a compatible map. Choose **Set new global axes** to establish
   or replace the directions. Align IMU +X and +Y with your bench grid first.
2. Switch the coil on, then click **Start tracking**.
3. Open **Go to mapping** to record points at known XYZ positions.

For new sensor corrections, open **Sensor calibration** and follow the
[magnetometer calibration instructions](#magnetometer-calibration).
After recalibration, set new global axes if the saved directions use different
corrections. The app replaces the old axes and clears their map points only after
a successful capture. The setup panel shows when the saved axes were set. A
normal ambient recapture keeps that date. Older saved maps show that the date
is unavailable.
The application neither senses nor controls the physical coil power; its
`coil_on` status records the user's confirmation.

The **Apply magnetometer midpoint and scale corrections** switch starts at
`ICM_USE_CALIBRATION` in both modes. Its state is reset on restart.
See [field calculation](#field-calculation) and [lifecycle](#lifecycle).

### Bringing up a sensor PCB

![Sensor PCB top view with the ICM axes and both possible MMC locations](assets/sensor-pcb-map-axes.svg)

[Original Capstone PCB render](assets/Capstone_Sensor_PCB.png)

For a tabletop map, orient the PCB as shown before the first coil-off ambient
capture. The ICM defines the map directions. Use the center of the active
MMC footprint as the point you measure from the coil center. The diagram
shows both footprints because the active one depends on the board and channel.

Run one acquisition process on the bus. Either sensor PCB can run by itself.
PCB mode defaults to bus 1, switch
`0x71`, channel 0, IMU `0x69` and magnetometer `0x30`. To select the second
board in a separate run, use `--pcb --switch 0x73`. That switch defaults to
channel 1. Use `--channel` to override the selected switch's default. The program
disables the other switch when it is connected and clears the selected switch
after each read. Channel 2 on `0x73` has a magnetometer alone.

Each PCB endpoint has its own corrections, mounting alignment and coil map
under `data/calibration/`. With the coil off, record the board at known
stationary poses and during turns around each axis to verify accelerometer
and gyro signs. Run the magnetometer tumble to fit the mounting alignment
before measuring the ambient field. See [magnetometer calibration](#magnetometer-calibration)
for the 3D guide and how PCB mode handles fast turns. Then follow
[position setup](#position-setup) with fresh known points. Repeat held-out positions to check repeatability,
and use the recording's sample timestamps to measure the position update rate.
The sensor panel reports the magnetic reading rate. PCB orientation reduces
accelerometer feedback during rapid motion or when acceleration disagrees with
gravity. After about a quarter second of stable acceleration and low rotation,
it corrects larger tilt errors faster. This correction uses the gyro and
accelerometer and does not supply a heading reference.

## Fixed ambient field and captured reference

**The ambient field is the background field throughout the working area.** It
includes Earth's field plus any other contribution that is uniform across that
area and steady during the run. The assumptions apply to every position covered:

- Its magnitude is the same at every position.
- Its direction is the same at every position, when expressed in fixed room axes.
- Both stay constant over time until the reference is measured again.

We call this vector `ambient_field`. Turning the board changes its x/y/z sensor
readings because the sensor axes turn; it does not change the physical ambient
field. The orientation estimate accounts for that change of axes.

A source being stationary does not make its field uniform. Nearby steel or a
magnet can produce a different field at each sensor position and break this
assumption. A magnetic offset attached to the board also turns with it; that is
handled by magnetometer calibration, not by the fixed ambient-field model.

The coil is treated separately because its field changes with position:

```text
total_field(position) = ambient_field + coil_field(position)
```

**The reference field is the corrected ambient field captured with the coil
off.** Measure it anywhere in the assumed uniform working area. The first
capture establishes the map directions. Later captures use gravity and
ambient field to align back to those directions, even from a different pose.
The tracker holds this reference constant while the coil is on.

## Field calculation

For each magnetometer reading `m`, apply the corrections and rotate it into
map axes at its measurement time. Average the rotated vectors before subtracting
the reference. PCB mode uses three readings per field output.

```text
corrected = axes * (gains elementwise-multiplied by m - offset)
rotated   = R_at_measurement * corrected
measured  = mean(rotated vectors in the current block)
error     = measured - reference_field
```

`error` is the code's historical name for the **difference between measured and
reference fields**. That difference is expected to change as the sensor moves
near the powered coil. A large value alone does not establish a measurement
mistake. The interface therefore calls it a field difference.

For example, `(10, 0, 0)` and `(0, 10, 0)` have the same strength, but point in
different directions. Their field difference has strength about 14.1 uT, and the
angle between them is 90 degrees. This is why the interface reports both values.

`axes` maps the magnetometer input axes into the ICM's accel/gyro axes.
The ICM-20600 driver's accelerometer and gyro use native XYZ. The MMC5983MA
driver preserves its left-handed SET-polarity XYZ, so the fitting step requires
a handedness-changing transform into the right-handed ICM axes. The legacy
ICM-20948 driver applies its separate AK09916 transform. With software
calibration off, gains are one and offset is zero. The axis mapping still applies.
[TDK ICM-20600 axis diagram](https://datasheet.octopart.com/ICM-20600-InvenSense-datasheet-165301319.pdf#page=29)
· [MEMSIC MMC5983MA package axes](https://store.soarcloud.com/docs/haya_imu/Memsic_09102019_MMC5983MA_Datasheet_Rev_A-1635338.pdf#page=20)

The stored `offset` is the fitted raw center **multiplied by the gains**.
Consequently `gains * m - offset` equals `gains * (m - raw_center)`.
Do not substitute the raw center directly into the first expression.

With a uniform ambient field, `error` should stay near zero while the
coil is off. Once the coil is on, that same subtraction estimates the coil
field at the current position. `GlobalCoordinatePositionEstimator` uses this field directly.
Sensor noise, tilt and heading errors, ambient gradients, and the coil model
all contribute to position error.

### Field names in code and saved output

| Name | Meaning |
|---|---|
| `ambient_field` | Conceptual fixed background: Earth plus other uniform, steady contributions; `AMBIENT_FIELD` in the simulator |
| `reference_field` | Coil-off ambient reference stored by `GlobalCoordinateFieldEstimator` after `ReferenceCapture` |
| `mean_ambient_field` | Mounting fit's average rotated field, estimated from coil-off tumble readings |
| `coil_field` / `Coil.field(position)` | Position-dependent coil contribution |
| `error` | Measured field minus captured reference; includes measurement/model errors as well as the coil-field difference |

The readouts and saved plots use the following meanings.

| Displayed quantity | What it means | Code/output name |
|---|---|---|
| Difference between measured and reference fields | Length of the three-component difference; includes both strength and direction changes | `error_ut`; its components are `error` |
| Angle between measured and reference fields | Angle between the two magnetic vectors, in degrees | `error_deg` |
| Captured reference field strength | Strength of the last saved reference reading | `predicted_mag` |
| Board rotation since reference measurement | Angle between the board's reference and current orientations; not accumulated turning along its path | `turn` |
| Board orientation: yaw / pitch / roll | Current rotation relative to the reference orientation, expressed as rotations about z, y and x in that order | `euler`, with quaternion `quat` |
| Gyroscope zero-rate estimate | Apparent x/y/z rotation rates subtracted when estimating board orientation | `bias` |
| Fitted sensor midpoints | Estimated fixed magnetic shift on each sensor axis, before scale correction | `offset / gains` |
| Axis scale multiplier | Number multiplying each axis after its fitted midpoint is subtracted | `gains` |
| Estimated sensor mounting tilt | Fitted deviation from an axis-aligned mounting; not current board tilt | `mounting.tilt_deg` |
| Field-strength consistency of calibration readings | Difference from mean corrected strength that contains 95% of the calibration readings | `spread_after_ut` |
| Estimated movement per 1 uT field change | Movement that produces a 1 uT change locally, along the direction where the model's field changes least | `mm_per_ut` |

The field angle is undefined when either vector has zero strength; the current
`angle_deg` helper returns zero in that case. A displayed zero is then a fallback,
not evidence that the field directions agree.

Existing output names remain at the compatibility boundary: sample `predicted`
is `reference_field`, `predicted_mag` is its magnitude, and CSV `predicted_*_ut`
columns contain its components. Status JSON still uses `earth` for the same
reference vector and `capturing: "earth"` for reference capture in progress.
These historical names do not imply a separate Earth-only measurement, predicted
field, or independently measured accuracy.

## Frames, origins, units, and time

A coordinate frame is a set of x, y and z directions and an origin. A vector's
three numbers only make sense with those directions specified. Position means
where the sensor is; orientation means how it is rotated. A pose includes both.
Heading is rotation around vertical; tilt describes leaning away from level.

| Name | Meaning | Implementation |
|---|---|---|
| Magnetometer coordinates | X, Y, and Z as reported by the magnetometer | AK09916 or MMC5983MA driver |
| IMU coordinates | X, Y, and Z fixed to the IMU | `icm20948.mag_to_body` for AK09916; `GlobalCoordinateFieldEstimator.axes` for MMC |
| Level axes | Initial accelerometer direction mapped to +z; heading arbitrary | `GlobalCoordinateFieldEstimator._q`, board to level |
| Global directions | IMU X, Y, and Z directions at a successful **Set new global axes** capture | Saved gravity, ambient vector, frame ID, and capture date |
| Global position | Global directions with origin at the measured coil center | Centimeters from the coil center to the active magnetometer |

There is no required starting location. An ambient recapture recovers the
saved directions without changing the coil origin. **Set new global axes**
replaces the frame and its map points after a successful capture.

The coordinate origin remains the measured coil center, even if the fitted
model's `Coil.center` moves slightly away from zero. `from_coil_cm` is distance
from the measured origin; `mm_per_ut` uses the fitted model.

Vectors are 3-tuples internally and lists in JSON. Quaternions are `(w,x,y,z)`;
`quat_rotate(q,v)` maps a vector forward through that rotation. Euler output is
yaw/pitch/roll in degrees, ZYX. Microtesla (uT or µT) is the unit of magnetic field. Other units are cm, degrees/s,
g, and seconds. Gyro values become radians/s only for the orientation filter.
Position z is physically up only when the reference pose is flat and face up.

### Checking the coordinate directions

The initial coil-off pose fixes the ICM's directions for the entire map.
With the PCB face up, +Z points out of the component face. Use the
[PCB axis diagram](assets/sensor-pcb-map-axes.svg) to identify the in-plane
directions. If +X points toward the coil, a sensor 10 cm away along that
axis has coordinates `(-10, 0, 0)`.

The browser can remap **Displayed axes** for viewing. The marker, grid,
and displayed XYZ use that remap together. Enter calibration coordinates
in the saved map axes. Use **Reset displayed axes** if you want the display
and entries to use the same convention.

### Measurement time

See [acquisition timing](sensor-acquisition.md#pcb-timing) for how the PCB
timestamps the MMC and IMU readings, selects a pose, and turns raw reads into
field outputs. The legacy ICM-20948 integrated magnetometer uses the
`MAG_LATENCY_S` age estimate.

## Components and dependencies

`earth_cancel.py` constructs the calibration store, GlobalCoordinateFieldEstimator,
`GlobalCoordinatePositionEstimator`, `DataLog`, `Feed`, and the HTTP server. It starts the acquisition
threads and handles shutdown.

| Package | Owns | Boundary and exceptions |
|---|---|---|
| [hardware](sensor-acquisition.md) | Sensor drivers and PCB switch routing | The only production code importing `smbus2` |
| [geometry](vector-and-quaternion-math.md) | Tuple vector/quaternion operations | No hardware, file, or web access |
| [rotation_orientation](orientation-estimation.md) | Madgwick step and gyro-rest estimator | No hardware, file, or web access; `GlobalCoordinateFieldEstimator` owns their state/history |
| [calibration](magnetometer-calibration.md) | Tumble and mounting fits, JSON store | Fits are pure calculations; `CalibrationFile` performs file I/O |
| [tracking](magnetic-tracking.md) | Orientation, calibration, ambient reference, and field averaging | No hardware/web imports; `GlobalCoordinateFieldEstimator` calls its injected store during control operations |
| [position](coil-position-tracking.md) | Coil model, numerical fitting, live solve, point collection | `GlobalCoordinatePositionEstimator` also owns threads and JSON persistence |
| [recording](recording-and-analysis.md) | CSV writing and log plots | `schema.py` owns column definitions, row formatting and reading; `data_log` still requests plots on recording stop |
| [web](web-interface.md) | HTTP routes, feed buffer, browser scripts | Calls injected services; browser scripts share globals in HTML load order |
| Shared saved-data helpers | `validation.py`: finite numbers, three-component vectors and orthogonal mounting matrices; `persistence.py`: JSON reads and temporary-file replacement | Validation has no I/O; persistence does not own live state or operation ordering |

These links are the package guides. They describe local implementation details;
system behavior and operating instructions are maintained here. `tests/` contains
the hardware-free suites and simulator. Runtime output goes under `data/`, whose
files are listed under [persistence](#persistence-streaming-and-reproducibility).

The [inference WebSocket interface](websocket_interface.md) describes the laptop stream.

Within `position`, `coil_model.py` owns the field and local movement-per-field-change
calculations, `coil_fit.py` owns numerical fitting, and `position_solver.py`
owns the current solve and point checks. Those modules have no live state,
worker threads or file access. `global_coordinate_position_estimator.py` coordinates those calculations with
measurement collection, live state, workers and persistence. `field_lookup.py`
finds matching positions. `GlobalCoordinatePositionEstimator` selects and exposes alternatives using
the previous or user-selected position.

## One acquisition step

Both modes run [`sensor_loop`](../earth_cancel.py) with one GlobalCoordinateFieldEstimator and one GlobalCoordinatePositionEstimator.

1. PCB mode reads acceleration, gyro, and the field from `SensorPCB`. The
   difference between the IMU and MMC timestamps supplies magnetic age. Legacy
   mode reads the integrated AK09916 and uses `MAG_LATENCY_S` with the
   host timestamp taken after the ICM-20948 read.
2. `GlobalCoordinateFieldEstimator.update()` estimates orientation and emits completed field blocks.
   PCB mode averages three magnetic readings. Legacy mode averages five.
3. The loop checks the current reference, corrections, and coil state and
   installs the compatible map frame before calling `GlobalCoordinatePositionEstimator.update()`.
   GlobalCoordinatePositionEstimator matches the field and selects or exposes position branches. The loop
   checks again before publishing a result from the lookup.
4. `DataLog.add()` records raw reads and completed field blocks when recording
   is active. The loop stamps completed samples with acquisition time and
   pushes them to `Feed` for browser and inference streaming.

The HTTP handler uses the same GlobalCoordinateFieldEstimator and GlobalCoordinatePositionEstimator. A setup lock orders
map-frame installation with ambient capture, point-capture startup, and map reset.
The lookup runs outside that lock so controls can invalidate obsolete work.

## Data contracts

Each saved `CoilCalibrationMeasurement` contains `position_cm`, the
ambient-subtracted `coil_field_ut` in map axes, and the maximum field deviation
during capture. Editing XYZ retains the field and deviation. `points_revision`
in locator status lets the server reject edits from an outdated table.

| Producer | Fields and availability |
|---|---|
| `GlobalCoordinateFieldEstimator._sample` | Orientation and field values, sample frame/reference/correction IDs, and `coil_field` when the ambient reference is ready and the coil is confirmed on |
| Acquisition loop | `locate` for the position result |
| `GlobalCoordinatePositionEstimator.update` | Position, distance, mismatch, local sensitivity, and ambiguity information. `preview` identifies a default-model position. A missing position includes a reason. |
| Sensor loop and feed | `timestamp_ms` from the monotonic acquisition clock and an incrementing `seq` |
| Status | Connection and calibration state, orientation, recorded points, matching position choices, and fitted or preview coil information |

Status is assembled from separately locked snapshots. The browser receives
orientation updates even before the first usable magnetic reference.

## Magnetometer calibration

Rotation calibration, called a tumble in the code, corrects sensor readings
before the reference is measured and subtracted. It is separate from measuring
the ambient/reference field.

With the coil off, click **Calibrate magnetometer**. Slowly turn the PCB
through different faces and diagonals while staying near one spot. The 3D
guide labels the sensor's positive X, Y and Z directions. The black arrow is
the most recent accepted magnetic field direction in those axes. Green
patches have readings and gray patches still need coverage. Turn the board
so the arrow moves toward gray patches.

In PCB mode, turns above **90°/s** skip magnetic readings for the tumble until
at least **0.1 seconds** after the last over-limit gyro sample. The page shows
**Slow down** during that pause and keeps a skipped-reading count afterward.
Skipped readings contribute neither coverage nor calibration points. The
gyro clipping counter is separate. If it increases during a tumble, cancel
and start again with slower turns, since lost heading can affect the
orientation of later samples too.

**Calculate and save corrections** requires at least 500 accepted readings
and 10 of 26 field directions. After saving, keep the coil off, set the board
down, and click
the applicable ambient capture action to restore the field comparison.

The fit works as follows:

1. A perfect sensor would report different x/y/z components as it turns, but
   their combined magnitude would be constant. Those readings form a sphere.
2. The fit estimates the raw midpoint `raw_center` and three axis stretches.
   Subtracting the midpoint and applying relative `gains` makes the readings
   more spherical. The fit is axis-aligned; it does not correct cross-axis mixing.
3. The tracker stores `offset = gains * raw_center`, then applies
   `gains * reading - offset`. This is equivalent to `gains * (reading - raw_center)`.
4. The same tumble also fits magnetometer-to-board mounting using the orientation
   history. That is a separate calculation: only the MMC applies the fitted
   mounting; the ICM uses its fixed driver axis mapping. Its **Estimated sensor mounting tilt**
   result is a diagnostic, not an independent accuracy measurement.

The app applies a completed fit even if the result is red. A green result
means 95% of the fitted readings are within `PASS_UT` (5 µT) of their mean
corrected field strength. It provides no separate pass or fail for the
mounting alignment.

After capturing the new reference with the coil off, check the field
comparison through a few slow turns and a return to the starting pose.
The measured and reference arrows should remain close in the saved axes.
The 5 µT field difference is a bench target. To check position accuracy,
use known positions that were held out of the coil fit.

The PCB MMC uses hardware SET/RESET to remove the chip’s common offset.
Software correction still accounts for fixed magnetic contributions on the board.
Its mounting fit remains applied even with the software switch off and must be
repeated after remounting. A tumble alone cannot resolve the overall magnetic
sign. The app uses the MMC's datasheet handedness to choose it. At startup,
older positive-determinant MMC alignments are corrected by reversing the
magnetic vector. If a saved coil map matches those old corrections, its
ambient and coil fields are reversed together so the saved directions and
point coordinates remain usable.

The sphere fit uses only magnetic readings, not orientation. The mounting fit
does use orientation. A spherical result does not by itself establish correct
field direction, absolute field scale, a uniform environment, or position accuracy.
The fitted strength must also be within the configured 20-100 uT range; this is
a plausibility check, not proof that the captured field is Earth alone.
No calibration step verifies that the ambient-field assumptions hold throughout
the working area. Spatial or time changes in the ambient field remain errors
after subtraction and can be mistaken for changes in the coil field.

## Correction, calibration, and reference operations

These names refer to different operations in the current code:

| Operation | What it estimates | Collected and saved |
|---|---|---|
| Magnetometer correction | Reading midpoint and relative axis sensitivity | Tumble; correction saved per sensor |
| Mounting alignment | Magnetometer axes relative to gyro/accel axes | Same tumble; MMC mapping saved/applied, ICM fit displayed only |
| Gyroscope zero-rate estimate (`bias`) | Rotation reported during an assumed rest | Automatic quiet windows; saved only at tumble completion |
| Coil model calibration | Coil center, axis/strength and effective length | Known-position coil fields; map axes, points, and fitted model saved |
| Reference field measurement | Field and pose used as the subtraction reference | Explicit coil-off capture; its current field reference is measured each run |

The orientation filter starts from gravity with arbitrary heading. A
successful coil-off capture aligns the board to the map using both gravity
and the ambient field. Position tracking uses gyro and accelerometer
orientation updates while the coil is on.

## Lifecycle

| Operation | What actually changes |
|---|---|
| Startup | Loads saved corrections and map data, then waits for a coil-off ambient capture |
| Measure ambient using saved axes | Captures a new reference in a compatible saved frame and clears position history. Keeps the global axes and their date. |
| Confirm coil state | Updates the software coil state. The Pi does not sense or switch coil power. |
| Calculate and save corrections | Fits and stores the sensor corrections, invalidates the field reference, and requires another coil-off capture |
| Apply or clear sensor corrections | Invalidates the reference. An incompatible saved frame requires **Set new global axes**, even when the map is empty. |
| Record field at entered position | Averages absolute coil fields and rejects captures that vary too much |
| Edit coordinates | Keeps the original field and capture spread, saves the updated XYZ while fitting, and resumes an unfinished fit on startup |
| Clear points | Clears measurements and fits while retaining the map directions |
| Set new global axes | Captures ambient in the held IMU directions. On success replaces the frame, dates it, and clears old coil measurements and fit. |

Capture requires at least `CAPTURE_S` (0.3 s) and `CAPTURE_MIN_MAG` (20) fresh
readings, restarting beyond 15 degrees from its starting pose. It averages in
sensor axes and picks the middle sample's orientation. This is an approximation
for a held pose, not motion-compensated averaging.

Recorded points use the ambient-subtracted field. Frame, correction, and
reference IDs prevent a stale sample from entering the position solve. A new
ambient reference cancels an in-progress point capture. Moving the coil or
changing its strength or polarity requires new measurements.

## Position setup

![Suggested bench placement with the coil center, example N/S poles, and PCB work area](assets/coil-bench-placement.svg)

Point one end of the coil into the working area. The diagram shows an example
with north toward the PCB. Either pole works. To identify the physical poles,
hold a compass on the coil axis just beyond each end and compare its direction
with the coil off and on. When the coil field dominates, the north-seeking
needle tip points away from the north end and toward the south end. Keep the
coil position and polarity fixed after recording points. A fitted coil's
displayed N/S labels follow the calibrated field polarity. The preview uses an
assumed polarity until you choose the matching setting or fit a model. [Magnetic field direction and compasses](https://openstax.org/books/physics/pages/20-1-magnetic-fields-field-lines-and-force)

1. Mark the **center of the coil** as `(0, 0, 0)`. For a new tabletop map, set
   the PCB face up and square to your ruler grid and verify the
   [directions on the PCB](assets/sensor-pcb-map-axes.svg).
2. With the coil off, hold the PCB still and choose **Set new global axes** for a new map or **Measure ambient using saved axes** for a compatible saved map. Then turn
   the coil on and click **Start tracking**.
   PCB mode shows a position preview before you record any points. It assumes
   a 5 cm coil centered at the origin along X, with strength based on the bench
   coil. Start beyond the +X end. Use **Flip preview polarity** if the measured
   field points the opposite way. If the board appears at a different matching
   position, use the **Switch to** button for the right coordinates. Alternate
   matches remain selectable after the fitted model replaces the preview.
   Preview positions are displayed in the browser. The inference stream and
   the position columns in recordings use fitted positions.
3. Hold the PCB at a known location. Measure in centimeters from the coil center
   to the active magnetometer center along the saved X, Y and Z axes. Enter those numbers
   and click **Record field at entered position**. Collect 8–12 points spread
   around the area, including different heights. Fitting starts at four distinct
   positions. If you entered the wrong coordinates, click **Edit** on that
   measurement, correct its XYZ, and click **Save coordinates**. This reuses
   the recorded field and fits the coil with the corrected position.
4. Verify positions that were held out of the fit. Move the sensor right, away,
   and up to check the signs. If the display axes were remapped, reset them to
   see the saved coordinate directions.

If you move the coil, reverse its polarity, or change the map axes, collect
fresh coil measurements. Keeping points near one end helps avoid the weak
middle plane described in [position validity](#position-model-and-validity).

## Position model and validity

The coil is an effective two-pole bar magnet with fitted center, strength/axis,
and half-length. Fitting starts from a coarse grid of centers near zero and
refines the parameters with an iterative least-squares calculation (Levenberg-Marquardt), repeatedly reducing the squared differences between modelled and recorded fields. The center is limited by
`LOCATE_CENTER_SLACK_CM` (4 cm); half-length is clamped to bounds inside `coil_model.py`.
Four distinct positions are the minimum for a fit. Spread them through the
working area and include different heights.

`FieldLookup` searches model samples and refines candidates that match the
measured field. The 15 cm setting controls the nominal region shown and used
for starting the lookup. It does not cap tracking range. `mismatch_ut` measures
agreement with the model. `mm_per_ut` describes local sensitivity to a field
error and cannot certify global uniqueness.

The model produces the same field at positions mirrored through the coil
center. In the middle plane, an entire circle can match. On fitted-model
startup, the tracker asks you to choose when more than one position matches.
During tracking it follows the closest match to the previous estimate. Use
**Switch to** to select another current match. The preview starts on the
assumed +X side. Ambiguity and history flags accompany position samples.

For a vertical coil with north at the top, field above north and below south
points up; field around the middle plane points down. The axis is not itself a
region where nearby positions are hard to distinguish, although its opposite position produces the same field.
Mirror ambiguity also exists at off-axis positions away from the middle plane.

The checks on recorded measurements start calculating position at each entry's
entered coordinates. The check with one measurement excluded refines a model starting from the
model fitted to all measurements, then also starts the position calculation at
the excluded entry's coordinates. It is a local consistency check,
not independent acquisition or global tracking accuracy.

## Threads, locks, and failure handling

| Execution context | Work |
|---|---|
| Main | HTTP accept loop, shutdown orchestration |
| HTTP request threads | Controls, status/file reads, tumble fitting, log start/stop and plot generation; one long-lived thread per stream |
| Acquisition thread | Reads the selected hardware, updates GlobalCoordinateFieldEstimator and GlobalCoordinatePositionEstimator, writes log rows, and pushes field samples |
| GlobalCoordinatePositionEstimator worker threads | Coil fitting/checks and some saves; a new fit can be launched while an older one runs |

GlobalCoordinateFieldEstimator, locator, log, and feed buffer have individual locks. GlobalCoordinatePositionEstimator saves also have a save lock. Sensor and coil stores
use the shared temporary-file replacement helper.

Each `GlobalCoordinateFieldEstimator` has a calibration revision. Reset, Cancel, starting another
tumble or toggling corrections invalidates an unfinished tumble calculation.
An obsolete result cannot change corrections, status or saved files. A separate
control lock orders applying/saving a result with these controls: if saving
has already started, Reset waits for it and then deletes the correction and
tumble-log files. The sensor state lock is released during disk I/O, so
acquisition and status reads do not wait on that control lock. Applying new
corrections also clears any partially averaged sample block.

A computation failure in either tumble or mounting fitting leaves existing
corrections in use, reports the failure and saves a failed-attempt log if
possible. A completed fit with a poor quality flag is still applied. A save
failure after application reports that the in-memory corrections were applied
but not all files were saved; the HTTP response reports the save error. Each
file is replaced only after its temporary version is written, flushed and
synchronized to disk. Failed writes preserve that file's previous complete
version. These replacements are not an atomic group: a mixture of old and new
files can remain after a failure. Sudden power loss still depends on filesystem
behavior; the containing directory is not explicitly synchronized. The control
lock protects one tracker instance, not separate programs sharing its files.

`GlobalCoordinatePositionEstimator` advances a local calibration revision when measurements change
and when a fitted model is applied. A fit result is applied only if its input
revision is still current, even if a later operation recreated identical input
values. Clearing measurements cancels their capture and immediately resets the
fitting flag; obsolete workers cannot restore data or change a newer worker's
status. Running calculations are allowed to finish but their obsolete results
are discarded.

Position calculations also check the calibration revision and observed reference
generation before returning a result or updating the previous position. Invalid
magnetic vectors and nonfinite calculated positions, mismatch, distances or
sensitivity are rejected. This protects the live position boundary; it does not
validate every upstream sample or numerical fitting result. Saved calibration
validation is described under persistence below. Each successful ambient
capture gets its own reference ID, even when two captured vectors are identical.
A separate selection revision prevents an in-flight lookup from overriding
the user's choice of a matching position.

Saves take their snapshot after acquiring the save lock. If calibration changes
during the temporary-file write, the obsolete snapshot is discarded and the
save retries with current state. The revision check and final replacement occur
under the state lock. A failed obsolete write cannot overwrite a newer status
message. These locks protect one `GlobalCoordinatePositionEstimator` instance, not multiple programs or
instances writing the same file.

Tumble fitting and coil fitting run outside their state locks. Live position
solving and logging still run on the acquisition thread; CSV writes/flushes
hold the log lock. Other Python threads can also compete for interpreter time.
The application checks that fields and models share saved map and correction IDs.
The acquisition, web, and recording work share the Python process and have no
real-time scheduling guarantee.

The acquisition loops retry `OSError` after `I2C_RETRY_DELAY_S` (0.5 seconds).
After reopening the PCB or legacy ICM, the affected Trackers keep their
reference and previous orientation, clear their orientation histories
and sample blocks, and request a minimum tilt correction from the next accel
reading. Heading motion during the outage is unobservable. The last position estimate
is retained. If the board moved while disconnected, switch the coil off
and measure ambient again to recover orientation. The page shows a dismissible
reconnect warning. An ordinary IMU step longer than `MAX_GAP_S` is
counted and skipped for integration, without recovering the motion that was not measured.

Recording startup opens its CSV files locally, writes and flushes their
headers, then publishes the active recording state. If folder creation or any
startup write fails with `OSError`, opened CSV files are closed, recording stays
inactive, and the failure reason appears in status. The last completed recording
is preserved. Partial files can remain in the failed attempt's folder for
inspection; they are not presented as a completed recording. A retry creates a
new folder. The recording button displays rejected requests and network errors
and allows another attempt. The HTTP control handler returns ordinary error
JSON for `OSError` as well as `ValueError`.

Logged write errors end the active log. Other exceptions are not universally
converted into a failed/invalid sensor state. The HTTP server is intended for
the bench network: it binds all interfaces by default and has no authentication.

There is no session timeout. The page displays Time since reference measurement from `ref_age_s`,
computed using the latest IMU timestamp and the reference timestamp. It pauses
when readings stop, then includes the gap after readings resume. This is not
the age of a separately validated coil-off ambient-field or heading measurement.

## Logging

Click **Start recording**, then **Stop recording**. The page shows a link to the generated
plot. Each run gets a folder named by its start time, such as
`data/logs/2026-10-30_23-15-02/`. `plot.html` opens on its own in a browser.
Normal Ctrl+C shutdown also finishes an active log.

To redraw a saved plot:

```bash
python3 -m magtrack_src.recording.log_plot data/logs/<name>
```

File contents and limits are defined below. Blank CSV cells mean a value is not
available, such as a missing fresh magnetic reading or reference field.

## Persistence, streaming, and reproducibility

| Artifact | Contents and limits |
|---|---|
| `data/calibration/earth_cancel_offset.json` or PCB endpoint `corrections.json` | Per-sensor offset in scaled units, gains, and bias at the last saved tumble |
| `data/calibration/earth_cancel_tumble_log.json` or PCB endpoint `tumble.json` | Per-sensor raw magnetic points and result from the last saved attempt; not the per-reading orientation/timestamp history |
| PCB endpoint `mounting.json` | MMC axis mapping retained by sensor reset |
| `data/calibration/coil_cal.json` and PCB endpoint `coil.json` | Map frame, entered positions, absolute field vectors, reading variation, and fitted model |
| `data/logs/<start>/raw.csv` | Every raw acquisition read before software correction. Primary magnetic columns contain PCB MMC chip-axis data or fresh AK values. |
| `samples.csv` | Rounded estimates at the primary field-update rate, position coordinates, orientation, and history/ambiguity flags; columns and row formatting live in `recording/schema.py` |
| `info.json` | GlobalCoordinateFieldEstimator/locator status at log start, not a complete configuration or history of subsequent changes |
| `plot.html` | Self-contained field plots and interactive 3D position/orientation playback generated at stop or by the plotting CLI; ambiguous path sections are marked, while missing positions and long gaps break the trace |

CSV time is monotonic seconds from the first logged reading; folder names and
metadata use wall time. Mid-run bias, reference, calibration, and model changes
are not fully recorded as events.

Saved sensor and coil calibration files are validated before any of their
values are installed. Vectors must have exactly three finite numeric components;
booleans, numeric strings, and values too large for the vector calculations are
rejected. Sensor axis scale multipliers must be positive. Mounting matrices must
have three unit, perpendicular rows within a `1e-5` dot-product tolerance;
rotations and reflections are accepted because the existing mounting fit
supports both. Coil strength must be nonzero, its half-length must be within
the fitter's 0.2-6 cm bounds.
Measurement variation and check distances must be nonnegative; unavailable
check distances can be null. These structural checks do not prove physical
accuracy, environmental uniformity, or compatibility with current corrections.

Missing files are a normal first run. A malformed or unreadable file is left
untouched and ignored as a whole: sensor corrections return to their defaults,
mounting remains unknown, or coil tracking remains unconfigured. Startup exposes
the reason in the relevant sensor or position status message. Older sensor
files missing bias/gains retain zero/unit defaults. Older reference-relative
coil files are left untouched and cannot be used with the absolute-field
solver. Current coil files use format version 2 and a saved map frame.

Sensor correction, mounting, last-tumble log and coil saves use complete-file
replacement. Serialization rejects nonfinite JSON numbers before replacement;
temporary files from failed or obsolete attempts are removed when possible.
This protects each previous file, not consistency across the whole file set or
against independent programs writing the same paths.

`Feed` retains 200 samples. `/stream` sends newer samples and the latest
orientation about 60 times per second, with full status about 20 times per second.
Delivery depends on scheduling and client speed. Each new connection starts
at sequence zero and receives retained history; there are no SSE IDs or
`Last-Event-ID` recovery. The browser plots samples using arrival time, not
acquisition time. Its field drawing reimplements the coil equation for display.

The tracker serves the bench diagrams and original Capstone PNG from
`docs/assets/`. The field and position canvases use the original PNG for the
top of the moving PCB. The placement SVG embeds the same PNG so the board
render also appears when the diagram is opened on its own.

## Verification

From `magnetic-position-tracking/`, run:

```bash
python3 -m unittest
```

Hardware is not required.
Suites cover parsing, tracking/capture, tumble fitting, mounting,
position fitting/paths, HTTP integration, logging, and plots.

The simulator steps idealized motion at 500 Hz. It includes noise, gyro bias,
axis gains, offsets and an optional coil made by the same `Coil` model used in
the solver. It omits hand translation acceleration, general cross-axis magnetic
distortion, realistic temperature/scale drift, background gradients, and real
bus/timestamp behavior. Many integration tests exercise sequential control
operations; passing them does not establish concurrent lifecycle correctness
or physical accuracy. The [November review](trash/architecture-review-2026-11-12.md) records earlier findings.
In particular, simulated axis directions cannot validate their own mapping;
the ICM-20948 axis map comes from its datasheet, section 15.
