import json
import re
import socket
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from unittest.mock import Mock, patch

from earth_cancel import sensor_loop
from magtrack_src.calibration.store import CalibrationFile
from magtrack_src.config import I2C_RETRY_DELAY_S, MAG_LATENCY_S, MMC_BLOCK_SAMPLES
from magtrack_src.position.global_coordinate_position_estimator import GlobalCoordinatePositionEstimator
from magtrack_src.position.measurements import CoilCalibrationMeasurement
from magtrack_src.recording.data_log import DataLog
from magtrack_src.web.feed import Feed
from magtrack_src.web.server import Handler, PAGE_FILES, make_server
from magtrack_src.tracking.global_coordinate_field_estimator import IDENTITY, GlobalCoordinateFieldEstimator
from tests.sim.sim_board import diagnostic_tracker


class Server(unittest.TestCase):
    def setUp(self):
        self.tracker, self.feed = diagnostic_tracker(), Feed()
        self.dir = tempfile.TemporaryDirectory()
        self.log = DataLog(self.dir.name)
        self.server = make_server("127.0.0.1", 0, self.tracker, self.feed, self.log,
                                  position_estimator=GlobalCoordinatePositionEstimator(), setup_lock=threading.Lock(), sensor_name="ICM-20948")
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.dir.cleanup()

    def get(self, path):
        return urllib.request.urlopen(f"http://127.0.0.1:{self.port}{path}", timeout=3).read()

    def post(self, path, body=None):
        data = json.dumps(body).encode() if body is not None else b""
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}", method="POST", data=data)
        return json.load(urllib.request.urlopen(req, timeout=3))

    def test_tumble_view_reads_last_attempt(self):
        store = CalibrationFile(f"{self.dir.name}/corrections.json", f"{self.dir.name}/tumble.json")
        self.tracker._store = store
        self.assertEqual(json.loads(self.get("/tumble")), {"attempt": None})
        store.log_tumble([(1, 2, 3)], None)
        self.assertEqual(json.loads(self.get("/tumble")),
                         {"attempt": {"points": [[1, 2, 3]], "result": None}})

    def test_old_sensor_specific_routes_return_404(self):
        with self.assertRaises(urllib.error.HTTPError) as old_tumble:
            self.get("/tumble/icm")
        self.assertEqual(old_tumble.exception.code, 404)
        with self.assertRaises(urllib.error.HTTPError) as old_toggle:
            self.post("/calibration/icm/toggle")
        self.assertEqual(old_toggle.exception.code, 404)

    def test_every_page_file_is_served_and_linked(self):
        for path in PAGE_FILES:
            self.assertTrue(self.get(path))
        html = self.get("/").decode()
        for name in re.findall(r'(?:src|href)="([^"]+)"', html):
            self.assertIn("/" + name, PAGE_FILES)

    def test_every_info_button_has_text(self):
        html = self.get("/").decode()
        info = self.get("/info.js").decode()
        keys = re.findall(r'data-info="(\w+)"', html)
        self.assertGreater(len(keys), 15)
        for key in keys:
            self.assertRegex(info, rf"\b{key}: \"")
        self.assertEqual(len(keys), len(set(keys)))

    def test_every_element_the_page_scripts_use_exists(self):
        html = self.get("/").decode()
        scripts = "".join(self.get(path).decode() for path in PAGE_FILES if path.endswith(".js"))
        ids = set(re.findall(r'\bid="([\w-]+)"', html))
        classes = {c for group in re.findall(r'class="([^"]+)"', html) for c in group.split()}
        for name in re.findall(r'\$\("([\w-]+)"\)', scripts):
            self.assertIn(name, ids)
        for name in re.findall(r'(?:part|put)\("([\w-]+)"', scripts):
            self.assertIn(name, classes)
        for name in re.findall(r'\["(trace-[\w-]+)"', scripts):
            self.assertIn(name, classes)

    def test_page_scripts_have_balanced_brackets(self):
        for path in PAGE_FILES:
            if not path.endswith(".js"):
                continue
            text = re.sub(r'"(?:[^"\\\n]|\\.)*"|`[^`]*`|//.*', '""', self.get(path).decode())
            for opening, closing in ("()", "[]", "{}"):
                self.assertEqual(text.count(opening), text.count(closing), (path, opening))

    def test_page_has_one_magnetometer_panel(self):
        html = self.get("/").decode()
        self.assertEqual(html.count('id="sensorpanel"'), 1)
        self.assertEqual(html.count('class="usecal"'), 1)

    def test_only_page_files_are_served(self):
        for path in ("/config.py", "/../config.py", "/page/app.js"):
            with self.assertRaises(urllib.error.HTTPError):
                self.get(path)

    def test_state(self):
        state = json.loads(self.get("/state"))
        self.assertEqual(state["capturing"], "coil_off_ambient")
        self.assertEqual(state["sensor_name"], "ICM-20948")
        self.assertNotIn("mmc", state)
        self.assertIn("orientation_quat", state)
        self.assertEqual(state["pass_ut"], 5.0)

    def test_direct_pcb_controls_and_status(self):
        tracker = GlobalCoordinateFieldEstimator(offset=(0, 0, 0), axes=IDENTITY, block_samples=MMC_BLOCK_SAMPLES)
        locator = GlobalCoordinatePositionEstimator(preview=True)
        self.server.sensor_name = "MMC5983MA"
        self.server.field_estimator = tracker
        self.server.position_estimator = locator
        self.server.setup_lock = threading.Lock()

        state = json.loads(self.get("/state"))
        self.assertEqual(state["sensor_name"], "MMC5983MA")
        self.assertNotIn("mmc", state)
        self.assertFalse(state["finish_ready"])
        self.assertFalse(self.post("/coil/power", {"on": True})["ok"])
        self.assertFalse(self.post("/locate/point", {"x": 3, "y": 4, "z": 5})["ok"])
        self.assertFalse(self.post("/ambient/capture", {"coil_off": False})["ok"])
        self.assertFalse(self.post("/ambient/capture", {"coil_off": True})["ok"])
        self.assertTrue(self.post("/map/axes/capture", {"coil_off": True})["ok"])
        ambient = (12, 23, 34)

        def acquire(start, count, field):
            stop = threading.Event()
            readings = iter(range(start, start + count))

            def read():
                i = next(readings)
                if i == start + count - 1:
                    stop.set()
                return (0, 0, 1), (0, 0, 0), field, i / 100, i / 100

            pcb = Mock()
            pcb.read.side_effect = read
            sensor_loop(lambda: pcb, tracker, locator, self.server.setup_lock, self.feed, self.log, stop, pcb=True)

        acquire(0, 60, ambient)
        state = json.loads(self.get("/state"))
        self.assertTrue(state["ambient_ready"])
        saved_axes = state["locate"]["frame_id"]
        axes_set_at = state["locate"]["axes_set_at"]
        self.assertRegex(axes_set_at, r"^\d{4}-\d{2}-\d{2}T")
        self.assertTrue(self.post("/ambient/capture", {"coil_off": True})["ok"])
        acquire(60, 60, ambient)
        state = json.loads(self.get("/state"))
        self.assertEqual(state["locate"]["frame_id"], saved_axes)
        self.assertEqual(state["locate"]["axes_set_at"], axes_set_at)
        coil_off = self.feed.since(0)[-1]
        self.assertEqual(coil_off["error_ut"], 0.0)
        self.assertIsNone(coil_off["coil_field"])
        self.assertIsNone(coil_off["locate"]["position"])
        self.assertTrue(self.post("/coil/power", {"on": True})["ok"])
        expected = (12, 2, 1)
        coil_field = locator._preview_lookup.coil.field(expected)
        measured_field = tuple(a + b for a, b in zip(ambient, coil_field))
        acquire(120, MMC_BLOCK_SAMPLES, measured_field)
        sample, = self.feed.since(coil_off["seq"])
        self.assertTrue(sample["locate"]["preview"])
        for measured, wanted in zip(sample["locate"]["position"], expected):
            self.assertAlmostEqual(measured, wanted, delta=0.05)
        self.assertTrue(self.post("/locate/point", {"x": 3, "y": 4, "z": 5})["ok"])
        self.assertFalse(self.post("/locate/choose", {"x": 3, "y": 4, "z": 5, "reference_id": "stale"})["ok"])
        capture = {"coil_off": True, "replace_map": True}
        blocked_reset = self.post("/map/axes/capture", capture)
        self.assertFalse(blocked_reset["ok"])
        self.assertIn("Pause tracking", blocked_reset["error"])
        self.assertTrue(json.loads(self.get("/state"))["coil_on"])
        self.assertTrue(self.post("/coil/power", {"on": False})["ok"])
        locator.points.append(CoilCalibrationMeasurement((4, 5, 6), (12, 23, 34), 0.2))
        self.assertFalse(self.post("/map/axes/capture", {"coil_off": True})["ok"])

        self.assertTrue(self.post("/map/axes/capture", capture)["ok"])
        acquire(123, 60, (0, 0, 40))  # Parallel to gravity, so this attempt fails.
        state = json.loads(self.get("/state"))
        self.assertFalse(state["ambient_ready"])
        self.assertEqual(state["locate"]["frame_id"], saved_axes)
        self.assertEqual(state["locate"]["axes_set_at"], axes_set_at)
        self.assertEqual(len(state["locate"]["points"]), 1)

        self.assertTrue(self.post("/map/axes/capture", capture)["ok"])
        acquire(183, 60, ambient)
        state = json.loads(self.get("/state"))
        self.assertTrue(state["ambient_ready"])
        self.assertNotEqual(state["locate"]["frame_id"], saved_axes)
        self.assertEqual(state["locate"]["points"], [])
        self.assertTrue(self.post("/calibration/toggle")["ok"])
        self.assertTrue(self.post("/tumble/start")["ok"])
        self.assertTrue(self.post("/tumble/cancel")["ok"])
        self.assertTrue(self.post("/calibration/reset")["ok"])

    def test_edit_measurement_coordinates_rejects_a_stale_selection(self):
        locator = GlobalCoordinatePositionEstimator()
        self.server.position_estimator = locator
        point = CoilCalibrationMeasurement((1, 2, 3), (12, 22, 35), 0.5)
        locator.points.append(point)
        state = json.loads(self.get("/state"))["locate"]
        edit = {"index": 0, "points_revision": state["points_revision"], "x": 5, "y": 2, "z": 3}
        self.assertTrue(self.post("/locate/edit", edit)["ok"])
        self.assertEqual(locator.points, [point._replace(position_cm=(5, 2, 3))])

        edit["x"] = 7
        result = self.post("/locate/edit", edit)
        self.assertFalse(result["ok"])
        self.assertIn("measurements changed", result["error"])
        self.assertEqual(locator.points[0].position_cm, (5, 2, 3))

    def test_zero_is_gone(self):
        with self.assertRaises(urllib.error.HTTPError):
            self.post("/zero/start")

    def test_calibration_switch(self):
        self.assertTrue(json.loads(self.get("/state"))["calibration_on"])
        self.assertTrue(self.post("/calibration/toggle")["ok"])
        self.assertFalse(json.loads(self.get("/state"))["calibration_on"])

    def test_tumble_buttons(self):
        self.assertFalse(self.post("/tumble/finish")["ok"])
        self.assertTrue(self.post("/tumble/start")["ok"])
        self.assertTrue(json.loads(self.get("/state"))["tumbling"])
        self.assertFalse(self.post("/calibration/toggle")["ok"])
        self.assertFalse(self.post("/tumble/finish")["ok"])      # nothing collected yet
        self.assertTrue(self.post("/tumble/cancel")["ok"])
        self.assertFalse(json.loads(self.get("/state"))["tumbling"])

    def test_reset_button(self):
        self.tracker.offset = (1.0, 2.0, 3.0)
        self.assertTrue(self.post("/calibration/reset")["ok"])
        self.assertFalse(json.loads(self.get("/state"))["have_offset"])

    def test_log_buttons_and_files(self):
        self.assertTrue(self.post("/log/start")["ok"])
        self.assertFalse(self.post("/log/start")["ok"])
        name = json.loads(self.get("/state"))["log"]["name"]
        self.assertTrue(self.post("/log/stop")["ok"])
        self.assertFalse(self.post("/log/stop")["ok"])
        self.assertEqual(json.loads(self.get("/state"))["log"]["last"], name)
        for filename in ("plot.html", "raw.csv", "samples.csv", "info.json"):
            self.assertTrue(self.get(f"/logs/{name}/{filename}"))
        self.assertIn("offset", json.loads(self.get(f"/logs/{name}/info.json")))

    def test_recording_start_disk_failure_returns_json_and_can_be_retried(self):
        with patch.object(self.log, "_new_folder", side_effect=PermissionError("disk denied")):
            result = self.post("/log/start")
        self.assertFalse(result["ok"])
        self.assertIn("disk denied", result["error"])
        status = json.loads(self.get("/state"))["log"]
        self.assertFalse(status["active"])
        self.assertIn("Recording could not start", status["error"])
        self.assertTrue(self.post("/log/start")["ok"])
        self.assertTrue(self.post("/log/stop")["ok"])

    def test_only_log_files_are_served(self):
        self.post("/log/start")
        name = json.loads(self.get("/state"))["log"]["name"]
        self.post("/log/stop")
        for path in (f"/logs/{name}/secret.txt", f"/logs/{name}/../config.py", "/logs/../config.py",
                     f"/logs/{name}/missing.csv", "/logs/none/plot.html"):
            with self.assertRaises(urllib.error.HTTPError):
                self.get(path)

    def test_stream(self):
        self.tracker.update((0, 0, 1), (0, 0, 0), None, 1.0)
        self.feed.push({"r": 1.5})
        with socket.create_connection(("127.0.0.1", self.port), timeout=3) as sock:
            sock.sendall(b"GET /stream HTTP/1.1\r\nHost: x\r\n\r\n")
            data = b""
            orientation = b"event: orientation\ndata: "
            deadline = time.monotonic() + 3
            while not re.search(orientation + rb"[^\n]+\n\n", data) and time.monotonic() < deadline:
                chunk = sock.recv(4096)
                self.assertTrue(chunk, "Stream closed before sending orientation")
                data += chunk
        match = re.search(orientation + rb"([^\n]+)\n\n", data)
        self.assertIsNotNone(match)
        self.assertEqual(json.loads(match[1]), [1.0, 0.0, 0.0, 0.0])
        self.assertIn(b'"r": 1.5', data)
        self.assertEqual(data.split(orientation)[0].count(b"event: status"), 1)


