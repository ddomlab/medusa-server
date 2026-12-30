#!/usr/bin/env python3
"""
Copy this device's data out of the code checkouts, into its own folder.

  python move_data_folder.py            show what would happen
  python move_data_folder.py --apply    do it

It copies programs, graphs, logs, config files and edited editor schemas into
~/medusa-data and ~/medusa-apps-data, and writes ~/medusa-data/config/server.yml
from the current config.yml. It only copies: nothing is moved, deleted or
overwritten, so the old setup keeps working and running it twice is safe.

Run it BEFORE updating MEDUSA. The update removes config/default_settings and
config/live_control.yaml from the checkout. Needs only Python and PyYAML, for
example medusa-server's own .venv/bin/python.
"""

import argparse
import filecmp
import os
import shutil
import sys
from pathlib import Path

import yaml

IGNORED = {"__pycache__", ".git", ".DS_Store"}

# Set by the runner, not by the config; see settings.py.
SHARED_FILE_KEYS = (
    "intervention_request",
    "intervention_ack",
    "compiled_yaml",
    "graph_file",
    "command_file",
    "await_state",
    "run_lock",
)
# Now found in the data folder, or replaced by it.
MOVED_KEYS = ("programs_dir", "tasks_yaml_dir", "graphs_dir", "graph_history_file")
OBSOLETE_KEYS = ("experiment_runner", "python_exe_config")


class Move:
    """Works out what to copy where. Earlier sources win over later ones."""

    def __init__(self, config_path: Path, medusa: Path | None, apps: Path, data: Path, apps_data: Path):
        self.config_path = config_path
        self.config = yaml.safe_load(config_path.read_text()) or {}
        self.control = self.config.get("control") or {}
        self.managed = self.config.get("managed_directories") or {}
        self.medusa = medusa or self.path(self.control.get("workdir") or "~/MEDUSA")
        self.data = data
        self.apps_data = apps_data
        self.copies: dict[Path, Path] = {}  # target -> source
        self.notes: list[str] = []

        self.folders = {
            "programs": self.existing(
                self.control.get("programs_dir"),
                self.control.get("tasks_yaml_dir"),
                self.managed.get("programs"),
                self.medusa / "programs",
                self.medusa / "tasks_yaml",
            ),
            "graphs": self.existing(
                self.control.get("graphs_dir"), self.managed.get("graphs"), self.medusa / "graphs"
            ),
            "logs": self.existing(self.managed.get("logs"), self.medusa / "logs"),
        }
        for name, sources in self.folders.items():
            for source in sources:
                self.add_folder(source, data / name)
        self.add_config_files()
        self.add_schemas(apps)

    def path(self, value: str | Path) -> Path:
        """A path from the config; relative ones start at the server's folder."""
        return (self.config_path.parent / Path(value).expanduser()).resolve()

    def existing(self, *candidates) -> list[Path]:
        paths = [self.path(c) for c in candidates if c]
        return [p for p in dict.fromkeys(paths) if p.is_dir()]

    def add(self, source: Path, target: Path) -> None:
        first = self.copies.setdefault(target, source)
        if first != source and not filecmp.cmp(first, source, shallow=False):
            self.notes.append(f"Two versions of {target.name}: using {first}, not {source}")

    def add_folder(self, source: Path, target: Path, skip=lambda path: False) -> None:
        for file in sorted(source.rglob("*")):
            relative = file.relative_to(source)
            if file.is_file() and not IGNORED & set(relative.parts) and not skip(relative):
                self.add(file, target / relative)

    def add_config_files(self) -> None:
        config = self.data / "config"
        for value, name in (
            (self.config.get("eln_api_key_path"), "apikey.yaml"),
            (self.control.get("graph_history_file"), "graph_history.json"),
        ):
            if value and self.path(value).is_file():
                self.add(self.path(value), config / name)
        if (self.medusa / "config").is_dir():
            self.add_folder(self.medusa / "config", config)
        # Layout from before the medusa-runner package: graphs sat next to the settings.
        old = self.medusa / "tasks" / "config"
        if old.is_dir():
            self.add_folder(old, config, skip=lambda path: len(path.parts) == 1 and path.suffix == ".json")
            for graph in sorted(old.glob("*.json")):
                self.add(graph, self.data / "graphs" / graph.name)

    def add_schemas(self, apps: Path) -> None:
        for package, suffix in (("medusa_graph_editor", ".json"), ("medusa_yaml_editor", ".yaml")):
            folder = apps / "src" / package
            name = package.removeprefix("medusa_") + suffix
            for schema in (folder / f"schema{suffix}", folder / f"schema.default{suffix}"):
                if schema.is_file():
                    self.add(schema, self.apps_data / "schemas" / name)
                    break
            else:
                self.notes.append(f"No schema found for {package} in {folder}")

    def server_config(self) -> dict:
        """The current config, pointing at the new folders."""
        config = {k: v for k, v in self.config.items() if k not in ("control", "managed_directories")}
        control = {
            k: v
            for k, v in self.control.items()
            if k not in SHARED_FILE_KEYS + MOVED_KEYS + OBSOLETE_KEYS and k != "workdir"
        }
        python = self.control.get("python_exe") or self.control.get("python_exe_config")
        if python is None:
            python = self.medusa / ".venv" / "bin" / "python"
            if not python.exists():
                self.notes.append(f"No Python at {python}. Set control.python_exe in server.yml yourself")
        control = {"workdir": str(self.data), "python_exe": str(python), **control}

        managed = {}
        for name, value in self.managed.items():
            source = self.path(value)
            new_name = next((n for n, sources in self.folders.items() if source in sources), None)
            managed[name] = str(self.data / new_name) if new_name else str(source)
            if new_name is None:
                self.notes.append(f"Shared folder '{name}' stays at {source}")

        if self.data / "config" / "apikey.yaml" in self.copies:
            config.pop("eln_api_key_path", None)
        if "device_url" in config:
            config.setdefault("server_url", config["device_url"])
            del config["device_url"]
        config["apps_home"] = str(self.apps_data)
        result = {"server": config.pop("server", {}), "control": control}
        if managed:
            result["managed_directories"] = managed
        return {**result, **config}

    def running_experiment(self) -> int | None:
        try:
            pid = int(self.path(self.control.get("pid_file") or "/tmp/medusa_experiment.pid").read_text())
            os.kill(pid, 0)
        except PermissionError:
            return pid
        except (OSError, ValueError):
            return None
        return pid


