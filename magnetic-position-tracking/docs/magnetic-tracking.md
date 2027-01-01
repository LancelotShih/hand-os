# Magnetic tracking

Estimates board orientation and calculates measured field minus captured reference field.
No hardware or web imports. Control operations can write through an injected
calibration store.

| File | Public names | Job |
|---|---|---|
| `global_coordinate_field_estimator.py` | `GlobalCoordinateFieldEstimator` | One magnetometer's full set of processing steps: orientation (Madgwick filter and gyroscope zero-rate correction), reference capture, the tumble, and the view sample every `block_samples` readings. `update()` runs in the sensor loop; the other methods are for HTTP threads. |
| `reference_capture.py` | `ReferenceCapture` | Averages gain-scaled magnetometer readings in sensor axes for `CAPTURE_S` at a roughly held pose. GlobalCoordinateFieldEstimator then applies offset and mounting corrections. Restarts if the board turns more than `CAPTURE_MAX_TURN_DEG`. |

- **Used by:** the acquisition loop in `earth_cancel.py` and the HTTP handler.
- **Uses:** orientation, calibration, and geometry.
- **Settings:** `BLOCK_SAMPLES`, `MMC_BLOCK_SAMPLES`, `MAG_LATENCY_S`, `HISTORY_S`,
  `MAX_GAP_S`, `CAPTURE_*`, `RATE_WINDOW_S` in `config.py`.
- **Output:** the view sample and status fields are listed in `docs/architecture.md`.
- **Tests:** `tests/test_tracker.py`, `tests/test_tumble.py`, and
  `tests/test_tracker_lifecycle.py`.

GlobalCoordinateFieldEstimator owns orientation, history, bias, capture, corrections, and field blocks.
Each magnetic reading uses the latest stored IMU pose at or before its
estimated measurement time. Readings without a matching pose are skipped.
Blocks count accepted readings.

Both hardware modes require a coil-off capture. Their `reference_field` represents the ambient field, including Earth
and other steady, uniform contributions. The older coil-at-home workflow
captured the total field with the coil on. The JSON names `predicted` and
`earth` still refer to the captured reference.

The live path corrects and rotates each magnetic reading before averaging.
Capture averages in sensor axes at a roughly held pose, so wobble can bias
the reference. The coil-off residual is published as `error`. Once ambient
is ready and tracking is coil-on, that same subtraction is published as
`coil_field` for the locator.
`offset` is in scaled units: `gains * raw_center`, subtracted after applying gains.
A calibration switch leaves the mounting mapping enabled. Completing a tumble
applies the fit even if its quality flag is false.

Reference, reset/reconnect semantics, optional sample fields and concurrency
limits are specified in [architecture.md](architecture.md). See the
[review](trash/architecture-review-2026-11-12.md) before changing ownership.

Control methods take `_calibration_commit_lock` before `_lock` when both are
needed. Numerical fitting holds neither; persistence holds only the control
lock. `_calibration_revision` identifies the current attempt even if a later
attempt collects identical readings. Never acquire the control lock while
holding the state lock: acquisition uses only the state lock.
