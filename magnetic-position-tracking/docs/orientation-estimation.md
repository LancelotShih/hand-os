# Rotation orientation

How the board is turned, from the gyro and accelerometer only. The coil adds a position-dependent magnetic field, so this implementation does
not use magnetometer readings to estimate orientation.

| File | Public names | Job |
|---|---|---|
| `madgwick.py` | `madgwick_step` | One Madgwick orientation update using the three gyroscope and three accelerometer axes. Gyro in rad/s, accel in any unit. Gain `AHRS_BETA`. |
| `gyro_bias.py` | `GyroRest` | Feeds on every gyro reading. Returns a mean after a sufficiently quiet, low-rate window of `REST_S`; quiet readings are treated as rest but cannot prove the board is still. |

- **Used by:** `tracking/global_coordinate_field_estimator.py`, which owns the quaternion (four numbers representing rotation), gyroscope zero-rate estimate, and orientation history.
- **Settings:** `AHRS_BETA`, `REST_*` in `config.py`.
- **Tests:** `tests/test_tracker.py`.
## Tilt and heading

Legacy mode uses a fixed accelerometer feedback gain. PCB mode suppresses
feedback during fast turns or when acceleration magnitude is too far from
1 g. It also rejects large disagreements with predicted gravity during motion.
Once acceleration is stable, it can increase feedback to recover tilt.
The accelerometer is uncalibrated in both modes.

Live heading comes from integrating the gyro. A compatible coil-off ambient
recapture uses gravity and the ambient magnetic vector to align the current
orientation to the saved map directions. This requires a steady ambient field
and two sufficiently distinct directions. The gyro zero-rate estimator can
learn a slow steady turn, and its windows can span missing readings.

GlobalCoordinateFieldEstimator looks up orientation at its magnetic reading's estimated measurement
time, rather than rotating all readings using the latest quaternion.