def next_steps(move: Move, server: Path, apps: Path) -> str:
    python = move.server_config()["control"]["python_exe"]
    return f"""
Next, with no experiment running:

  1. Read {move.data}/config/server.yml and check the paths.
  2. Stop the server.
  3. Update the three checkouts: {move.medusa}, {server} and {apps}.
     If git refuses because of local changes, look at them with `git diff` first.
     Files under MEDUSA/config are already copied, so those can be discarded.
  4. Reinstall the runner without touching the device drivers, and update the server:
       uv pip install --python {python} --no-deps -e {move.medusa}
       cd {server} && uv sync
  5. Start the server with this set in its environment (for a systemd service,
     add an Environment= line):
       MEDUSA_WORKDIR={move.data}
     The log should say: Settings from {move.data}/config/server.yml
  6. Do a COMPILE and a SIMULATE from the home page before a real run.

To go back, check out the previous commits and start the server without
MEDUSA_WORKDIR. The old files are untouched, but programs and logs saved since
then are only in {move.data}.
Keep the old folders until a full experiment has worked."""


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument(
        "--apply", action="store_true", help="copy the files; without this, only show the plan"
    )
    parser.add_argument("--server", type=Path, default="~/medusa-server", help="medusa-server checkout")
    parser.add_argument("--config", type=Path, help="current config (default: config.yml in --server)")
    parser.add_argument("--medusa", type=Path, help="MEDUSA checkout (default: control.workdir, or ~/MEDUSA)")
    parser.add_argument("--apps", type=Path, default="~/medusa-apps", help="medusa-apps checkout")
    parser.add_argument("--data", type=Path, default="~/medusa-data", help="new data folder")
    parser.add_argument(
        "--apps-data", type=Path, default="~/medusa-apps-data", help="new folder for the editors"
    )
    args = parser.parse_args()

    server, apps, data, apps_data = (
        path.expanduser().resolve() for path in (args.server, args.apps, args.data, args.apps_data)
    )
    config_path = (args.config or server / "config.yml").expanduser().resolve()
    if not config_path.is_file():
        parser.error(f"no config file at {config_path}; use --server or --config")
    move = Move(config_path, args.medusa and args.medusa.expanduser().resolve(), apps, data, apps_data)
    if not move.medusa.is_dir():
        parser.error(f"no MEDUSA checkout at {move.medusa}; use --medusa")
    if data == move.medusa:
        parser.error("the data folder must not be the MEDUSA checkout")

    server_yml = data / "config" / "server.yml"
    server_yml_text = (
        f"# Made from {config_path} by move_data_folder.py. All settings: config-ex.yml in medusa-server.\n"
        + yaml.safe_dump(move.server_config(), sort_keys=False)
    )

    to_copy, kept = [], []
    for target, source in move.copies.items():
        if not target.exists():
            to_copy.append((source, target))
        elif not filecmp.cmp(source, target, shallow=False):
            kept.append(target)

    print(f"{'Copying' if args.apply else 'Would copy'} {len(to_copy)} files:")
    for folder in sorted({target.parent for _, target in to_copy}):
        files = [(s, t) for s, t in to_copy if t.parent == folder]
        print(f"  {len(files):5}  {files[0][0].parent}  ->  {folder}")
    for target in kept:
        print(f"Already there with different contents, left alone: {target}")
    for note in move.notes:
        print(f"Note: {note}")
    if server_yml.exists():
        print(f"Already there, left alone: {server_yml}")
    else:
        print(f"\n{'Writing' if args.apply else 'Would write'} {server_yml}:\n\n{server_yml_text}")

    pid = move.running_experiment()
    if not args.apply:
        if pid:
            print(f"An experiment is running (pid {pid}); --apply will refuse until it has finished.")
        print("Nothing was changed. Run again with --apply to do this.")
        return 0
    if pid:
        print(f"Stopped: an experiment is running (pid {pid}). Nothing was changed.", file=sys.stderr)
        return 1

    for source, target in to_copy:
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target)
        if not filecmp.cmp(source, target, shallow=False):
            print(f"Stopped: {target} does not match {source} after copying.", file=sys.stderr)
            return 1
    if not server_yml.exists():
        server_yml.parent.mkdir(parents=True, exist_ok=True)
        server_yml.write_text(server_yml_text)
    print(f"Done: {len(to_copy)} files copied and checked.")
    print(next_steps(move, server, apps))
    return 0


if __name__ == "__main__":
    sys.exit(main())
