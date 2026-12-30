"""
The real MEDUSA runner with simulated hardware, for `app.py --test`.

Launched by control_blueprint with MEDUSA's own interpreter, in place of
`python -m medusa_runner`. A "live" run keeps live behaviour (stage timing,
delays, manual interventions, graph history, ELN uploads) but is always built
on medusa.sim, so it can't reach a serial port.
"""

import os
from pathlib import Path

import yaml
from medusa_runner import cli, eln, executor, paths, runner

workdir = Path(os.environ["MEDUSA_WORKDIR"])
config = yaml.safe_load((workdir / "config.yml").read_text())
control = config["control"]


def replace(name: str, value) -> None:
    """Replace a runner constant everywhere it was imported; fail if it no longer exists."""
    if not hasattr(paths, name):
        raise SystemExit(f"sandbox/runner.py is out of date: medusa_runner.paths has no {name}")
    for module in (paths, runner, executor):
        if hasattr(module, name):
            setattr(module, name, value)


# Files shared with the server: ours, not the /tmp ones a real run may be using.
replace("COMPILED_PLAN_PATH", Path(control["compiled_yaml"]))
replace("CURRENT_GRAPH_PATH", Path(control["graph_file"]))
replace("INTERVENTION_REQUEST_PATH", Path(control["intervention_request"]))
replace("INTERVENTION_ACK_PATH", Path(control["intervention_ack"]))
replace("LIVE_COMMAND_PATH", Path(control["command_file"]))
replace("AWAIT_STATE_PATH", Path(control["await_state"]))
replace("RUN_LOCK_PATH", Path(control["run_lock"]))
replace("UPLOAD_PLAN_PATH", workdir / "run" / "compiled_upload.yaml")


def eln_path(path) -> Path:
    """eln.py writes temporary files to literal /tmp paths; keep those in the workspace too."""
    path = Path(path)
    return workdir / "run" / path.name if path.parent == Path("/tmp") else path


eln.Path = eln_path
eln.ELN_EXPERIMENTS_URL = config["eln_url"]
eln.PTH_RANGE_URL = config["pth_url"]

# No route to hardware: live initialisation builds the simulator, and the
# class that opens serial ports is gone.
executor.ActionExecutor.init_live = executor.ActionExecutor.init_sim
executor.Medusa = None
runner.slack_alert = executor.slack_alert = lambda message, logger: logger.info(f"[TEST] Slack: {message}")

if __name__ == "__main__":
    cli.main()
