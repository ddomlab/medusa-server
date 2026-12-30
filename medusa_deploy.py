#!/usr/bin/env python3
"""
Update this device from GitHub, or try a branch on it.

  status             what is installed, and what is available
  update             install the newest commits of main, or of the branch being tried
  use BRANCH         install BRANCH from each repository that has it, and main from the others
  use main           go back to main
  rollback           go back to what was installed before the last change
  preview BRANCH     run BRANCH as a test server with simulated hardware; installs nothing
  auto on|off        install main automatically, every few minutes, when nothing is running

Run it with medusa-server's own Python: `.venv/bin/python medusa_deploy.py status`.

New code is first downloaded to a temporary folder, where a test server compiles
and simulates a program with it, using this device's drivers. Only then, and only
while no experiment is running, are the checkouts changed and the server
restarted. If the server doesn't come back with the new code, the old code is put
back. The device drivers and the data folder are never changed.
"""

import argparse
import json
import os
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

import requests

from run_lock import RunLocked, run_lock
from settings import WORKDIR_ENV_VAR, Settings

SERVER = Path(__file__).resolve().parent
APP_PAGES = ("/graph/", "/program/", "/live/")
CHECK_PROGRAM = "quick_transfer.yaml"  # in sandbox/seed/programs
CHECK_TIMEOUT = 180
RESTART_TIMEOUT = 90
# Pull requests that belong together are merged minutes apart. Automatic updates
# wait until main has been quiet this long, so they don't install half a feature.
QUIET_MINUTES = 10
UNIT = "medusa-update"
UNIT_FOLDER = Path("~/.config/systemd/user").expanduser()

Versions = dict[str, str]  # repository name -> commit


class DeployError(Exception):
    """Something stopped the update; it may work next time."""


class Rejected(DeployError):
    """The new code itself failed, so trying the same commits again is pointless."""


class TestServerFailed(Exception):
    """Explained by the test server's own log."""


