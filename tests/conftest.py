"""A --test server on a free port, one per test."""

import threading
import time
from pathlib import Path

import pytest
import requests
from werkzeug.serving import make_server

import sandbox

needs_runner = pytest.mark.skipif(
    not (sandbox.MEDUSA_REPO / ".venv" / "bin" / "python").exists(), reason="no ../MEDUSA/.venv"
)


class Server:
    def __init__(self, root: Path):
        self.root = root
        # Bind first: the config needs the port, and the app needs the config.
        self.http = make_server("127.0.0.1", 0, lambda *a: self.app(*a), threaded=True)
        self.app = sandbox.create_app(root, self.http.server_port).app
        self.url = f"http://127.0.0.1:{self.http.server_port}"
        threading.Thread(target=self.http.serve_forever, daemon=True).start()

    def get(self, path, **kwargs):
        return requests.get(self.url + path, timeout=15, **kwargs)

    def post(self, path, body=None):
        return requests.post(self.url + path, json=body, timeout=15)

    def wait(self, condition, timeout=60):
        """Poll /control/status until condition(status) holds."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            status = self.get("/control/status").json()
            if condition(status):
                return status
            time.sleep(0.2)
        pytest.fail(f"timed out; status {status}, log:\n{self.log()}")

    def log(self) -> str:
        return "\n".join(self.get("/control/logs?n=200").json()["lines"])

    def run_to_end(self, **body) -> str:
        r = self.post("/control/start", body)
        assert r.status_code == 200, r.text
        self.wait(lambda s: not s["running"])
        return self.log()


@pytest.fixture
def server(tmp_path):
    s = Server(tmp_path)
    yield s
    sandbox.stop_experiment(tmp_path)
    s.http.shutdown()
