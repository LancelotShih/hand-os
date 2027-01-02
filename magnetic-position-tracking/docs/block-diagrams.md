# Codebase block diagrams

[Download the five-page diagram PDF](assets/magnetic-position-tracking-diagrams.pdf).

Both hardware modes run the same application on the Pi. The diagrams start
with the live path, then show the internals, browser controls, and files.
Arrows show runtime data or control flow.

## 1. Full application

`earth_cancel.py` chooses the hardware, loads saved state, constructs the
services, and starts acquisition and delivery.

```mermaid
flowchart LR
    Legacy["Standalone ICM-20948<br/>Accel, gyro, built-in AK09916"] --> Read["hardware drivers<br/>Shared sensor_loop"]
    PCB["PCB via I²C switch<br/>ICM-20600 + MMC5983MA"] --> Read
    Read --> Track["Global coordinate<br/>field estimator"]
    Track -->|"Completed field sample"| Locate["Global coordinate<br/>position estimator"]
    Locate --> Publish["sensor_loop<br/>Attach position and timestamp"]
    Read -->|"Every raw read"| Log["recording<br/>DataLog"]
    Publish -->|"Completed samples"| Log
    Publish --> Feed["web/feed.py<br/>Recent samples and sequence numbers"]
    Feed --> HTTP["web/server.py<br/>HTTP controls and SSE"]
    HTTP <-->|"Controls, status, live samples"| Browser["Bench browser<br/>Field, calibration, and position views"]
    Feed --> WS["transmission<br/>Optional inference WebSocket"]
    WS --> Receiver["Laptop inference receiver"]
    Log --> Files["raw.csv, samples.csv, info.json"]
    Log --> Plot["log_plot.py<br/>plot.html on stop"]
    Files -->|"Samples for plotting"| Plot
    Plot -->|"Served through HTTP"| Browser
```

The browser confirms when the operator switches the coil. The Pi does not
control coil power. See the [bench guide](user-guide.md) for the workflow.

## 2. From IMU Coordinates to Global XYZ

```mermaid
flowchart LR
    IMU["Timestamped accel and gyro"] --> Pose["rotation_orientation<br/>Gyro bias, Madgwick update, pose history"]
    Raw["Magnetic reading and measurement time"] --> Correct["Apply offset, gains,<br/>and chip-to-board mapping"]
    Cal["calibration<br/>Saved or newly fitted corrections"] --> Correct
    Pose --> Rotate["Rotate into saved map axes<br/>using pose at magnetic sample time"]
    Correct --> Rotate
    Rotate --> Block["Average completed field block<br/>PCB: 3 reads · ICM-20948: 5"]
    Ref["Saved coil-off ambient measurement<br/>expressed in global coordinates"] --> Diff["Rotated measurement − saved coil-off ambient measurement"]
    Block --> Diff
    Diff -->|"Coil off"| Check["Field difference for bench diagnostics"]
    Diff -->|"Ambient ready and coil on"| Scan["FieldLookup<br/>Find and refine model matches"]
    Model["Fitted coil model<br/>or PCB preview"] --> Scan
    Scan --> Branch["Position estimator<br/>Use current matches and prior or chosen branch"]
    Branch --> Result["XYZ, alternate matches,<br/>or reason position is unavailable"]
```

GlobalCoordinateFieldEstimator owns orientation, magnetic corrections, and ambient state. GlobalCoordinatePositionEstimator
checks map and correction IDs before matching. The acquisition loop checks
whether controls invalidated the sample while lookup was running.
See [measurement time](architecture.md#measurement-time) and
[position validity](architecture.md#position-model-and-validity).

## 3. Browser controls and saved calibration

```mermaid
flowchart TD
    UI["Browser controls"] --> HTTP["web/server.py"]
    HTTP -->|"Tumble start, finish, reset"| Tumble["Field estimator collects tumble readings"]
    Tumble --> Fit["calibration<br/>Fit offset, gains, and mounting"]
    Fit --> FieldEstimator["Field estimator<br/>Active corrections and ambient state"]
    Fit --> Store["CalibrationFile<br/>Corrections, last tumble, PCB mounting"]
    Store -->|"Load at startup"| FieldEstimator
    HTTP -->|"Capture ambient or set axes with coil off"| Ref["ReferenceCapture<br/>Capture background and align map directions"]
    Ref --> FieldEstimator
    HTTP -->|"Confirm coil state"| FieldEstimator
    HTTP -->|"Record, edit, or clear points"| PositionEstimator["Position estimator<br/>Map frame, points, and current position"]
    FieldEstimator -->|"Eligible coil field samples"| PositionEstimator
    PositionEstimator -->|"Known XYZ and captured field"| CoilFit["Coil fitting worker<br/>Fit model and build lookup"]
    CoilFit -->|"Install current result"| PositionEstimator
    PositionEstimator --> Map["Saved map JSON"]
    Map -->|"Load at startup"| PositionEstimator
    HTTP -->|"Choose current match"| PositionEstimator
```

For a new map, align the IMU's +X and +Y with the bench grid before starting
**Set new global axes** with the coil off. Hold the board still throughout
the capture. That orientation sets the global X, Y and Z directions. The
setup panel shows the date of that capture. The coil center defines
the position origin. Later captures can recover the saved directions from
gravity and the ambient field. Editing a point changes its entered XYZ
and keeps its captured field for the next fit. See
[calibration](magnetometer-calibration.md) and
[coil position tracking](coil-position-tracking.md).

## 4. Shared support and verification

```mermaid
flowchart LR
    Config["config.py<br/>Hardware defaults, thresholds, paths"] --> Runtime["Application modules"]
    Geo["geometry/vectors.py<br/>Vector, matrix, and quaternion operations"] --> Calc["Orientation, calibration,<br/>tracking, and position math"]
    Validate["validation.py<br/>Check saved and input values"] --> State["Calibration store and position estimator"]
    Persist["persistence.py<br/>Read and atomically replace JSON"] --> State
    Sim["tests/sim<br/>Simulated board and magnetic fields"] --> Suite["Hardware-free unittest suite"]
    Fakes["Fake buses, local HTTP and WebSocket,<br/>temporary files"] --> Suite
    Suite --> Checks["Drivers, calibration, lifecycle,<br/>position, browser contracts, and recordings"]
```

The [component map](architecture.md#components-and-dependencies) links to
each package guide. The simulator exercises the software using a modeled
coil. Physical axis alignment and position accuracy still require bench
measurements.
