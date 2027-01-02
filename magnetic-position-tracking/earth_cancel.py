#!/usr/bin/env python3
"""Track a PCB or legacy ICM-20948 around a coil using coil-off ambient subtraction.

Run with the system python3 (it has smbus2):
  ./earth_cancel.py                # open http://<this-pi's-ip>:8000
  ./earth_cancel.py --pcb          # ICM-20600 + MMC5983MA on switch 0x71, channel 0

Start with the electromagnet OFF. Calibrate the magnetometer if needed,
then measure the ambient field. Switch the coil on and confirm it in the page.
Position uses absolute coil fields and a model-generated lookup table.
See docs/architecture.md for setup, operation, and how it works.
"""

import argparse
import signal
import sys
import threading
import time
from functools import partial

from magtrack_src import config
from magtrack_src.calibration.mounting import with_handedness
from magtrack_src.calibration.store import CalibrationFile, correction_id
from magtrack_src.recording.data_log import DataLog
from magtrack_src.web.feed import Feed
from magtrack_src.position.global_coordinate_position_estimator import GlobalCoordinatePositionEstimator
from magtrack_src.hardware.mmc5983 import SET_AXES_HANDEDNESS
from magtrack_src.hardware.icm20948 import IMU
from magtrack_src.hardware.icm20600 import GYRO_CLIP_DPS, GYRO_FULL_SCALE_DPS
from magtrack_src.hardware.sensor_pcb import PCB_CHANNELS, SensorPCB
from magtrack_src.web.server import local_ip, make_server
from magtrack_src.tracking.global_coordinate_field_estimator import GlobalCoordinateFieldEstimator

def sensor_loop(open_sensor, field_estimator, position_estimator, setup_lock, feed, log, stop, *, pcb):
    """Read the primary sensors and publish each completed field block."""
    first = True
    while not stop.is_set():
        sensor = None
        try:
            sensor = open_sensor()
            feed.connected, feed.error = True, None
            if not first:
                field_estimator.sensor_lost()
            first = False
            while not stop.is_set():
                if pcb:
                    accel, gyro, field, imu_at, measured_at = sensor.read()
                    mag_age = imu_at - measured_at
                else:
                    accel, gyro, field = sensor.read()
                    imu_at = time.monotonic()
                    mag_age = config.MAG_LATENCY_S

                sample = field_estimator.update(accel, gyro, field, imu_at, mag_age=mag_age)
                if sample is not None:
                    locate_sample(sample, field_estimator, position_estimator, setup_lock)
                log.add(imu_at, accel, gyro, field, sample)
                if sample is not None:
                    sample["timestamp_ms"] = int(imu_at * 1000)
                    feed.push(sample)
        except OSError as error:
            feed.connected, feed.error = False, str(error)
            print(f"IMU error ({error}); retrying in {config.I2C_RETRY_DELAY_S:g} s...", file=sys.stderr)
            stop.wait(config.I2C_RETRY_DELAY_S)
        finally:
            if sensor is not None:
                sensor.close()


def locate_sample(sample, field_estimator, position_estimator, setup_lock):
    """Attach the position result while respecting browser setup changes."""
    with setup_lock:
        current = field_estimator.status()
        if not _current_reference(sample, current):
            sample.update(ambient_ready=False, coil_field=None)
        if not current["coil_on"]:
            sample.update(coil_on=False, coil_field=None)
        if sample["ambient_ready"]:
            frame = field_estimator.map_frame()
            if frame is not None:
                position_estimator.configure_frame(frame, replace=True)
    sample["locate"] = position_estimator.update(sample)
    # A browser control can invalidate the reading during lookup.
    current = field_estimator.status()
    if not _current_reference(sample, current) or not current["coil_on"]:
        sample["locate"] = {
            "position": None,
            "why": "Tracking setup changed. Waiting for a new reading.",
            "history_based": False,
            "reconnect_warning": current["reconnect_warning"],
        }


