"""The web side: serves the page, streams samples, takes button clicks.

Used by: earth_cancel.py.  Serves web/page/ using the field_estimator, feed and recording log supplied at startup.
"""

import json
import re
import socket
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from magtrack_src.config import GUIDE_ASSETS_DIR, PAGE_DIR, PASS_MIN_TURN_DEG, PASS_UT, TUMBLE_MIN_COVERAGE

PAGE_FILES = {
    "/": (PAGE_DIR / "index.html", "text/html; charset=utf-8"),
    "/index.html": (PAGE_DIR / "index.html", "text/html; charset=utf-8"),
    "/assets/coil-bench-placement.svg": (GUIDE_ASSETS_DIR / "coil-bench-placement.svg", "image/svg+xml"),
    "/assets/sensor-pcb-map-axes.svg": (GUIDE_ASSETS_DIR / "sensor-pcb-map-axes.svg", "image/svg+xml"),
    "/assets/Capstone_Sensor_PCB.png": (GUIDE_ASSETS_DIR / "Capstone_Sensor_PCB.png", "image/png"),
    "/style.css": (PAGE_DIR / "style.css", "text/css; charset=utf-8"),
    "/draw.js": (PAGE_DIR / "draw.js", "text/javascript; charset=utf-8"),
    "/board_view.js": (PAGE_DIR / "board_view.js", "text/javascript; charset=utf-8"),
    "/sweep_view.js": (PAGE_DIR / "sweep_view.js", "text/javascript; charset=utf-8"),
    "/chart.js": (PAGE_DIR / "chart.js", "text/javascript; charset=utf-8"),
    "/field_view.js": (PAGE_DIR / "field_view.js", "text/javascript; charset=utf-8"),
    "/display_axes.js": (PAGE_DIR / "display_axes.js", "text/javascript; charset=utf-8"),
    "/position_view.js": (PAGE_DIR / "position_view.js", "text/javascript; charset=utf-8"),
    "/fit_view.js": (PAGE_DIR / "fit_view.js", "text/javascript; charset=utf-8"),
    "/app.js": (PAGE_DIR / "app.js", "text/javascript; charset=utf-8"),
    "/info.js": (PAGE_DIR / "info.js", "text/javascript; charset=utf-8"),
}
LOG_FILES = {
    "plot.html": "text/html; charset=utf-8",
    "samples.csv": "text/csv; charset=utf-8",
    "raw.csv": "text/csv; charset=utf-8",
    "info.json": "application/json",
}
STREAM_INTERVAL_S = 1 / 60
STATUS_EVERY_TICKS = 3

