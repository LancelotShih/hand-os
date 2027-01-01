# Magnetometer calibration

Calculations for magnetometer correction and sensor mounting alignment. Results
are saved to `data/calibration/` through `store.py`; the fitting functions only
calculate values. Operating instructions and measurement definitions are in the
[architecture](architecture.md#magnetometer-calibration).

| File | Public names | Job |
|---|---|---|
| `tumble.py` | `Tumble`, `fit_tumble`, `coverage`, `fit_ellipsoid`, `midpoint_and_swing`, `spread_95` | Each magnetometer axis's midpoint and stretch, from a tumble |
| `mounting.py` | `fit_axes` | Which way a magnetometer's axes point on the board, from the same tumble |
| `store.py` | `CalibrationFile` | Loads and saves both, plus the gyro bias and the last tumble's raw readings |

## Rotation calibration (`tumble.py`)

The ambient field is assumed to have the same magnitude and direction at every
position covered and to stay steady throughout the tumble. It includes Earth
plus any other uniform, steady background contribution. Turning the sensor
changes its measured components, not that physical field. With the coil off,
a perfect magnetometer's tumble readings would sit on a ball centred on zero. A real one's
ball is off-centre, and squashed a little along some axes. Fitting that shape gives
each axis's midpoint and how much to stretch it (`gains` in the code). This uses only
the magnetometer, never the gyro, so gyro error can't spoil it.

The calculation needs readings collected with the board turned through many
orientations. This rotation procedure is called a tumble in the code. Partial turns leave
most of the ball empty. So the tumble counts which of **26 directions** the field
has passed through: the 6 faces, 12 edges and 8 corners of a cube around the chip
(a 3×3×3 grid minus its centre). **Calculate and save corrections** unlocks at 10 of 26
and at least 500 accepted readings. Coverage starts counting when the smallest
observed axis half-range is at least 20 µT and at least 80% of the largest
axis half-range. This keeps noise or a sweep dominated by one axis from
counting as broad coverage. In PCB mode, a bias-corrected gyro magnitude
above 90°/s rejects magnetic readings until 0.1 s after the last above-threshold
gyro reading.

## Mounting (`mounting.py`)

**Mounting means which way a magnetometer's x, y and z point compared with the
gyro's x, y and z.** The tracker turns each magnetometer reading using the gyro's
idea of how the board turned. That only works if both sensors agree on what "x" means.
If the magnetometer is turned 90° from the gyro, the same turn moves its readings
the wrong way, and the error doesn't cancel.

- **ICM-20948:** its magnetometer is built into the same chip. The datasheet gives
  the exact mapping, `(x, −y, −z)`, and it's hard-coded in `hardware/icm20948.py`.
  The fit still runs on the ICM, but its result is only shown, as "Estimated sensor mounting tilt". The implementation assumes the fixed axis map is sufficient; this
  displayed fit is a diagnostic, not an independent measurement of the actual mounting.
- **MMC5983MA:** PCB mode fits and applies the board-mounted MMC-to-IMU transform.

How it's measured: the ambient vector is assumed fixed throughout the tumble. With the right mounting, every tumble
reading, turned back by the gyro's orientation at that moment, points the same way.
`fit_axes` evaluates the quarter-turn layouts with the sensor's required
handedness, then fine-tunes the best layout to include the tilt.

- **Saved in:** PCB mode uses the endpoint-specific `mounting.json` under
  `data/calibration/`.
  **Clear sensor calibration** keeps the mounting file.
- **Field polarity.** Turning alone can't distinguish a layout from its exact
  opposite. The MMC5983MA's SET-polarity axes are left-handed, so its fitted
  transform to the ICM frame changes handedness. At load time, older MMC
  alignments with the opposite overall sign are corrected.
- **Weak point:** unlike the tumble fit, this trusts the gyro through the whole
  tumble, so orientation-estimation errors affect the result ([November critique](trash/critique-2026-11-03.md), point 6).
- **Only applied to the MMC.** The current tumble still computes this diagnostic
  in standalone ICM-20948 mode.

## Inspecting the fit

Under the sensor's **Magnetometer fit** panel, click **Load last tumble**.
Drag the 3D plot or focus it and use the arrow keys to rotate. The raw
readings and fitted ellipsoid appear in orange with a solid outline. The
corrected readings and sphere appear in green with a dashed outline.
Both share the same axes, origin and scale. Use the selector to isolate
either set. The colored squares mark the fitted centers.
The correction is `corrected[i] = (raw[i] - center[i]) * gain[i]`.
A failed fit still shows the saved input samples when available.
The plots show the last saved attempt and refresh on request. The samples do
not travel in the live stream.

## Which results are applied and saved

The ellipsoid is axis-aligned: no cross-axis terms are fitted. Its three radii
are scaled to their own average, so absolute field scale is not independently
calibrated. `spread_after_ut` is the 95th-percentile absolute deviation from
the mean corrected field magnitude on the same samples used for fitting. It does not establish direction or position
accuracy. `passed` is diagnostic; the tracker currently applies a fitted result
even when false.

`CalibrationFile` saves `offset = gains * raw_center`, for subtraction after
gain application. The saved gyroscope zero-rate estimate (`bias`) is the value at calibration
completion. Later automatic estimates are not written after every quiet interval.
`store.py` validates complete correction records and mounting matrices before
returning them. It exposes rejected-file reasons through `load_error` and
`mounting_load_error`; the entry point puts these in sensor status at startup.
Shared `validation.py` contains numeric/shape checks and `persistence.py` owns
JSON serialization and complete-file replacement. File formats, compatibility,
and limits are specified in the architecture's
[persistence section](architecture.md#persistence-streaming-and-reproducibility).

The ambient field can include a uniform contribution other than Earth. Its
strength must still fit the configured tumble range (20-100 uT by default).
Those bounds are checks on plausible calibration data; passing them does not
identify the source of the field or verify uniformity across the working area.

## Links

- **Used by:** `tracking/global_coordinate_field_estimator.py` (runs the tumble and applies the results), and
  `earth_cancel.py` (loads saved files at startup).
- **Settings:** `TUMBLE_*`, `PASS_UT`, file paths in `config.py`.
- **Tests:** `tests/test_tumble.py`, `tests/test_magnetometer.py` for mounting, and
  `tests/test_saved_calibration.py` for validation and write failures.
- **Saved files:** see [architecture.md](architecture.md#persistence-streaming-and-reproducibility).
