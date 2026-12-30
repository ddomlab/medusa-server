"""
Server settings: one YAML file, with every path derived from the data folder.

The data folder (`control.workdir`) holds programs/, graphs/, logs/ and config/.
It is the runner's working directory and can be anywhere; keeping it outside the
code means an update never touches it.
"""

import logging
import os
from pathlib import Path

import yaml

import graph_history

logger = logging.getLogger(__name__)

WORKDIR_ENV_VAR = "MEDUSA_WORKDIR"
DEFAULT_WORKDIR = "~/MEDUSA"
DEFAULT_ELN_URL = "https://eln.ddomlab.org/api/v2/experiments"

# Files the runner and server share. The runner always uses these paths
# (medusa_runner/paths.py), so only the test server, which patches the runner to
# match, may set them to anything else.
SHARED_FILES = {
    "intervention_request": "/tmp/medusa_intervention.json",
    "intervention_ack": "/tmp/medusa_intervention.ack",
    "compiled_yaml": "/tmp/medusa_compiled.yaml",
    "graph_file": "/tmp/current_graph.json",
    "command_file": "/tmp/medusa_live_commands.yaml",
    "await_state": "/tmp/medusa_await_state.json",
    "run_lock": "/tmp/medusa_run.lock",
}


def find_config() -> Path:
    """$MEDUSA_WORKDIR/config/server.yml if it exists, or config.yml in the current folder."""
    workdir = os.environ.get(WORKDIR_ENV_VAR)
    if workdir:
        path = Path(workdir).expanduser() / "config" / "server.yml"
        if path.exists():
            return path
    return Path("config.yml")


class Settings:
    """The config file with defaults filled in. Raises FileNotFoundError if there is no file."""

    def __init__(self, config_path: str | Path | None = None, test_mode: bool = False):
        self.config_path = Path(config_path or find_config()).expanduser()
        self.raw = yaml.safe_load(self.config_path.read_text()) or {}
        self.test_mode = test_mode
        control = self.raw.get("control") or {}
        server = self.raw.get("server") or {}

        self.host = server.get("host", "0.0.0.0")
        self.port = server.get("port", 5000)
        self.debug = server.get("debug", False)

        self.workdir = _path(control.get("workdir") or os.environ.get(WORKDIR_ENV_VAR) or DEFAULT_WORKDIR)
        self.programs_dir = _path(
            control.get("programs_dir") or control.get("tasks_yaml_dir") or self.workdir / "programs"
        )
        self.graphs_dir = _path(control.get("graphs_dir") or self.workdir / "graphs")
        self.config_dir = self.workdir / "config"
        self.graph_history_file = _path(
            control.get("graph_history_file") or self.config_dir / graph_history.HISTORY_FILENAME
        )
        # The program behind the Live Control page: it only waits for commands.
        self.live_program = self.programs_dir / (
            self.raw.get("live_control_yaml") or self.config_dir / "live_control.yaml"
        )
        self.managed_directories = {
            name: _path(path) for name, path in (self.raw.get("managed_directories") or {}).items()
        } or {"programs": self.programs_dir, "graphs": self.graphs_dir, "logs": self.workdir / "logs"}

        # Starting the runner
        self.runner_cmd = control.get("runner_cmd")  # replaces the whole command; used by --test
        self.python_exe = _path(control.get("python_exe") or self.workdir / ".venv" / "bin" / "python")

        # Files only the server uses
        self.pid_file = _path(control.get("pid_file") or "/tmp/medusa_experiment.pid")
        self.stderr_log = _path(control.get("stderr_log") or "/tmp/medusa_experiment.err")
        self.hardware_state = _path(control.get("hardware_state") or "/tmp/medusa_hardware.json")

        self.shared_files = {}
        for key, default in SHARED_FILES.items():
            self.shared_files[key] = _path(control.get(key) or default)
            if not test_mode and self.shared_files[key] != Path(default):
                logger.warning(
                    f"Ignoring control.{key} in {self.config_path}: the runner always uses {default}"
                )
                self.shared_files[key] = Path(default)

        self.eln_api_key_path = _path(self.raw.get("eln_api_key_path") or self.config_dir / "apikey.yaml")
        self.eln_url = self.raw.get("eln_url") or DEFAULT_ELN_URL
        self.pth_dashboard_url = self.raw.get("pth_dashboard_url")
        self.camera = self.raw.get("camera") or {}
        # Address of the editors and live control when they run on their own; see app.py.
        self.apps_url = (self.raw.get("apps_url") or "").rstrip("/")

        # How medusa_deploy.py updates this device.
        self.deploy = self.raw.get("deploy") or {}
        self.deploy_state = self.config_dir / "deploy.json"

    def runner_command(self) -> list[str]:
        """Command that starts the runner; its arguments are appended."""
        return list(self.runner_cmd or [str(self.python_exe), "-m", "medusa_runner"])


def _path(value: str | Path) -> Path:
    return Path(value).expanduser()
