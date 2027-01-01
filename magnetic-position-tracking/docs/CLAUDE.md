# Magnetic Position Tracking

Captures ambient field with the coil off, then estimates position from the
remaining field with the coil on. PCB mode
uses an ICM-20600 for orientation and an MMC5983MA for magnetic tracking.
Legacy ICM-20948 mode is the CLI default and uses its built-in AK09916.
See the [bench guide](user-guide.md) for setup.

Run with the system `python3` on the Pi (stdlib + `smbus2` and `websockets`, no numpy).

```bash
./earth_cancel.py                                        # web page on http://<pi>:8000
python3 -m unittest                                      # hardware-free suite
python3 -m magtrack_src.recording.log_plot data/logs/<name>    # redraw a log's plot.html
```
All commands run from `magnetic-position-tracking/`.

## Map

Read the relevant topic guide linked from the architecture's
[component map](architecture.md#components-and-dependencies) before changing
a package. Each file's docstring says what it does.

| Path | Job |
|---|---|
| `earth_cancel.py` | Entry point: builds every object, starts the threads, serves the page |
| `user-guide.md` | Bench setup, calibration, and tracking |
| `magtrack_src/config.py` | Operational settings and file paths; algorithm/display constants also exist in modules |
| `magtrack_src/validation.py`, `persistence.py` | Shared saved-data checks and complete-file JSON replacement; live owners still control ordering |
| `magtrack_src/hardware/` | The only code that touches I2C: the ICM-20600, ICM-20948, and MMC5983MA drivers, plus their read loops |
| `magtrack_src/geometry/` | Vector and quaternion math on plain tuples |
| `magtrack_src/rotation_orientation/` | Madgwick filter (gyro + accel only), gyro bias measured during rests |
| `magtrack_src/calibration/` | Measured once and saved: magnetometer tumble fit, sensor mounting fit, the JSON store |
| `magtrack_src/tracking/` | The core. `GlobalCoordinateFieldEstimator`: readings in, orientation and the difference between measured and reference fields out. |
| `magtrack_src/position/` | Ambient-subtracted field in map axes to candidate XYZ positions using a coil model fitted to known points |
| `magtrack_src/web/` | HTTP server, sample feed, and the browser page (`page/`) |
| `magtrack_src/recording/` | Logging a run to `data/logs/`, plotting it, scoring it |
| `tests/` | `unittest` suites; `tests/sim/sim_board.py` simulates the board |
| `data/` | Everything the program writes (gitignored except `mmc_mounting.json`) |
| `docs/architecture.md` | Maintained setup, operation, and current behavior: frames, units, ownership, lifecycle, timing and persistence. Read before cross-package changes |

## Import rule

Core numerical packages avoid hardware/web imports. The intended dependency
direction is:

```
web, recording            (top: consume samples and status)
position                  (consumes tracking's samples)
tracking                  (uses orientation + calibration)
orientation, calibration  (use geometry)
hardware, geometry        (bottom)
config                    (any package may read it)
```

`tracking`, `position`, `calibration` and `orientation` never import `hardware` or
`web`, which is why they're testable without the board. `earth_cancel.py` is the
only place that wires layers together. Imports are absolute: `from magtrack_src.tracking.global_coordinate_field_estimator import GlobalCoordinateFieldEstimator`.

Runtime calls are broader than imports: the hardware loop invokes its injected
tracker/locator/log/feed. `GlobalCoordinateFieldEstimator` performs
file I/O through an injected store during controls. `GlobalCoordinatePositionEstimator` combines numerical
calls, live state, workers and persistence; its numerical functions live in
`position/coil_model.py`, `coil_fit.py` and `position_solver.py`. Do not describe tracking as entirely
free of I/O or the sensor loop as nonblocking.

## Facts that are easy to get wrong

- **Magnetometer axis map.** The AK09916 reads in `(x, -y, -z)` of the accel/gyro
  axes (datasheet DS-000189 §15, Figs 12-13), applied in `hardware/icm20948.py`
  `mag_to_body`. The MPU-9250-style `(y, x, -z)` is wrong here. It caused a
  28 µT disagreement before it was fixed. Suspect this first in any fit that
  mixes magnetometer data with gyro or accelerometer data. The simulator shares
  whatever map the code assumes, so tests can't catch a wrong one.
- **Opening the ICM resets the chip.** `IMU()` soft-resets it. If the user's
  server is running (`pgrep -af earth_cancel`), don't open the ICM from another
  process. Reading `/state` and `/stream` over HTTP is safe. Don't stop their
  server without asking.
- **Units:** µT, cm, °/s (gyro, converted to rad/s only inside Madgwick), g, and
  seconds from `time.monotonic()`. Quaternions are `(w, x, y, z)`, vectors are 3-tuples.
- **Frames:** chip axes → board axes (accel/gyro) → saved map axes. Positions
  are in centimeters from the coil center. A compatible coil-off capture uses
  gravity and the ambient field to align to the saved map.
- **Coil power:** the Pi records the operator's confirmation. The tracker captures
  the ambient field with the coil off, then subtracts it during coil-on tracking.
- **Heading can drift:** live heading follows the gyro. At a 50 µT field, one
  degree of rotation error can contribute about 0.87 µT to the field difference.
- **Threads:** the shared acquisition loop, HTTP request threads, and coil-fit
  and save threads. State objects have individual locks, but cross-object controls
  are not atomic and some status fields are unlocked. Live position solving and
  log writes run synchronously on the sensor thread. Keep long fits outside state
  locks and guard against obsolete results before committing them.

## Bench setup

See the [bench guide](user-guide.md) for coil placement, PCB setup, and mapping.
The nominal working target is about 5 mm accuracy within 15 cm of the coil.
Earlier reviews and plans are in [trash](trash/).

## Where to add things

- **A setting:** `config.py`, with a comment saying what it does and its unit.
- **A new sensor:** a driver plus a read loop in `hardware/`, a `GlobalCoordinateFieldEstimator` for it, and
  wire it in `earth_cancel.py`.
- **A new calibration:** the fit goes in `calibration/` (no I/O), saving and loading in
  `calibration/store.py`, and a button route in `web/server.py`.
- **A page card or script:** add it to `web/page/`, list it in `PAGE_FILES` in
  `web/server.py`, and link it from `index.html`. `tests/test_server.py` checks all three,
  and that every element id the scripts use exists.
- **A field in the live sample:** produce it in `tracking/` or `position/`. If it
  should be logged, add a column in `recording/schema.py` `SAMPLE_COLUMNS` and
  the matching value in its `sample_row` function.

## Conventions

Follow the [documentation rules](documentation-rules.md) when writing guides or diagrams.

- Stdlib only (plus `smbus2` in `hardware/` and `websockets` for the laptop stream. ). Plain tuples, no numpy, so it runs on the Pi as is.
- Use **orientation** consistently for 3D rotation. `ambient_field` means the assumed uniform,
  steady background (Earth plus other constant contributions). `reference_field`
  means the corrected field captured with the coil off in the app.
  Keep those concepts distinct. Legacy JSON/CSV keys `earth` and `predicted`
  are compatibility names for the captured reference, not an Earth-only estimate.
- Pure logic stays free of I/O and gets a test against `tests/sim/sim_board.py`.
- Keep bench instructions in the user guide and current system behavior in
  architecture. Topic guides describe local contracts.
- Prioritize human understanding over short labels in the page, help text,
  reports, and documentation. Name the quantity and what it compares. Use
  "angle between measured and reference fields" and "difference between measured
  and reference fields"; reserve "error" for a stated comparison against a model
  or independently known value. Define mathematical terms where they are used.
  Distinguish board rotation, field angles, sensor correction, reference
  measurement, and coil-model calibration. Do not call model sensitivity
  "precision" or imply that a small field mismatch proves position accuracy.
  Use fitted lowest/highest reading, midpoint, half of fitted reading range,
  and axis scale multiplier for calibration values. Help text must describe
  implemented behavior; do not promise planned warnings or controls.
- Run `python3 -m unittest` before committing.
