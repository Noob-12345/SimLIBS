"""Multiplexed experiment SSE endpoint tests: GET /api/experiment/events.

Verifies:
  - route exists and returns 200 text/event-stream with a valid token (401 without);
  - initial snapshots for all 7 channels are delivered immediately on one connection;
  - live broadcasts from ENERGYMETER_MANAGER / EXPERIMENT_COORDINATOR arrive as
    tagged frames on the same connection;
  - disconnecting cleanly unsubscribes all 7 manager queues (no leaked subscriptions).
"""
import importlib.util
import json
import os
import socket
import struct
import sys
import threading
import time
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
WEB_DIR = ROOT / "web"
if str(WEB_DIR) not in sys.path:
    sys.path.insert(0, str(WEB_DIR))

EXPECTED_CHANNELS = ["stage", "spectrometer", "andor", "energymeter",
                      "displacement", "one-click", "watch"]


def _read_frames(response, wanted, timeout=10.0):
    """Read SSE data frames until all wanted channels have been seen."""
    deadline = time.monotonic() + timeout
    seen = {}
    while time.monotonic() < deadline:
        line = response.readline()
        if not line:
            break
        text = line.decode("utf-8").strip()
        if not text.startswith("data:"):
            continue
        payload = json.loads(text[5:])
        channel = payload.get("channel")
        if channel in wanted and channel not in seen:
            seen[channel] = payload
        if all(c in seen for c in wanted):
            return seen
    return seen


class ExperimentEventsMuxTests(unittest.TestCase):
    _module = None

    def setUp(self):
        os.environ["SIMLIBS_SESSION_TOKEN"] = "events-mux-test-token"
        if ExperimentEventsMuxTests._module is None:
            spec = importlib.util.spec_from_file_location(
                "events_mux_server", WEB_DIR / "server.py")
            with patch.dict("sys.modules", {"real_backend": Mock()}):
                ExperimentEventsMuxTests._module = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(ExperimentEventsMuxTests._module)
        self.module = ExperimentEventsMuxTests._module
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), self.module.Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.url = "http://127.0.0.1:%d" % self.server.server_port

    def _connect(self, token="events-mux-test-token"):
        request = Request(self.url + "/api/experiment/events",
                          headers={"X-SimLIBS-Token": token})
        return urlopen(request, timeout=10)

    @staticmethod
    def _abort(response):
        """以 RST 方式关闭底层 socket，迫使服务端下一次写出立即失败，
        从而触发 finally 清理订阅（正常 FIN 关闭时小帧写出可能长期不报错）。"""
        try:
            sock = getattr(getattr(response, "fp", None), "raw", None)
            sock = getattr(sock, "_sock", sock)
            if sock is not None:
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER,
                                struct.pack("ii", 1, 0))
        except Exception:
            pass
        try:
            response.close()
        except Exception:
            pass

    def _subscriber_count(self):
        managers = [
            self.module.STAGE_MANAGER,
            self.module.SPECTROMETER_MANAGER,
            self.module.ANDOR_MANAGER,
            self.module.ENERGYMETER_MANAGER,
            self.module.DISPLACEMENT_MANAGER,
            self.module.EXPERIMENT_COORDINATOR,
            self.module.HOT_FOLDER_WATCHER,
        ]
        return [len(getattr(m, "_subscribers", ())) for m in managers]

    def test_missing_token_returns_401(self):
        request = Request(self.url + "/api/experiment/events",
                          headers={"X-SimLIBS-Token": "wrong"})
        try:
            with urlopen(request, timeout=5) as response:
                self.fail("expected HTTP error")
        except HTTPError as exc:
            self.assertEqual(exc.code, 401)

    def test_initial_snapshots_for_all_seven_channels_on_one_connection(self):
        with self._connect() as response:
            self.assertIn("text/event-stream", response.headers["Content-Type"])
            frames = _read_frames(response, EXPECTED_CHANNELS)
            self.assertEqual(sorted(frames.keys()), sorted(EXPECTED_CHANNELS),
                             "all 7 channels must deliver an initial snapshot")
            # stage 通道直接透传原始状态 dict（无需 type 包装），其余通道统一包装为 status。
            for channel in EXPECTED_CHANNELS:
                event = frames[channel]["event"]
                self.assertIsInstance(event, dict)
                if channel != "stage":
                    self.assertEqual(event.get("type"), "status")
            self.assertEqual(frames["one-click"]["event"]["type"], "status")
            self._abort(response)
        self._wait_for_clean_shutdown()
        self.assertEqual(self._subscriber_count(), [0] * 7,
                         "disconnect must unsubscribe all 7 manager queues")

    def test_live_broadcasts_are_multiplexed_on_the_same_connection(self):
        with self._connect() as response:
            frames = _read_frames(response, EXPECTED_CHANNELS)
            self.assertEqual(len(frames), 7)
            # Simulate live updates from two managers mid-stream.
            self.module.ENERGYMETER_MANAGER._broadcast()
            self.module.EXPERIMENT_COORDINATOR._broadcast()
            live = _read_frames(response, ["energymeter", "one-click"])
            self.assertIn("energymeter", live)
            self.assertIn("one-click", live)
            self.assertEqual(live["energymeter"]["event"]["type"], "status")
            self.assertEqual(live["one-click"]["event"]["type"], "status")
            self._abort(response)
        self._wait_for_clean_shutdown()
        self.assertEqual(self._subscriber_count(), [0] * 7,
                         "disconnect must unsubscribe all 7 manager queues")

    def test_unsubscribe_wakes_forwarders_without_leaked_threads(self):
        with self._connect() as response:
            _read_frames(response, EXPECTED_CHANNELS)
            self._abort(response)
        self._wait_for_clean_shutdown()
        self.assertEqual(self._subscriber_count(), [0] * 7,
                         "disconnect must unsubscribe all 7 manager queues")

    def _wait_for_clean_shutdown(self, timeout=14.0):
        """断开 SSE 后，服务端最多 12s 心跳超时才会尝试写出并感知断开，
        随后 finally 清理订阅。等待至超时上限。"""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline and self._subscriber_count() != [0] * 7:
            time.sleep(0.05)


if __name__ == "__main__":
    unittest.main()
