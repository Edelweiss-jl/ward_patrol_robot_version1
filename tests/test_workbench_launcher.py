"""Regressions for the lightweight workbench and its Windows launcher."""
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

from tools import launch_windows as launcher


class WorkbenchLauncherTests(unittest.TestCase):
    def test_up_to_date_launch_never_invokes_pip(self):
        with patch.object(launcher, "installed", return_value=True), \
                patch.object(subprocess, "run") as run:
            launcher.ensure_dependencies()
            run.assert_not_called()

    def test_occupied_port_requests_os_assignment(self):
        with patch.object(launcher.socket, "socket") as socket:
            probe = socket.return_value.__enter__.return_value
            probe.bind.side_effect = OSError("in use")
            self.assertEqual(launcher.choose_port(), 0)

    def test_default_engine_without_physics_uses_actual_browser_port(self):
        # A fresh process prevents imports from earlier simulation tests leaking in.
        result = subprocess.run([sys.executable, "-X", "utf8", "-c", """
import os, sys, tempfile
from unittest.mock import patch
from http.server import ThreadingHTTPServer
sys.modules["pybullet"] = None
sys.modules["numpy"] = None
from tools.launch_windows import open_workbench
from ward_patrol_web import server
os.environ.pop("WARD_NO_BROWSER", None)
with tempfile.TemporaryDirectory() as root, patch.object(os, "startfile", create=True) as browser:
    with patch.object(ThreadingHTTPServer, "serve_forever", autospec=True) as serve:
        server.main(["--workspace", root, "--no-mqtt", "--port", "0"], on_ready=open_workbench)
        port = serve.call_args.args[0].server_port
        assert port > 0
        browser.assert_called_once_with(f"http://127.0.0.1:{port}")
"""], cwd=Path(__file__).resolve().parents[1], capture_output=True, encoding="utf-8", timeout=45)
        self.assertEqual(result.returncode, 0, result.stderr)
