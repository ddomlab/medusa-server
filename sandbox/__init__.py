"""
Self-contained test server: `python app.py --test`.

Everything the server normally reaches outside this repo is replaced:

  paths     a throwaway folder seeded from sandbox/seed, instead of /home/medusa and /tmp
  hardware  the real MEDUSA runner, wrapped by sandbox/runner.py to only use simulated drivers
  ELN, PTH  an in-memory fake (sandbox/fakes.py)
  camera    a fake that only remembers whether it is "streaming"
"""

import atexit
import logging
import os
import shutil
import signal
import sys
import tempfile
from pathlib import Path

import yaml

logger = logging.getLogger(__name__)

REPO = Path(__file__).resolve().parent.parent
SEED = Path(__file__).resolve().parent / "seed"
# The runner's repo: checked out next to this one unless $MEDUSA_REPO says otherwise.
MEDUSA_REPO = Path(os.environ.get("MEDUSA_REPO") or REPO.parent / "MEDUSA").expanduser().resolve()


def write_workspace(root: Path, port: int) -> Path:
    """Fill root with everything the server needs, keeping files already there. Returns the config path."""
    if (root / "config" / "server.yml").exists():
        raise SystemExit(f"{root} is a real data folder. Use another folder for the test server.")
    for source in SEED.rglob("*"):
        target = root / source.relative_to(SEED)
        if source.is_file() and not target.exists():
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, target)
    for name in ("logs", "run"):
        (root / name).mkdir(parents=True, exist_ok=True)
    (root / "config" / "apikey.yaml").write_text("ELN_API_KEY: test\n")

    base_url = f"http://127.0.0.1:{port}"
    run = root / "run"
    config = {
        "server": {"host": "127.0.0.1", "port": port, "debug": False},
        "managed_directories": {name: str(root / name) for name in ("programs", "graphs", "logs")},
        "control": {
            "workdir": str(root),
            "programs_dir": str(root / "programs"),
            "runner_cmd": [
                str(MEDUSA_REPO / ".venv" / "bin" / "python"),
                str(Path(__file__).resolve().parent / "runner.py"),
            ],
            "pid_file": str(run / "experiment.pid"),
            "stderr_log": str(run / "experiment.err"),
            "hardware_state": str(run / "hardware.json"),
            "compiled_yaml": str(run / "compiled.yaml"),
            "graph_file": str(run / "graph.json"),
            "command_file": str(run / "live_commands.yaml"),
            "await_state": str(run / "await_state.json"),
            "run_lock": str(run / "run.lock"),
            "intervention_request": str(run / "intervention.json"),
            "intervention_ack": str(run / "intervention.ack"),
        },
        "server_url": base_url,
        "apps_home": str(root / "apps"),
        "device_name": "MEDUSA (test)",
        "home_url": "/",
        "eln_api_key_path": str(root / "config" / "apikey.yaml"),
        "eln_url": f"{base_url}/fake-eln/experiments",
        "pth_url": f"{base_url}/fake-eln/pth",
    }
    config_path = root / "config.yml"
    config_path.write_text(yaml.safe_dump(config, sort_keys=False))
    return config_path


def create_app(root: Path, port: int):
    """A MedusaApp that runs entirely inside root."""
    from app import MedusaApp

    from .fakes import create_camera_blueprint, create_eln_blueprint

    medusa_app = MedusaApp(
        str(write_workspace(root, port)), custom_camera_blueprint=create_camera_blueprint(), test_mode=True
    )
    medusa_app.register_blueprint(create_eln_blueprint(SEED), url_prefix="/fake-eln")
    return medusa_app


def stop_experiment(root: Path) -> None:
    """Stop a simulated run left behind; the runner is detached and would outlive the server."""
    try:
        os.killpg(int((root / "run" / "experiment.pid").read_text()), signal.SIGTERM)
    except (OSError, ValueError):
        pass


def run(directory: str | None, port: int) -> None:
    """Serve until interrupted. Without a directory, uses a temporary one and removes it on exit."""
    if directory:
        root = Path(directory).expanduser().resolve()
    else:
        root = Path(tempfile.mkdtemp(prefix="medusa-test-"))
        atexit.register(shutil.rmtree, root, ignore_errors=True)
    atexit.register(stop_experiment, root)  # runs before the removal above
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))

    medusa_app = create_app(root, port)
    if not (MEDUSA_REPO / ".venv" / "bin" / "python").exists():
        logger.warning(f"No runner environment in {MEDUSA_REPO}: START, COMPILE and SIMULATE will fail")
    logger.info(f"TEST MODE: simulated hardware, fake ELN and camera. Files are in {root}")
    logger.info(f"Open http://127.0.0.1:{port}")
    medusa_app.run()
