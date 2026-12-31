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

from magtrack_src.calibration.store import CalibrationFile
from magtrack_src.config import I2C_RETRY_DELAY_S
from magtrack_src.position.locate import Locator
from magtrack_src.position.measurements import CoilCalibrationMeasurement
from magtrack_src.recording.data_log import DataLog
from magtrack_src.web.feed import Feed
from magtrack_src.tracking.pair import Pair
from magtrack_src.hardware.icm_loop import sensor_loop
from magtrack_src.hardware.mmc_loop import MmcReader
from magtrack_src.web.server import Handler, PAGE_FILES, make_server
from tests.sim.sim_board import diagnostic_tracker


class Server(unittest.TestCase):
    def setUp(self):
        self.tracker, self.feed = diagnostic_tracker(), Feed()
        self.dir = tempfile.TemporaryDirectory()
        self.log = DataLog(self.dir.name)
        self.server = make_server("127.0.0.1", 0, Pair(self.tracker), self.feed, self.log)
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

    def test_tumble_view_reads_last_attempt_for_selected_sensor(self):
        store = CalibrationFile(f"{self.dir.name}/corrections.json", f"{self.dir.name}/tumble.json")
        self.tracker._store = store
        self.assertEqual(json.loads(self.get("/tumble/icm")), {"attempt": None})
        store.log_tumble([(1, 2, 3)], None)
        self.assertEqual(json.loads(self.get("/tumble/icm")),
                         {"attempt": {"points": [[1, 2, 3]], "result": None}})
        self.assertEqual(json.loads(self.get("/tumble/mmc")), {"attempt": None})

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

    def test_both_sensors_get_the_same_panel(self):
        html = self.get("/").decode()
        self.assertEqual(html.count('<template id="side">'), 1)
        sides = self.get("/sides.js").decode()
        self.assertIn('icm: "ICM-20948"', sides)
        self.assertIn('mmc: "MMC5983MA"', sides)

    def test_only_page_files_are_served(self):
        for path in ("/config.py", "/../config.py", "/page/app.js"):
            with self.assertRaises(urllib.error.HTTPError):
                self.get(path)

    def test_state(self):
        state = json.loads(self.get("/state"))
        self.assertEqual(state["capturing"], "earth")
        self.assertIn("orientation_quat", state)
        self.assertEqual(state["pass_ut"], 5.0)

    def test_edit_measurement_coordinates_rejects_a_stale_selection(self):
        locator = Locator()
        self.server.tracker.locator = locator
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
        self.assertTrue(self.post("/calibration/icm/toggle")["ok"])
        self.assertFalse(json.loads(self.get("/state"))["calibration_on"])
        self.assertFalse(self.post("/calibration/mmc/toggle")["ok"])    # no MMC here

    def test_tumble_buttons(self):
        self.assertFalse(self.post("/tumble/finish")["ok"])
        self.assertTrue(self.post("/tumble/start")["ok"])
        self.assertTrue(json.loads(self.get("/state"))["tumbling"])
        self.assertFalse(self.post("/calibration/icm/toggle")["ok"])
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
                                  args=(1, 0x68, Pair(tracker), feed, DataLog(d), stop, FakeIMU))
            th.start()
            th.join(5)
        self.assertFalse(th.is_alive())
        self.assertTrue(feed.connected)
        self.assertEqual(FakeIMU.opened, 2)
        self.assertIn("reconnected", tracker.message)

    def test_both_sensor_loops_retry_after_the_configured_delay(self):
        for loop_name in ("icm", "mmc"):
            with self.subTest(sensor=loop_name), patch("builtins.print"):
                stop = StopAfterWait()
                open_sensor = Mock(side_effect=OSError("bus error"))
                if loop_name == "icm":
                    sensor_loop(1, 0x68, Mock(), Feed(), None, stop, open_imu=open_sensor)
                else:
                    MmcReader(1, 0x30, open_mmc=open_sensor).run(stop)
                self.assertEqual(stop.waits, [I2C_RETRY_DELAY_S])
                self.assertEqual(stop.waits, [0.5])