def _current_reference(sample, status):
    return (status["ambient_ready"]
            and sample.get("reference_id") == status["reference_id"]
            and sample.get("correction_id") == status["correction_id"])


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, allow_abbrev=False,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("-b", "--bus", type=int, default=config.I2C_BUS)
    p.add_argument("-a", "--address", type=lambda x: int(x, 0),
                   help="IMU address (default: 0x69 with --pcb, 0x68 otherwise)")
    p.add_argument("--mmc-address", type=lambda x: int(x, 0), default=config.MMC_I2C_ADDRESS)
    p.add_argument("--pcb", action="store_true", help="track with a muxed ICM-20600 and MMC5983MA")
    p.add_argument("--switch", type=lambda x: int(x, 0), choices=PCB_CHANNELS,
                   metavar="{0x71,0x73}", help="PCB switch (default: 0x71)")
    p.add_argument("--channel", type=int, choices=range(8), help="PCB switch channel (defaults: 0 on 0x71, 1 on 0x73)")
    p.add_argument("--host", default=config.HTTP_HOST)
    p.add_argument("--port", type=int, default=config.HTTP_PORT)
    args = p.parse_args(argv)
    if not args.pcb and (args.switch is not None or args.channel is not None):
        p.error("--switch and --channel require --pcb")
    if args.address is None:
        args.address = 0x69 if args.pcb else config.I2C_ADDRESS

    try:
        from magtrack_src.transmission.inference_server_transmission import transmission_loop
    except ModuleNotFoundError as error:
        if error.name not in {"websockets", "websockets.asyncio", "websockets.asyncio.server"}:
            raise
        transmission_loop = None
        print("Inference streaming requires websockets>=14. Starting bench tracking without it.",
              file=sys.stderr)

    def _on_sigterm(*_):
        raise KeyboardInterrupt
    signal.signal(signal.SIGTERM, _on_sigterm)

    if args.pcb:
        switch = args.switch if args.switch is not None else 0x71
        channel = args.channel if args.channel is not None else PCB_CHANNELS[switch]
        prefix = f"pcb-i2c{args.bus}-0x{switch:02x}-ch{channel}-0x{args.address:02x}-0x{args.mmc_address:02x}"
        calibration = config.CALIBRATION_DIR / prefix
        calibration.mkdir(parents=True, exist_ok=True)
        store = CalibrationFile(calibration / "corrections.json", calibration / "tumble.json",
                                calibration / "mounting.json")
        axes = store.load_axes()
        coil_map_path = calibration / "coil.json"
        open_sensor = partial(SensorPCB, args.bus, args.address, switch=switch,
                           channel=channel, mmc_address=args.mmc_address)
    else:
        store = CalibrationFile(config.CALIBRATION_FILE, config.TUMBLE_LOG_FILE)
        axes = None
        coil_map_path = config.COIL_FILE
        open_sensor = partial(IMU, args.bus, args.address)

    try:
        position_estimator = GlobalCoordinatePositionEstimator(coil_map_path, preview=args.pcb)
    except ValueError as error:
        p.exit(1, f"{error}\n")

    offset, bias, gains = store.load()
    if axes is not None:
        corrected_axes = with_handedness(axes, SET_AXES_HANDEDNESS)
        if corrected_axes != axes:
            position_estimator.correct_saved_field_polarity({
                correction_id(offset, gains, axes, applied):
                    correction_id(offset, gains, corrected_axes, applied)
                for applied in (True, False)
            })
            axes = corrected_axes
    field_estimator = GlobalCoordinateFieldEstimator(
        offset, bias, store, gains,
        axes=axes,
        fit_mounting=args.pcb,
        block_samples=config.MMC_BLOCK_SAMPLES if args.pcb else config.BLOCK_SAMPLES,
        use_calibration=config.ICM_USE_CALIBRATION,
        mounting_handedness=SET_AXES_HANDEDNESS if args.pcb else 1,
        require_coil_off=True,
        map_frame=position_estimator.frame,
        gyro_clip_dps=GYRO_CLIP_DPS if args.pcb else None,
        adaptive_tilt=args.pcb,
        tumble_max_turn_dps=config.TUMBLE_PCB_MAX_TURN_DPS if args.pcb else None,
    )
    field_estimator.message = " ".join(message for message in
                                      (store.load_error, store.mounting_load_error) if message) or None
    if not field_estimator.status()["map_needs_rebuild"]:
        position_estimator.resume_pending_fit()
    feed = Feed()
    log = DataLog(config.LOG_DIR)
    stop = threading.Event()
    setup_lock = threading.Lock()
    sensor_name = "MMC5983MA" if args.pcb else "ICM-20948"
    server = make_server(args.host, args.port, field_estimator, feed, log,
                         position_estimator=position_estimator, setup_lock=setup_lock, sensor_name=sensor_name)
    th = threading.Thread(target=sensor_loop, daemon=True,
                          args=(open_sensor, field_estimator, position_estimator, setup_lock, feed, log, stop),
                          kwargs={"pcb": args.pcb})
    if args.pcb:
        print(f"Sensor PCB on I²C bus {args.bus}, switch 0x{switch:02x}, channel {channel}"
              f" (IMU 0x{args.address:02x}, magnetometer 0x{args.mmc_address:02x})"
              f", gyro range ±{GYRO_FULL_SCALE_DPS}°/s")
    th.start()
    inference_transmission_th = None
    if transmission_loop is not None:
        inference_transmission_th = threading.Thread(target=transmission_loop, args=(feed, stop), daemon=True)
        inference_transmission_th.start()

    ip = local_ip() if args.host in ("0.0.0.0", "::") else args.host
    print(f"Magnetic field and position tracking:  http://{ip}:{args.port}   (Ctrl+C to stop)")
    print("Switch the electromagnet OFF. Rest the board, then click Measure ambient field with coil off.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print()
    finally:
        stop.set()
        th.join(timeout=3.0)
        if inference_transmission_th is not None:
            inference_transmission_th.join(timeout=3.0)
        if log.status()["active"]:              # Ctrl+C mid-log still gives a complete log
            log.stop()
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