class StreamDisconnects(unittest.TestCase):
    def handler(self):
        handler = Handler.__new__(Handler)
        handler.send_response = Mock()
        handler.send_header = Mock()
        handler.end_headers = Mock()
        handler._state = Mock(return_value={})
        handler.server = Mock()
        handler.server.feed.since.return_value = []
        handler.wfile = Mock()
        return handler

    def test_connection_disconnects_are_handled_during_headers_and_body(self):
        for exception in (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            for phase in ("headers", "body"):
                with self.subTest(exception=exception, phase=phase):
                    handler = self.handler()
                    operation = handler.end_headers if phase == "headers" else handler.wfile.write
                    operation.side_effect = exception("client disconnected")
                    handler._stream()

    def test_unrelated_stream_errors_are_not_hidden(self):
        handler = self.handler()
        handler.wfile.write.side_effect = OSError("unexpected failure")
        with self.assertRaisesRegex(OSError, "unexpected failure"):
            handler._stream()


class FakeIMU:
    """Fails once, then gives a few readings and stops the loop."""
    opened = 0

    def __init__(self, bus, address):
        type(self).opened += 1
        self.left = 3

    def read(self):
        if type(self).opened == 1:
            raise OSError("bus error")
        self.left -= 1
        if self.left == 0:
            self.stop.set()
        return (0.0, 0.0, 1.0), (0.0, 0.0, 0.0), None

    def close(self):
        pass


class StopAfterWait:
    def __init__(self):
        self.stopped = False
        self.waits = []

    def is_set(self):
        return self.stopped

    def wait(self, delay):
        self.waits.append(delay)
        self.stopped = True


class Loop(unittest.TestCase):
    def test_reconnects_and_tells_the_tracker(self):
        stop = threading.Event()
        FakeIMU.stop = stop
        FakeIMU.opened = 0
        tracker, feed = diagnostic_tracker(), Feed()
        with tempfile.TemporaryDirectory() as d:
            th = threading.Thread(target=sensor_loop,
                                  args=(lambda: FakeIMU(1, 0x68), tracker, GlobalCoordinatePositionEstimator(), threading.Lock(), feed, DataLog(d), stop),
                                  kwargs={"pcb": False})
            th.start()
            th.join(5)
        self.assertFalse(th.is_alive())
        self.assertTrue(feed.connected)
        self.assertEqual(FakeIMU.opened, 2)
        self.assertIn("reconnected", tracker.message)

    def test_retry_uses_configured_delay(self):
        with patch("builtins.print"):
            stop = StopAfterWait()
            open_sensor = Mock(side_effect=OSError("bus error"))
            sensor_loop(open_sensor, Mock(), GlobalCoordinatePositionEstimator(), threading.Lock(), Feed(), Mock(), stop, pcb=False)
        self.assertEqual(stop.waits, [I2C_RETRY_DELAY_S])

    def test_legacy_read_uses_host_time_and_configured_magnetic_age(self):
        stop = threading.Event()
        sensor, tracker, locator, log = Mock(), Mock(), Mock(), Mock()
        accel, gyro, field = (0, 0, 1), (0, 0, 0), (12, 23, 34)
        def read():
            stop.set()
            return accel, gyro, field
        sensor.read.side_effect = read
        state = {"reference_id": "ref", "correction_id": "cal", "ambient_ready": True,
                 "coil_on": True, "coil_field": field}
        tracker.status.return_value = state
        tracker.update.return_value = state.copy()
        locator.update.return_value = {"position": [1, 2, 3]}
        feed = Feed()
        with patch("earth_cancel.time.monotonic", return_value=12.5):
            sensor_loop(lambda: sensor, tracker, locator, threading.Lock(), feed, log, stop, pcb=False)
        tracker.update.assert_called_once_with(accel, gyro, field, 12.5, mag_age=MAG_LATENCY_S)
        sample, = feed.since(0)
        self.assertEqual(sample["timestamp_ms"], 12500)
        self.assertEqual(sample["locate"]["position"], [1, 2, 3])
        self.assertNotIn("mmc", sample)
        log.add.assert_called_once_with(12.5, accel, gyro, field, sample)
