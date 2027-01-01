# Bench guide

From `magnetic-position-tracking/`, run `./earth_cancel.py --pcb` and open the Pi's
address on port 8000. See [PCB setup](architecture.md#bringing-up-a-sensor-pcb)
for switch and channel selection.

1. If the sensor needs calibration, keep the coil off and open **Sensor calibration**.
   Rotate the PCB slowly through different orientations and save the corrections
   once the app has enough readings. Use **Magnetometer fit** to compare the raw
   and corrected readings. [Magnetometer calibration](magnetometer-calibration.md)
2. With the coil off and the PCB still, click **Measure ambient using saved
   axes** to keep your map. To make a new map, align IMU +X and +Y with the
   ruler grid, then click **Set new global axes**. A successful capture replaces
   the old axes and points. The setup panel shows when the axes were set.
   Turn the coil on and click **Start tracking**. [Map directions and coil placement](architecture.md#position-setup)
3. Measure from the coil center to the active MMC and record points at known
   XYZ coordinates in centimeters. Use different heights. Check the fitted
   map at positions you left out of the fit. [Coil position tracking](coil-position-tracking.md)
4. To capture a run for analysis, start and stop recording from the page.
   [Recording and analysis](recording-and-analysis.md)

[Architecture](architecture.md) describes current behavior and links to the
implementation guides. [Developer conventions](CLAUDE.md) cover code changes.
Earlier reviews and plans are in [trash](trash/).