LOG_PATH = re.compile(r"/logs/([0-9_-]+)/([a-z.]+)")


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass

    def _tracking_status(self):
        s = self.server
        status = s.field_estimator.status()
        return {**status, "sensor_name": s.sensor_name,
                "locate": s.position_estimator.status(), "finish_ready": status["tumble_ready"]}

    def _state(self):
        s = self.server
        return {**self._tracking_status(), "connected": s.feed.connected, "error": s.feed.error,
                "pass_ut": PASS_UT, "pass_min_turn": PASS_MIN_TURN_DEG,
                "tumble_min_coverage": TUMBLE_MIN_COVERAGE, "log": s.log.status()}

    def do_GET(self):
        if self.path in PAGE_FILES:
            path, ctype = PAGE_FILES[self.path]
            self._send(path.read_bytes(), ctype)
        elif self.path == "/state":
            self._send(json.dumps(self._state()).encode(), "application/json")
        elif self.path == "/tumble":
            try:
                data = json.dumps({"attempt": self.server.field_estimator.last_tumble()}, allow_nan=False)
            except (OSError, ValueError) as e:
                data = json.dumps({"error": f"Could not read the saved tumble: {e}"})
            self._send(data.encode(), "application/json")
        elif self.path == "/stream":
            self._stream()
        elif LOG_PATH.fullmatch(self.path):
            self._log_file(*LOG_PATH.fullmatch(self.path).groups())
        else:
            self.send_error(404)

    def _log_file(self, name, filename):
        path = self.server.log.root / name / filename
        if filename in LOG_FILES and path.is_file():
            self._send(path.read_bytes(), LOG_FILES[filename])
        else:
            self.send_error(404)

    def _body(self):
        """The JSON a button sent, or ``{}``."""
        size = int(self.headers.get("Content-Length") or 0)
        if not size:
            return {}
        try:
            body = json.loads(self.rfile.read(size))
        except ValueError:
            raise ValueError("The submitted values could not be read. Check the entries and try again.")
        return body if isinstance(body, dict) else {}

    def _locate_routes(self):
        loc = self.server.position_estimator
        xyz = lambda b: [b.get("x"), b.get("y"), b.get("z")] if all(k in b for k in "xyz") else []
        return {"/ambient/capture": lambda b: self._capture_ambient(b.get("coil_off")),
                "/map/axes/capture": lambda b: self._capture_ambient(
                    b.get("coil_off"), set_new_axes=True, confirm_replace=b.get("replace_map")),
                "/coil/power": lambda b: self._coil_power(b.get("on")),
                "/locate/choose": lambda b: self._choose_position(xyz(b), b.get("reference_id")),
                "/locate/point": lambda b: self._capture_point(xyz(b)),
                "/locate/preview/flip": lambda b: loc.flip_preview_polarity(),
                "/locate/cancel": lambda b: loc.cancel_capture(),
                "/locate/edit": lambda b: loc.edit_point(b.get("index"), xyz(b), b.get("points_revision")),
                "/locate/remove": lambda b: loc.remove_point(int(b.get("index", -1))),
                "/locate/clear": lambda b: loc.clear_points()}

    def do_POST(self):
        t, log = self.server.field_estimator, self.server.log
        with_body = self._locate_routes().get(self.path)
        if with_body is not None:
            try:
                with_body(self._body())
                body = {"ok": True}
            except (ValueError, TypeError, OSError) as e:
                body = {"ok": False, "error": str(e)}
            self._send(json.dumps(body).encode(), "application/json")
            return
        fn = {"/warnings/reconnect/dismiss": t.dismiss_reconnect_warning,
              "/calibration/toggle": self._toggle_calibration,
              "/tumble/start": self._tumble_start, "/tumble/finish": t.tumble_finish,
              "/tumble/cancel": t.tumble_cancel, "/calibration/reset": self._reset_calibration,
              "/log/start": lambda: log.start(self._tracking_status()), "/log/stop": log.stop}.get(self.path)
        if fn is None:
            self.send_error(404)
            return
        try:
            fn()
            body = {"ok": True}
        except (ValueError, OSError) as e:
            body = {"ok": False, "error": str(e)}
        self._send(json.dumps(body).encode(), "application/json")

    def _send(self, data, ctype):
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _stream(self):
        try:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()
            last = 0
            status_tick = 0
            while True:
                events = []
                for sample in self.server.feed.since(last):
                    last = sample["seq"]
                    events.append(f"data: {json.dumps(sample)}\n\n")
                if status_tick == 0:
                    events.append(f"event: status\ndata: {json.dumps(self._state())}\n\n")
                else:
                    orientation = self.server.field_estimator.orientation_quat()
                    events.append(f"event: orientation\ndata: {json.dumps(orientation)}\n\n")
                self.wfile.write("".join(events).encode())
                self.wfile.flush()
                status_tick = (status_tick + 1) % STATUS_EVERY_TICKS
                time.sleep(STREAM_INTERVAL_S)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass


    def _capture_ambient(self, coil_off, *, set_new_axes=False, confirm_replace=False):
        if coil_off is not True:
            raise ValueError("Confirm that the electromagnet is switched off.")
        s = self.server
        with s.setup_lock:
            status = s.field_estimator.status()
            if set_new_axes:
                if status["coil_on"]:
                    raise ValueError("Pause tracking with the coil off before setting new global axes.")
                saved_map = s.position_estimator.status()
                if (saved_map["frame_id"] or saved_map["points"]) and confirm_replace is not True:
                    raise ValueError("Confirm that setting new axes replaces the saved map.")
            elif not status["frame_id"] or status["map_needs_rebuild"]:
                raise ValueError("Set new global axes before measuring ambient.")
            s.field_estimator.capture_reference_field(coil_off_confirmed=True, set_new_axes=set_new_axes)
            s.position_estimator.forget_position()

    def _coil_power(self, on):
        if not isinstance(on, bool):
            raise ValueError("State whether the electromagnet is on or off.")
        s = self.server
        with s.setup_lock:
            status = s.field_estimator.status()
            if on and status["ambient_ready"] and status["frame_id"] != s.position_estimator.status()["frame_id"]:
                raise ValueError("Wait for the new global axes before starting tracking.")
            s.field_estimator.set_coil_power(on)
            if not on:
                s.position_estimator.forget_position()

    def _choose_position(self, position, reference_id):
        status = self.server.field_estimator.status()
        if not status["ambient_ready"] or not status["coil_on"] or reference_id != status["reference_id"]:
            raise ValueError("Tracking setup changed. Finish the coil-off startup and select a current match.")
        self.server.position_estimator.choose_position(position, reference_id)

    def _capture_point(self, position):
        s = self.server
        with s.setup_lock:
            status = s.field_estimator.status()
            if not status["ambient_ready"] or not status["coil_on"]:
                raise ValueError("Finish the coil-off ambient measurement, then switch the coil on and confirm it before recording.")
            s.position_estimator.capture_point(position)

    def _toggle_calibration(self):
        field_estimator = self.server.field_estimator
        field_estimator.set_calibration(not field_estimator.use_calibration)
        self.server.position_estimator.forget_position()

    def _tumble_start(self):
        self.server.position_estimator.forget_position()
        self.server.field_estimator.tumble_start()

    def _reset_calibration(self):
        self.server.position_estimator.forget_position()
        self.server.field_estimator.reset_calibration()


def make_server(host, port, field_estimator, feed, log, *, position_estimator, setup_lock, sensor_name):
    server = ThreadingHTTPServer((host, port), Handler)
    server.daemon_threads = True
    server.position_estimator, server.setup_lock, server.sensor_name = position_estimator, setup_lock, sensor_name
    server.field_estimator, server.feed, server.log = field_estimator, feed, log
    return server


def local_ip():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("8.8.8.8", 80))
        return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        s.close()
