"""Operational settings and paths.

Algorithm bounds and visualization constants also exist in their own modules;
changing a setting does not validate the physical assumptions behind it.

Read by every package; nothing else lives here.
"""

from pathlib import Path

HERE = Path(__file__).resolve().parent               # magtrack_src/
DATA_DIR = HERE.parent / "data"                       # everything the program writes
CALIBRATION_DIR = DATA_DIR / "calibration"

# hardware
I2C_BUS = 1
I2C_ADDRESS = 0x68
I2C_RETRY_DELAY_S = 0.5    # wait after an I2C read/open error before reconnecting
MMC_ON = False             # run the MMC5983MA beside the ICM?  Off: position uses only the ICM, and
                           # the ICM gets the whole I2C bus.  ./earth_cancel.py --mmc turns it on for one run
MMC_I2C_ADDRESS = 0x30
ICM_USE_CALIBRATION = True    # start with the tumble's midpoints and corrections applied?
MMC_USE_CALIBRATION = False   # no: SET/RESET already removes the sensor's own offset
MMC_BANDWIDTH_HZ = 800    # shortest conversion, 0.5 ms; slower ones are quieter but smear a turn

# web view
HTTP_HOST = "0.0.0.0"
HTTP_PORT = 8000
PAGE_DIR = HERE / "web" / "page"
GUIDE_ASSETS_DIR = HERE.parent / "docs" / "assets"

# orientation
AHRS_BETA = 0.05          # Madgwick gain: accelerometer's pull on tilt
TILT_RECOVERY_BETA = 0.2
TILT_RECOVERY_MIN_ERROR_DEG = 2.0
TILT_ACCEL_TOLERANCE_G = 0.15
TILT_MOVING_ERROR_DEG = 12.0
TILT_FAST_TURN_DPS = 90.0
TILT_REST_TURN_DPS = 5.0
TILT_REST_ACCEL_CHANGE_G = 0.04
TILT_REST_S = 0.25
MAG_LATENCY_S = 0.012     # AK09916 sample age when read
HISTORY_S = 0.25          # orientation history kept to line up with that age
MAX_GAP_S = 0.2           # a longer pause in the sensor loop can't be integrated

# capturing a reading
CAPTURE_S = 0.3           # time averaged per capture ...
CAPTURE_MIN_MAG = 20      # ... with at least this many magnetometer samples
CAPTURE_MAX_TURN_DEG = 15.0   # only turning further than this restarts a capture

# gyro bias
REST_S = 1.0              # resting this long measures the gyro bias:
REST_SPREAD_DPS = 2.0     # no gyro axis swings more than this ...
REST_MAX_BIAS_DPS = 3.0   # ... or averages more than this (that's a slow turn)

# judging the result
RATE_WINDOW_S = 1.0       # each magnetometer's readings per second is counted over this long
BLOCK_SAMPLES = 5         # interim stream: 20 Hz (5 samples at 100 Hz); 100 Hz is deferred
MMC_BLOCK_SAMPLES = 3     # the same for the MMC5983MA: about the same 50 ms, so the two
                          # are averaged over equal time and neither gets an easier test
PASS_UT = 5.0             # field-comparison and calibration-consistency threshold, uT; not position accuracy
PASS_MIN_TURN_DEG = 30.0  # minimum board rotation from the reference orientation for coil-off comparison scores

# tumble
TUMBLE_PCB_MAX_TURN_DPS = 90.0
TUMBLE_MOTION_SETTLE_S = 0.1
TUMBLE_MIN_POINTS = 500   # magnetometer samples needed, about 6 s
TUMBLE_MAX_POINTS = 12000 # about 2 minutes; past this the readings are thinned
TUMBLE_MIN_COVERAGE = 10 / 26  # detected directions required before Finish is allowed
TUMBLE_COVERAGE_RECOUNT = 25  # samples between coverage updates
TUMBLE_MAX_GAIN = 1.4     # largest allowed axis scale multiplier and reciprocal lower bound
TUMBLE_MIN_SWING_UT = 20.0    # every direction must swing at least this far either way;
                              # Earth's field is 25-65 uT, so noise on a still board can't
TUMBLE_MIN_SWING_RATIO = 0.8  # ... and the smallest swing at least this share of the largest:
                              # a partial turn looks centred, but its swings don't match
TUMBLE_MAX_FIELD_UT = 100.0   # upper plausible ambient-field strength for this calibration

# position: the coil stays on; reference_field includes ambient + coil field at home.
# Positions are cm from the coil's center (0), in the ICM's axes as it sat at home.
LOCATE_RANGE_CM = 15.0    # the board works within this of the coil; the page draws this cube
LOCATE_MIN_POINTS = 4     # calibration points needed before positions appear
LOCATE_POINT_SAMPLES = 20 # view samples averaged per calibration point, about 1 s
LOCATE_POINT_MAX_SPREAD_UT = 3.0  # a point whose reading moves more than this wasn't held still
LOCATE_CENTER_SLACK_CM = 4.0  # the fitted coil's center may sit at most this far from 0, in cm ...
LOCATE_CENTER_GRID_CM = 2.0   # ... looked for first on a grid this fine, then exactly
LOCATE_MAX_MISMATCH_UT = 3.0  # no position if the best one still misses the field by this
LOCATE_PREVIEW_HALF_LENGTH_CM = 2.5
LOCATE_PREVIEW_STRENGTH_UT_CM2 = 21800.0  # about 47 uT at 13 cm broadside
LOCATE_PREVIEW_START_CM = 13.0           # assumed initial side along map +X
LOCATE_PREVIEW_MISMATCH_UT = 8.0

# files
CALIBRATION_FILE = CALIBRATION_DIR / "earth_cancel_offset.json"
TUMBLE_LOG_FILE = CALIBRATION_DIR / "earth_cancel_tumble_log.json"   # last tumble's readings and result
MMC_CALIBRATION_FILE = CALIBRATION_DIR / "earth_cancel_mmc_offset.json"
MMC_TUMBLE_LOG_FILE = CALIBRATION_DIR / "earth_cancel_mmc_tumble_log.json"
MMC_MOUNTING_FILE = CALIBRATION_DIR / "mmc_mounting.json"   # how the chip sits on the board; a fact about
                                                 # the hardware, so Reset calibration keeps it
COIL_FILE = CALIBRATION_DIR / "coil_cal.json"   # calibration points and the fitted coil
LOG_DIR = DATA_DIR / "logs"   # each log gets its own folder in here, named by its start time
