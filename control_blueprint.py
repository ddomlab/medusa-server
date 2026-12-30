"""
MEDUSA experiment process control blueprint.

Endpoints:
  POST /control/start   {"yaml_file": "name.yaml"}  — launch experiment
                        {"live_session": true}      — launch the live-control program
  GET  /control/graph-check?yaml_file=name.yaml      — last-used-graph comparison
  POST /control/stop                                 — stop running experiment
  GET  /control/status                               — check if running
  POST /control/command — append raw actions to the live-session command file
  GET  /control/command — list actions sent to the live session
"""

import json
import os
import re
import shutil
import signal
import subprocess
import threading
import time
import logging
from datetime import datetime, timezone
from pathlib import Path

import yaml
from flask import Blueprint, jsonify, request

import graph_history
import versions
from run_lock import RunLocked, run_lock
from settings import WORKDIR_ENV_VAR, Settings

logger = logging.getLogger(__name__)


def create_blueprint(settings: Settings):
    bp = Blueprint("control", __name__)

    workdir = settings.workdir
    programs_dir = settings.programs_dir
    graphs_dir = settings.graphs_dir
    # Written by the runner after every live run (see
    # MEDUSA/src/medusa_runner/graph_history.py); read here to warn before launch.
    graph_history_file = settings.graph_history_file

    pid_file = settings.pid_file
    start_file = pid_file.with_suffix(".start")
    stderr_log = settings.stderr_log
    hardware_state = settings.hardware_state
    intervention_request = settings.shared_files["intervention_request"]
    intervention_ack = settings.shared_files["intervention_ack"]
    compiled_yaml = settings.shared_files["compiled_yaml"]
    graph_file = settings.shared_files["graph_file"]
    command_file = settings.shared_files["command_file"]
    await_state = settings.shared_files["await_state"]

    # Read once: this is the code the server is running, even if the checkout is updated later.
    server_versions = json.dumps(versions.collect_versions())

    def _runner_env() -> dict[str, str]:
        return {
            **os.environ,
            WORKDIR_ENV_VAR: str(workdir),
            versions.SERVER_VERSIONS_ENV_VAR: server_versions,
        }

    # ------------------------------------------------------------------ helpers

    def _runner_missing() -> str | None:
        """Why the runner can't be started, or None if its Python is there."""
        executable = settings.runner_command()[0]
        if shutil.which(executable):
            return None
        return (
            f"runner Python not found: {executable}. Set control.python_exe in {settings.config_path} "
            "to the Python that has medusa-runner installed"
        )

    def _add_live_program() -> None:
        """Have the runner add its default live program to the data folder."""
        try:
            subprocess.run(
                [*settings.runner_command(), "--init"],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                env=_runner_env(),
                timeout=60,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            logger.warning(f"Could not add default settings to {workdir}: {exc}")

    if problem := _runner_missing():
        logger.warning(f"Experiments can't be started: {problem}")

    def _read_pid() -> int | None:
        try:
            return int(pid_file.read_text().strip())
        except (FileNotFoundError, ValueError):
            return None

    def _is_running(pid: int | None) -> bool:
        if pid is None:
            return False
        try:
            os.kill(pid, 0)
            return True
        except ProcessLookupError:
            return False
        except PermissionError:
            return True  # exists but not ours to signal

    def _resolve_graph(yaml_path: Path, graph_override: str = "") -> tuple[str | None, Path | None]:
        """Graph layout name and file path a program would run with.

        Mirrors the runner: `metadata.graph_layout` unless overridden, resolved
        inside the workdir's graphs/ directory, with a fallback to the bare
        filename for legacy values like 'config/10Valve.json'.
        """
        graph_layout = graph_override or None
        if graph_layout is None:
            try:
                cfg = yaml.safe_load(yaml_path.read_text()) or {}
                graph_layout = (cfg.get("metadata") or {}).get("graph_layout")
            except (OSError, yaml.YAMLError) as exc:
                logger.warning(f"Could not read graph_layout from {yaml_path}: {exc}")
                return None, None
        if not graph_layout:
            return None, None
        candidate = graphs_dir / graph_layout
        if not candidate.exists():
            legacy = graphs_dir / Path(graph_layout).name
            if legacy.exists():
                return graph_layout, legacy
        return graph_layout, candidate

    def _graph_check(yaml_path: Path, graph_override: str = "") -> dict:
        """Compare the graph a program is about to use with its last recorded one."""
        graph_layout, graph_path = _resolve_graph(yaml_path, graph_override)
        result = graph_history.check(graph_history_file, yaml_path.name, graph_layout, graph_path)
        result["message"] = graph_history.describe(result)
        return result

    def _reaper(proc: subprocess.Popen):
        """Daemon thread: reaps zombie and removes PID/start files when process exits."""
        proc.wait()
        pid_file.unlink(missing_ok=True)
        start_file.unlink(missing_ok=True)
        logger.info(f"Experiment process {proc.pid} exited (rc={proc.returncode})")

    # ----------------------------------------------------------------- routes

    @bp.route("/start", methods=["POST"])
    def start_experiment():
        data = request.get_json(silent=True) or {}
        live_session = data.get("live_session") is True
        yaml_file = settings.live_program.name if live_session else data.get("yaml_file", "").strip()
        graph_override = data.get("graph_override", "").strip()
        if not yaml_file:
            return jsonify({"error": "yaml_file is required"}), 400

        eln_id = data.get("eln_id")
        if eln_id is not None and (not isinstance(eln_id, int) or eln_id < 1):
            return jsonify({"error": "eln_id must be a positive integer"}), 400

        # optional RNG seed, forwarded to the runner's --seed flag
        seed = data.get("seed")
        if seed is not None and (isinstance(seed, bool) or not isinstance(seed, int)):
            return jsonify({"error": "seed must be an integer"}), 400

        # launch mode: live (default), dry_run (--dry-run), or sim (--sim)
        mode = str(data.get("mode", "live")).replace("-", "_")
        if mode not in ("live", "dry_run", "sim"):
            return jsonify({"error": f"invalid mode: {mode!r} (use live, dry_run, or sim)"}), 400

        # optional step filter, forwarded to the runner's --steps flag;
        # each entry is "N" or "N:M" ('-' works in place of ':'), matching
        # the Step X/Y numbers in the log
        steps = data.get("steps")
        if steps is not None:
            if isinstance(steps, str):
                steps = steps.split()
            if not isinstance(steps, list) or not steps:
                return jsonify({"error": "steps must be a non-empty list of ranges"}), 400
            for s in steps:
                if not isinstance(s, str) or not re.fullmatch(r"\d+([:-]\d*)?|[:-]\d+", s):
                    return jsonify(
                        {"error": f"invalid step range: {s!r} (use N, N:M, N:, or :M; - = :)"}
                    ), 400
        if not isinstance(graph_override, str):
            return jsonify({"error": "graph_override must be a string"}), 400

        pid = _read_pid()
        if _is_running(pid):
            return jsonify({"error": "experiment already running", "pid": pid}), 409
        try:
            with run_lock(settings.shared_files["run_lock"]):
                pass  # free; the runner takes it for the whole run
        except RunLocked as exc:
            return jsonify({"error": str(exc)}), 409

        if problem := _runner_missing():
            return jsonify({"error": problem}), 500

        yaml_path = settings.live_program if live_session else programs_dir / yaml_file
        if live_session and not yaml_path.exists():
            _add_live_program()
        if not yaml_path.exists():
            return jsonify({"error": f"yaml file not found: {yaml_path if live_session else yaml_file}"}), 404

        # Guard against running a protocol against an unexpected machine graph.
        # The user acknowledges once per launch by re-posting with ack_graph.
        check = _graph_check(yaml_path, graph_override)
        if check["changed"] and not data.get("ack_graph"):
            return jsonify(
                {
                    "error": check["message"],
                    "reason": "graph_changed",
                    "graph_check": check,
                }
            ), 409

        cmd = [*settings.runner_command(), str(yaml_path), "--yes"]
        if eln_id is not None:
            cmd.append(f"--eln={eln_id}")
        if steps is not None:
            cmd += ["--steps", *steps]
        if seed is not None:
            cmd += ["--seed", str(seed)]
        if mode == "dry_run":
            cmd.append("--dry-run")
        elif mode == "sim":
            cmd.append("--sim")
        if graph_override != "":
            cmd += ["--graph-override", str(graph_override)]

        try:
            log_fh = open(stderr_log, "w")
            proc = subprocess.Popen(
                cmd,
                stdin=subprocess.DEVNULL,
                stdout=log_fh,
                stderr=log_fh,
                start_new_session=True,  # detach from terminal; survives server restart
                cwd=str(workdir),
                env=_runner_env(),
            )
            log_fh.close()  # parent's fd copy can close; child keeps its own

            now = datetime.now(timezone.utc).isoformat()
            pid_file.write_text(str(proc.pid))
            start_file.write_text(now)
            threading.Thread(target=_reaper, args=(proc,), daemon=True).start()

            logger.info(f"Started experiment pid={proc.pid} yaml={yaml_file} mode={mode}")
            return jsonify(
                {
                    "status": "started",
                    "pid": proc.pid,
                    "yaml_file": yaml_file,
                    "started_at": now,
                    "mode": mode,
                    "graph_check": check,
                }
            )

        except Exception as exc:
            logger.error(f"Failed to start experiment: {exc}")
            return jsonify({"error": str(exc)}), 500

    @bp.route("/graph-check", methods=["GET"])
    def graph_check():
        """Pre-flight: is this program about to use a different graph than last time?

        Query params: yaml_file (required), graph_override (optional).
        """
        yaml_file = (request.args.get("yaml_file") or "").strip()
        if not yaml_file:
            return jsonify({"error": "yaml_file is required"}), 400
        yaml_path = programs_dir / yaml_file
        if not yaml_path.exists():
            return jsonify({"error": f"yaml file not found: {yaml_file}"}), 404
        return jsonify(_graph_check(yaml_path, (request.args.get("graph_override") or "").strip()))

    @bp.route("/stop", methods=["POST"])
    def stop_experiment():
        pid = _read_pid()
        if not _is_running(pid):
            pid_file.unlink(missing_ok=True)
            return jsonify({"status": "not_running"})

        try:
            pgid = os.getpgid(pid)
        except ProcessLookupError:
            pid_file.unlink(missing_ok=True)
            return jsonify({"status": "not_running"})

        # Graceful shutdown first
        try:
            os.killpg(pgid, signal.SIGTERM)
        except ProcessLookupError:
            pid_file.unlink(missing_ok=True)
            return jsonify({"status": "not_running"})

        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            if not _is_running(pid):
                break
            time.sleep(0.25)

        if _is_running(pid):
            try:
                os.killpg(pgid, signal.SIGKILL)
                logger.warning(f"SIGKILL sent to pgid={pgid} (pid={pid})")
            except ProcessLookupError:
                pass

        pid_file.unlink(missing_ok=True)
        start_file.unlink(missing_ok=True)
        logger.info(f"Stopped experiment pid={pid}")
        return jsonify({"status": "stopped", "pid": pid})

    @bp.route("/continue", methods=["POST"])
    def continue_experiment():
        if not intervention_request.exists():
            return jsonify({"error": "no intervention pending"}), 409
        intervention_ack.touch()
        return jsonify({"status": "continued"})

    @bp.route("/command", methods=["POST"])
    def send_command():
        """Append raw actions to the live-session command file.

        While the runner is inside an `await_command` loop it polls this file
        (a YAML list of raw actions) and executes new entries as they appear;
        `- action: exit_await_command` ends the loop. The file path is the
        contract with the runner, which deletes the file on loop entry.

        Body: a single action mapping, a list of them, or {"actions": [...]}.
        """
        data = request.get_json(silent=True)
        if isinstance(data, dict):
            actions = data["actions"] if "actions" in data else [data]
        else:
            actions = data
        if not isinstance(actions, list) or not actions:
            return jsonify({"error": 'body must be an action, a list of actions, or {"actions": [...]}'}), 400
        for act in actions:
            if (
                not isinstance(act, dict)
                or not isinstance(act.get("action"), str)
                or not act["action"].strip()
            ):
                return jsonify(
                    {"error": f"each entry must be a mapping with an 'action' name, got: {act!r}"}
                ), 400

        if not _is_running(_read_pid()):
            return jsonify({"error": "no experiment running to receive commands"}), 409

        try:
            # One append-mode write keeps the file a valid YAML list even if
            # the runner's poll reads it mid-update.
            with open(command_file, "a") as f:
                f.write(yaml.safe_dump(actions, sort_keys=False))
        except OSError as exc:
            logger.error(f"Failed to write command file: {exc}")
            return jsonify({"error": str(exc)}), 500

        logger.info(f"Queued {len(actions)} live command(s): {[a['action'] for a in actions]}")
        return jsonify({"status": "queued", "queued": len(actions)})

    @bp.route("/command", methods=["GET"])
    def command_queue():
        """Actions sent to the live session so far (including consumed ones)."""
        try:
            actions = yaml.safe_load(command_file.read_text())
        except (FileNotFoundError, yaml.YAMLError):
            return jsonify({"available": False, "actions": []})
        if not isinstance(actions, list):
            actions = []
        return jsonify({"available": True, "actions": actions})

    @bp.route("/status", methods=["GET"])
    def experiment_status():
        pid = _read_pid()
        running = _is_running(pid)
        if not running:
            pid_file.unlink(missing_ok=True)
            start_file.unlink(missing_ok=True)
        started_at = None
        if running:
            try:
                started_at = start_file.read_text().strip()
            except FileNotFoundError:
                pass
        intervention = None
        if running:
            try:
                intervention = json.loads(intervention_request.read_text())
            except (FileNotFoundError, json.JSONDecodeError):
                pass
        # Only trust the await-state marker while the process is actually
        # alive — it's written on await_command loop entry and removed on
        # exit, so it tells apart "running" from "running and awaiting
        # live commands right now" (still initializing, mid-transfer, etc.
        # all report running=true but awaiting_command=false).
        awaiting_command = False
        awaiting_since = None
        if running:
            try:
                state = json.loads(await_state.read_text())
                awaiting_command = bool(state.get("awaiting"))
                awaiting_since = state.get("since")
            except (FileNotFoundError, json.JSONDecodeError):
                pass
        return jsonify(
            {
                "running": running,
                "pid": pid if running else None,
                "started_at": started_at,
                "intervention": intervention,
                "awaiting_command": awaiting_command,
                "awaiting_since": awaiting_since,
            }
        )

    @bp.route("/hardware", methods=["GET"])
    def hardware():
        """Live pump/valve state, if the experiment process publishes it.

        Expects a JSON file (path set by control.hardware_state) written by the
        experiment side, e.g. {"valves": {"V1": 3}, "pumps": {"P1": 2}} or a
        flat {"device": port} mapping.
        """
        try:
            state = json.loads(hardware_state.read_text())
            updated_at = datetime.fromtimestamp(hardware_state.stat().st_mtime, tz=timezone.utc).isoformat()
            return jsonify({"available": True, "state": state, "updated_at": updated_at})
        except (FileNotFoundError, json.JSONDecodeError):
            return jsonify({"available": False, "state": None, "updated_at": None})

    @bp.route("/connections", methods=["GET"])
    def connections():
        """Volumetric port map per pump/valve, derived from the machine graph.

        Any node that is the source of volumetric links carrying a source_port
        is a ported device (pump or valve); each port maps to the linked vessel.
        """
        try:
            graph = json.loads(graph_file.read_text())
        except (FileNotFoundError, json.JSONDecodeError):
            return jsonify({"available": False, "devices": []})
        devices: dict[str, dict] = {}
        for link in graph.get("links", []):
            if link.get("type") == "volumetric" and link.get("source_port") is not None:
                devices.setdefault(link.get("source"), {})[link["source_port"]] = link.get("target")
        out = [
            {
                "name": name,
                "ports": [
                    {"port": p, "target": t} for p, t in sorted(ports.items(), key=lambda kv: str(kv[0]))
                ],
            }
            for name, ports in sorted(devices.items())
        ]
        return jsonify({"available": True, "devices": out})

    @bp.route("/graph", methods=["GET"])
    def graph():
        """Vessel node names from the currently running experiment's machine graph.

        Lets a live-control client offer the same vessel dropdowns the yaml
        editor builds from a selected graph file, but sourced from the graph
        actually in use for this run (copied to `graph_file` at start).
        """
        try:
            graph = json.loads(graph_file.read_text())
        except (FileNotFoundError, json.JSONDecodeError):
            return jsonify({"available": False, "vessels": []})
        vessels = sorted(
            n["name"] for n in graph.get("nodes", []) if n.get("type") == "Vessel" and n.get("name")
        )
        return jsonify({"available": True, "vessels": vessels})

    @bp.route("/compiled", methods=["GET"])
    def compiled():
        """Flattened step list from the compiled experiment YAML."""
        try:
            data = yaml.safe_load(compiled_yaml.read_text())
        except (FileNotFoundError, yaml.YAMLError):
            return jsonify({"available": False, "name": None, "total_steps": 0, "steps": []})
        if not isinstance(data, dict):
            return jsonify({"available": False, "name": None, "total_steps": 0, "steps": []})
        steps = []
        for stage in data.get("stages") or []:
            for act in stage.get("actions") or []:
                steps.append(
                    {
                        "stage": stage.get("stage"),
                        "at": stage.get("at"),
                        "action": act.get("action"),
                        "source": act.get("source"),
                        "destination": act.get("destination"),
                        "volume_mL": act.get("volume_mL"),
                    }
                )
        meta = data.get("metadata") or {}
        return jsonify(
            {
                "available": True,
                "name": meta.get("name"),
                "total_steps": meta.get("total_steps", len(steps)),
                "steps": steps,
            }
        )

    @bp.route("/logs", methods=["GET"])
    def experiment_logs():
        n = min(int(request.args.get("n", 20)), 200)
        try:
            lines = stderr_log.read_text(errors="replace").splitlines()
            return jsonify({"lines": lines[-n:], "total": len(lines)})
        except FileNotFoundError:
            return jsonify({"lines": [], "total": 0})

    return bp
