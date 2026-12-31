#!/usr/bin/env python3
"""Subtract a captured reference field at every angle, and track the
ICM-20948 around the coil.  With --mmc, an MMC5983MA runs beside it doing the
same job, so the two magnetometers can be compared.

Run with the system python3 (it has smbus2):
  ./earth_cancel.py                # open http://<this-pi's-ip>:8000
  ./earth_cancel.py --mmc          # with the MMC5983MA as well
  ./earth_cancel.py --pcb          # ICM-20600 + MMC5983MA on switch 0x71, channel 0

Start with the electromagnet OFF. Calibrate the magnetometers if needed,
then measure the ambient field. Switch the coil on and confirm it in the page.
Position uses absolute coil fields and a model-generated lookup table.
After a log made with --mmc: python3 -m magtrack_src.recording.compare data/logs/<name>
See docs/architecture.md for setup, operation, and how it works.
"""

import argparse
import signal
import sys
import threading
from functools import partial

from magtrack_src import config
from magtrack_src.calibration.mounting import with_handedness
from magtrack_src.calibration.store import CalibrationFile, correction_id
from magtrack_src.recording.data_log import DataLog
from magtrack_src.web.feed import Feed
from magtrack_src.position.locate import Locator
from magtrack_src.hardware.mmc5983 import SET_AXES_HANDEDNESS
from magtrack_src.hardware.mmc_loop import MmcReader
from magtrack_src.tracking.pair import Pair
from magtrack_src.hardware.icm_loop import sensor_loop
from magtrack_src.hardware.icm20600 import GYRO_CLIP_DPS, GYRO_FULL_SCALE_DPS
from magtrack_src.hardware.icm20948 import IMU
from magtrack_src.hardware.sensor_pcb import PCB_CHANNELS, SensorPCB
from magtrack_src.web.server import local_ip, make_server
from magtrack_src.tracking.tracker import Tracker

def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("-b", "--bus", type=int, default=config.I2C_BUS)
    p.add_argument("-a", "--address", type=lambda x: int(x, 0),
                   help="IMU address (default: 0x69 with --pcb, 0x68 otherwise)")
    p.add_argument("--mmc-address", type=lambda x: int(x, 0), default=config.MMC_I2C_ADDRESS)
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--pcb", action="store_true", help="track with a muxed ICM-20600 and MMC5983MA")
    mode.add_argument("--mmc", action=argparse.BooleanOptionalAction, default=config.MMC_ON,
                   help=f"run the MMC5983MA beside the ICM-20948 (default: {'on' if config.MMC_ON else 'off'}, "
                        "set by MMC_ON in magtrack_src/config.py)")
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

    open_imu = IMU
    if args.pcb:
        switch = args.switch if args.switch is not None else 0x71
        channel = args.channel if args.channel is not None else PCB_CHANNELS[switch]
        prefix = f"pcb-i2c{args.bus}-0x{switch:02x}-ch{channel}-0x{args.address:02x}-0x{args.mmc_address:02x}"
        calibration = config.CALIBRATION_DIR / prefix
        calibration.mkdir(parents=True, exist_ok=True)
        store = CalibrationFile(calibration / "corrections.json", calibration / "tumble.json",
                                calibration / "mounting.json")
        axes = store.load_axes()
        locator = Locator(calibration / "coil.json", preview=True)
        open_imu = partial(SensorPCB, switch=switch, channel=channel, mmc_address=args.mmc_address)
    else:
        store = CalibrationFile(config.CALIBRATION_FILE, config.TUMBLE_LOG_FILE)
        axes = None
        locator = Locator(config.COIL_FILE)

    offset, bias, gains = store.load()
    if axes is not None:
        corrected_axes = with_handedness(axes, SET_AXES_HANDEDNESS)
        if corrected_axes != axes:
            locator.correct_saved_field_polarity({
                correction_id(offset, gains, axes, applied):
                    correction_id(offset, gains, corrected_axes, applied)
                for applied in (True, False)
            })
            axes = corrected_axes
    tracker = Pair(Tracker(offset, bias, store, gains, axes=axes, fit_mounting=args.pcb,
                           block_samples=config.MMC_BLOCK_SAMPLES if args.pcb else config.BLOCK_SAMPLES,
                           use_calibration=config.ICM_USE_CALIBRATION,
                           mounting_handedness=SET_AXES_HANDEDNESS if args.pcb else 1,
                           require_coil_off=True, map_frame=locator.frame,
                           gyro_clip_dps=GYRO_CLIP_DPS if args.pcb else None, adaptive_tilt=args.pcb,
                           tumble_max_turn_dps=config.TUMBLE_PCB_MAX_TURN_DPS if args.pcb else None),
                   locator=locator, sensor_name="MMC5983MA" if args.pcb else "ICM-20948")
    tracker.icm.message = " ".join(message for message in
                                   (store.load_error, store.mounting_load_error) if message) or None
    if args.mmc and not args.pcb:
        mmc_store = CalibrationFile(config.MMC_CALIBRATION_FILE, config.MMC_TUMBLE_LOG_FILE,
                                    config.MMC_MOUNTING_FILE)
        mmc_offset, _, mmc_gains = mmc_store.load()
        mmc_axes = mmc_store.load_axes()
        if mmc_axes is not None:
            mmc_axes = with_handedness(mmc_axes, SET_AXES_HANDEDNESS)
        tracker = Pair(tracker.icm,
                       Tracker(mmc_offset, bias, mmc_store, mmc_gains, axes=mmc_axes,
                               mounting_handedness=SET_AXES_HANDEDNESS,
                               fit_mounting=True, block_samples=config.MMC_BLOCK_SAMPLES,
                               use_calibration=config.MMC_USE_CALIBRATION, require_coil_off=True),
                       MmcReader(args.bus, args.mmc_address), locator)
        tracker.mmc.message = " ".join(message for message in
                                      (mmc_store.load_error, mmc_store.mounting_load_error) if message) or None
    if not tracker.icm.status()["map_needs_rebuild"]:
        locator.resume_pending_fit()
    feed = Feed()
    log = DataLog(config.LOG_DIR)
    stop = threading.Event()
    server = make_server(args.host, args.port, tracker, feed, log)
    th = threading.Thread(target=sensor_loop, daemon=True,
                          args=(args.bus, args.address, tracker, feed, log, stop),
                          kwargs={"open_imu": open_imu, "timed_mag": args.pcb})
    if args.pcb:
        print(f"Sensor PCB on I²C bus {args.bus}, switch 0x{switch:02x}, channel {channel}"
              f" (IMU 0x{args.address:02x}, magnetometer 0x{args.mmc_address:02x})"
              f", gyro range ±{GYRO_FULL_SCALE_DPS}°/s")
    th.start()
    inference_transmission_th = None
    if transmission_loop is not None:
        inference_transmission_th = threading.Thread(target=transmission_loop, args=(feed, stop), daemon=True)
        inference_transmission_th.start()

    mmc_th = None
    if tracker.reader is not None:
        mmc_th = threading.Thread(target=tracker.reader.run, args=(stop,), daemon=True)
        mmc_th.start()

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
        if mmc_th is not None:
            mmc_th.join(timeout=3.0)
        if log.status()["active"]:              # Ctrl+C mid-log still gives a complete log
            log.stop()
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