def run(*command, cwd: Path | None = None, timeout: int = 600) -> str:
    command = [str(part) for part in command]
    try:
        result = subprocess.run(
            command, cwd=cwd, capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise DeployError(f"{shlex.join(command)}: {exc}") from None
    if result.returncode != 0:
        raise DeployError(
            f"{shlex.join(command)} failed:\n{(result.stderr or result.stdout).strip()[-2000:]}"
        )
    return result.stdout.strip()


def uv() -> str:
    """uv's path; systemd services don't have ~/.local/bin on theirs."""
    for candidate in ("uv", "~/.local/bin/uv", "~/.cargo/bin/uv"):
        if found := shutil.which(os.path.expanduser(candidate)):
            return found
    raise DeployError("uv is not installed for this user (https://docs.astral.sh/uv/)")


class Repo:
    def __init__(self, name: str, folder: Path):
        self.name = name
        self.folder = folder
        if not (folder / ".git").exists():
            raise DeployError(f"no git checkout of {name} at {folder}; see `deploy` in config-ex.yml")

    def git(self, *args) -> str:
        return run("git", "-C", self.folder, *args)

    def head(self) -> str:
        return self.git("rev-parse", "HEAD")

    def newest(self, branch: str) -> str | None:
        """Newest commit of branch on GitHub, as of the last fetch."""
        ref = f"refs/remotes/origin/{branch}"
        return self.git("for-each-ref", "--format=%(objectname)", ref) or None

    def describe(self, commit: str) -> str:
        return self.git("log", "-1", "--format=%h %cs %s", commit)

    def changed(self, old: str, new: str, *files: str) -> bool:
        return bool(self.git("diff", "--name-only", old, new, "--", *files))


class Deployer:
    def __init__(self, settings: Settings):
        self.settings = settings
        siblings = SERVER.parent
        folders = {"MEDUSA": settings.deploy.get("medusa") or siblings / "MEDUSA"}
        if not settings.apps_url:  # otherwise the editors run on another device
            folders["medusa-apps"] = settings.deploy.get("medusa_apps") or siblings / "medusa-apps"
        folders["medusa-server"] = SERVER
        self.repos = {name: Repo(name, Path(f).expanduser().resolve()) for name, f in folders.items()}
        self.lock = settings.shared_files["run_lock"]
        try:
            self.state = json.loads(settings.deploy_state.read_text())
        except FileNotFoundError:
            self.state = {}
        self.state.setdefault("follow", "main")

    # ------------------------------------------------------------- what to install

    def save(self, **changes) -> None:
        self.state.update(changes)
        path = self.settings.deploy_state
        path.parent.mkdir(parents=True, exist_ok=True)
        new = path.with_suffix(".new")
        new.write_text(json.dumps(self.state, indent=2) + "\n")
        new.replace(path)

    def installed(self) -> Versions:
        return {name: repo.head() for name, repo in self.repos.items()}

    def fetch(self) -> None:
        for repo in self.repos.values():
            repo.git("fetch", "--quiet", "--prune", "origin")

    def newest(self, branch: str) -> Versions:
        """The branch's commit in each repository that has it, and main's in the others."""
        found = {name: repo.newest(branch) for name, repo in self.repos.items()}
        if not any(found.values()):
            raise DeployError(f"no repository has a branch named {branch} on GitHub")
        return {name: commit or self.repos[name].newest("main") for name, commit in found.items()}

    def minutes_since_change(self, versions: Versions) -> float:
        newest = max(int(self.repos[n].git("log", "-1", "--format=%ct", c)) for n, c in versions.items())
        return (time.time() - newest) / 60

    # ------------------------------------------------------------- is it safe

    def running(self) -> bool:
        """True during an experiment, also one from before the runner had a lock."""
        try:
            os.kill(int(self.settings.pid_file.read_text()), 0)
            return True
        except PermissionError:
            return True
        except (OSError, ValueError):
            pass
        try:
            with run_lock(self.lock):
                return False
        except RunLocked:
            return True

    def check_device(self) -> None:
        """Refuse if an update could lose work, or would not take effect."""
        if not self.settings.deploy.get("restart"):
            raise DeployError(
                f"set deploy.restart in {self.settings.config_path} to the command that restarts this server"
            )
        for name, repo in self.repos.items():
            if edited := repo.git("status", "--porcelain", "--untracked-files=no"):
                raise DeployError(
                    f"{repo.folder} has local changes. Commit them to a branch or discard them first:\n{edited}"
                )
            head = repo.head()
            if head != self.state.get("installed", {}).get(name) and not repo.git(
                "branch", "--remotes", "--contains", head
            ):
                raise DeployError(f"{repo.folder} has commits that are not on GitHub. Push them first.")
        medusa = self.repos["MEDUSA"].folder
        python = self.settings.python_exe
        used = run(python, "-c", "import medusa_runner; print(medusa_runner.__file__)", cwd=Path("/"))
        if not Path(used).resolve().is_relative_to(medusa):
            raise DeployError(
                f"{python} runs the copy of medusa-runner in {used}, so updating {medusa} would do nothing. "
                f"Fix it with: uv pip install --python {python} --no-deps -e {medusa}"
            )

    # ------------------------------------------------------------- trying code out

    @contextmanager
    def staged(self, versions: Versions):
        """The given commits side by side in a temporary folder, ready to run a test server."""
        root = Path(tempfile.mkdtemp(prefix="medusa-deploy-"))
        try:
            for name, commit in versions.items():
                self.repos[name].git("worktree", "add", "--quiet", "--detach", root / name, commit)
            # The runner uses this device's drivers, with the new runner code (see test_server).
            python = root / "MEDUSA" / ".venv" / "bin" / "python"
            python.parent.mkdir(parents=True)
            python.write_text(f'#!/bin/sh\nexec {shlex.quote(str(self.settings.python_exe))} "$@"\n')
            python.chmod(0o755)
            self.copy_default_schemas(root)
            self.sync(root / "medusa-server")
            yield root
        finally:
            for name in versions:
                subprocess.run(
                    ["git", "-C", self.repos[name].folder, "worktree", "remove", "--force", root / name],
                    capture_output=True,
                )
            shutil.rmtree(root, ignore_errors=True)

    def copy_default_schemas(self, root: Path) -> None:
        """The editors' default schemas are git-ignored, so a new checkout lacks them."""
        if "medusa-apps" in self.repos:
            source = self.repos["medusa-apps"].folder
            for schema in source.glob("src/*/schema*.*"):
                target = root / "medusa-apps" / schema.relative_to(source)
                if target.parent.is_dir() and not target.exists():
                    shutil.copyfile(schema, target)

    def sync(self, server: Path) -> None:
        """Install medusa-server's locked dependencies, keeping anything extra."""
        without_apps = [] if "medusa-apps" in self.repos else ["--no-group", "apps"]
        run(uv(), "sync", "--quiet", "--frozen", "--inexact", *without_apps, cwd=server)

    def test_server(self, root: Path, port: int, workspace: Path, **options) -> subprocess.Popen:
        ignored = (WORKDIR_ENV_VAR, "MEDUSA_APPS_HOME", "VIRTUAL_ENV")
        env = {k: v for k, v in os.environ.items() if k not in ignored}
        env["MEDUSA_REPO"] = str(root / "MEDUSA")
        env["PYTHONPATH"] = str(root / "MEDUSA" / "src")
        if saved := self.saved_schemas():
            shutil.copytree(saved, workspace / "apps" / "schemas", dirs_exist_ok=True)
        command = [".venv/bin/python", "app.py", "--test", workspace, "--port", port]
        return subprocess.Popen([str(c) for c in command], cwd=root / "medusa-server", env=env, **options)

    def saved_schemas(self) -> Path | None:
        home = self.settings.raw.get("apps_home") or os.environ.get("MEDUSA_APPS_HOME")
        folder = Path(home).expanduser() / "schemas" if home else None
        return folder if folder and folder.is_dir() else None

    def check(self, versions: Versions) -> None:
        """Open the pages, then compile and simulate a program, all with the new code."""
        with self.staged(versions) as root:
            workspace = root / "workspace"
            log = root / "server.log"
            port = free_port()
            with open(log, "w") as out:
                server = self.test_server(
                    root, port, workspace, stdout=out, stderr=out, stdin=subprocess.DEVNULL
                )
            try:
                pages = ("/", *APP_PAGES) if "medusa-apps" in versions else ("/",)
                check_test_server(f"http://127.0.0.1:{port}", server, pages)
            except requests.RequestException as exc:
                raise Rejected(f"the test server failed: {exc}\n{last_lines(log.read_text())}") from None
            except TestServerFailed as exc:
                raise Rejected(f"{exc}\n{last_lines(log.read_text())}") from None
            finally:
                server.send_signal(signal.SIGTERM)  # also stops a simulated run it left behind
                try:
                    server.wait(20)
                except subprocess.TimeoutExpired:
                    server.kill()

    # ------------------------------------------------------------- installing

    def switch(self, versions: Versions) -> None:
        """Check out the given commits, restart the server and wait until it runs them."""
        old = self.installed()
        for name, repo in self.repos.items():
            if versions[name] != old[name]:
                repo.git("checkout", "--quiet", "--detach", versions[name])

        def changed(name, *files):
            return name in versions and self.repos[name].changed(old[name], versions[name], *files)

        if changed("medusa-server", "pyproject.toml", "uv.lock") or changed("medusa-apps", "pyproject.toml"):
            self.sync(SERVER)
        if changed("MEDUSA", "pyproject.toml"):
            medusa = self.repos["MEDUSA"].folder
            run(
                uv(), "pip", "install", "--quiet", "--python", self.settings.python_exe,
                "--no-deps", "-e", medusa,
            )  # fmt: skip
        run(*shlex.split(self.settings.deploy["restart"]), timeout=RESTART_TIMEOUT)
        self.wait_for_server(versions)

    def wait_for_server(self, versions: Versions) -> None:
        host = self.settings.host
        url = f"http://{'127.0.0.1' if host in ('0.0.0.0', '::') else host}:{self.settings.port}/health"
        problem = "no answer"
        deadline = time.monotonic() + RESTART_TIMEOUT
        while time.monotonic() < deadline:
            try:
                response = requests.get(url, timeout=5)
                response.raise_for_status()
                # Code from before this script doesn't report its versions.
                running = response.json().get("versions") or {}
                wrong = {n: c for n, c in running.items() if c != versions.get(n, c)}
                if not wrong:
                    return
                problem = f"it still runs {wrong}"
            except requests.ConnectionError:
                problem = "no answer. Its own log says why"
            except (requests.RequestException, ValueError) as exc:
                problem = str(exc)
            time.sleep(1)
        raise Rejected(f"the server did not come back with the new code: {problem}")

    def install(self, versions: Versions, **state) -> None:
        """Switch to the given commits, or back again if that fails. Nothing can start meanwhile."""
        before = self.installed()
        try:
            with run_lock(self.lock):
                try:
                    self.switch(versions)
                except DeployError as exc:
                    print(f"That failed, going back: {exc}")
                    try:
                        self.switch(before)
                    except DeployError as second:
                        raise Rejected(
                            f"THE SERVER NEEDS ATTENTION. Updating failed: {exc}\nGoing back also failed: {second}"
                        ) from None
                    raise type(exc)(f"{exc}\nThe previous version is running again.") from None
                self.save(
                    installed=versions,
                    previous=before,
                    previous_follow=self.state["follow"],
                    problem=None,
                    rejected=None,
                    **state,
                )
        except RunLocked as exc:
            raise DeployError(f"not installed: {exc}") from None

    # ------------------------------------------------------------- commands

    def update(self, branch: str | None = None, auto: bool = False) -> None:
        follow = branch or self.state["follow"]
        if auto and (follow != "main" or self.state.get("paused")):
            print("Automatic updates are paused. `use main` resumes them.")
            return
        self.fetch()
        versions = self.newest(follow)
        if versions == self.installed():
            print(f"Already on the newest {follow}.")
            if not auto:
                self.save(follow=follow, paused=False, installed=versions)
            return
        if auto and versions == self.state.get("rejected"):
            print("The newest main was rejected before. `update` tries it again.")
            return
        if auto and self.minutes_since_change(versions) < QUIET_MINUTES:
            print(f"main changed less than {QUIET_MINUTES} minutes ago; waiting for related changes.")
            return
        if self.running():
            if auto:
                print("A run is in progress; waiting for it to finish.")
                return
            raise DeployError("a run is in progress. Try again when it has finished.")
        self.check_device()
        self.print_plan(versions)
        try:
            print("Testing the new code with simulated hardware...")
            self.check(versions)
            print("Installing...")
            self.install(versions, follow=follow, paused=False)
        except Rejected:
            self.save(rejected=versions)
            raise
        print(f"Now on {follow}.")
        if auto:
            self.notify("MEDUSA was updated:\n" + "\n".join(self.lines(versions)))

    def rollback(self) -> None:
        previous = self.state.get("previous")
        if not previous:
            raise DeployError("nothing to go back to: this script has not installed anything yet")
        self.check_device()
        if self.running():
            raise DeployError("a run is in progress. Try again when it has finished.")
        self.print_plan(previous)
        self.install(previous, follow=self.state.get("previous_follow", "main"), paused=True)
        print("Done. Automatic updates are paused; `use main` resumes them.")

    def status(self) -> None:
        self.fetch()
        follow = self.state["follow"]
        print(f"Following {follow}{', paused after a rollback' if self.state.get('paused') else ''}")
        installed, newest = self.installed(), self.newest(follow)
        for name, repo in self.repos.items():
            print(f"  {name:14} {repo.describe(installed[name])}")
            if newest[name] != installed[name]:
                print(f"  {'':14} available: {repo.describe(newest[name])}")
        if problem := self.state.get("problem"):
            print(f"Last automatic update failed: {problem}")

    def preview(self, branch: str, port: int) -> None:
        self.fetch()
        versions = self.newest(branch)
        print("\n".join(self.lines(versions)))
        with self.staged(versions) as root:
            print(f"\nOpen http://127.0.0.1:{port} on this device, or from another computer after:")
            print(f"  ssh -L {port}:127.0.0.1:{port} {os.environ.get('USER', 'user')}@{socket.gethostname()}")
            print("Hardware is simulated and nothing is installed. Ctrl-C stops it.\n", flush=True)
            server = self.test_server(root, port, root / "workspace")
            try:
                server.wait()
            except KeyboardInterrupt:
                server.wait()  # it received the Ctrl-C too

    def auto(self, on: bool) -> None:
        if not on:
            run("systemctl", "--user", "disable", "--now", f"{UNIT}.timer")
            print("Automatic updates are off.")
            return
        self.check_device()
        UNIT_FOLDER.mkdir(parents=True, exist_ok=True)
        config = self.settings.config_path.resolve()
        for suffix, text in unit_files(config, self.settings.workdir).items():
            path = UNIT_FOLDER / f"{UNIT}.{suffix}"
            path.write_text(text)
            print(f"Wrote {path}")
        run("systemctl", "--user", "daemon-reload")
        run("systemctl", "--user", "enable", "--now", f"{UNIT}.timer")
        print(f"Automatic updates are on. Log: journalctl --user -u {UNIT}")
        print("To keep them running while nobody is logged in: sudo loginctl enable-linger $USER")

    # ------------------------------------------------------------- reporting

    def lines(self, versions: Versions) -> list[str]:
        return [f"{name}: {self.repos[name].describe(commit)}" for name, commit in versions.items()]

    def print_plan(self, versions: Versions) -> None:
        for name, old in self.installed().items():
            if versions[name] != old:
                repo = self.repos[name]
                print(f"{name}: {repo.describe(old)}\n  -> {repo.describe(versions[name])}")

    def notify(self, message: str) -> None:
        """Slack, through the runner's own alert function. Never fails."""
        code = (
            "import logging, sys; from medusa_runner.paths import Workdir; "
            "from medusa_runner.utils import slack_alert; "
            "Workdir().ensure_on_sys_path(); slack_alert(sys.argv[1], logging.getLogger())"
        )
        env = {**os.environ, WORKDIR_ENV_VAR: str(self.settings.workdir)}
        try:
            subprocess.run([str(self.settings.python_exe), "-c", code, message], env=env, timeout=60)
        except (OSError, subprocess.SubprocessError) as exc:
            print(f"Could not send a Slack message: {exc}")

    def report_problem(self, problem: str) -> None:
        """Send a failed automatic update to Slack, once per problem rather than every few minutes."""
        if problem != self.state.get("problem"):
            self.save(problem=problem)
            self.notify(f"MEDUSA could not update itself: {problem}")


def last_lines(log: str) -> str:
    """The end of a log, without the server's lines about successful requests."""
    return "\n".join([line for line in log.splitlines() if not line.endswith('" 200 -')][-15:])


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def check_test_server(url: str, server: subprocess.Popen, pages: tuple[str, ...]) -> None:
    deadline = time.monotonic() + CHECK_TIMEOUT

    def wait(condition, what: str):
        while time.monotonic() < deadline:
            if server.poll() is not None:
                raise TestServerFailed("the test server stopped")
            try:
                if condition():
                    return
            except requests.ConnectionError:
                pass
            time.sleep(0.5)
        raise TestServerFailed(f"{what} took too long")

    wait(lambda: requests.get(f"{url}/health", timeout=10).ok, "starting the test server")
    for page in pages:
        response = requests.get(url + page, timeout=30)
        if not response.ok:
            raise TestServerFailed(f"page {page} failed with {response.status_code}")
    for mode in ("dry_run", "sim"):
        response = requests.post(
            f"{url}/control/start", json={"yaml_file": CHECK_PROGRAM, "mode": mode}, timeout=60
        )
        if not response.ok:
            raise Rejected(f"{mode} did not start: {response.text}")
        wait(lambda: not requests.get(f"{url}/control/status", timeout=10).json()["running"], mode)
        log = "\n".join(requests.get(f"{url}/control/logs?n=200", timeout=10).json()["lines"])
        # The runner carries on after a failed action, so finishing is not enough.
        if "ERROR" in log or "Traceback" in log or "All stages complete" not in log:
            errors = [line for line in log.splitlines() if "ERROR —" in line]
            raise Rejected(
                f"{mode} of {CHECK_PROGRAM} failed:\n" + ("\n".join(errors[:5]) or last_lines(log))
            )


def unit_files(config: Path, workdir: Path) -> dict[str, str]:
    """systemd user units for `update --auto`."""

    def quote(value) -> str:
        return '"' + str(value).replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%") + '"'

    command = [sys.executable, SERVER / "medusa_deploy.py", "--config", config, "update", "--auto"]
    return {
        "service": f"""# Written by medusa_deploy.py
[Unit]
Description=Update MEDUSA from GitHub

[Service]
Type=oneshot
Environment={quote(f"{WORKDIR_ENV_VAR}={workdir}")}
ExecStart={" ".join(quote(part) for part in command)}
# deploy.restart may start the server from here; leave it running.
KillMode=process
""",
        "timer": """# Written by medusa_deploy.py
[Unit]
Description=Update MEDUSA from GitHub

[Timer]
OnBootSec=5min
OnUnitInactiveSec=5min

[Install]
WantedBy=timers.target
""",
    }


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--config", type=Path, help="server.yml (default: as for app.py)")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("status")
    update = commands.add_parser("update")
    update.add_argument("--auto", action="store_true", help="as run by the timer: wait or skip when unsure")
    commands.add_parser("use").add_argument("branch")
    commands.add_parser("rollback")
    preview = commands.add_parser("preview")
    preview.add_argument("branch")
    preview.add_argument("--port", type=int, default=5001)
    commands.add_parser("auto").add_argument("state", choices=("on", "off"))
    args = parser.parse_args()
    auto = args.command == "update" and args.auto

    deployer = None
    try:
        settings = Settings(args.config)
        deployer = Deployer(settings)
        if args.command == "status":
            deployer.status()
        elif args.command == "preview":
            deployer.preview(args.branch, args.port)
        elif args.command == "auto":
            deployer.auto(args.state == "on")
        else:
            settings.config_dir.mkdir(parents=True, exist_ok=True)
            try:
                with run_lock(settings.config_dir / "deploy.lock"):
                    if args.command == "rollback":
                        deployer.rollback()
                    else:
                        deployer.update(getattr(args, "branch", None), auto)
            except RunLocked:
                raise DeployError("another update is already in progress") from None
    except FileNotFoundError as exc:
        print(f"Stopped: {exc}", file=sys.stderr)
        return 1
    except DeployError as exc:
        print(f"Stopped: {exc}", file=sys.stderr)
        if auto and deployer:
            deployer.report_problem(str(exc))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
