"""What medusa_deploy.py installs and when, on small stand-in repositories.

Testing the new code and restarting the server are replaced here, so these tests
need no network, runner or systemd.
"""

import json
import os
import subprocess
import sys

import pytest
import yaml

import medusa_deploy
from medusa_deploy import DeployError, Deployer, Rejected, unit_files
from run_lock import run_lock
from settings import Settings

NAMES = ("MEDUSA", "medusa-apps", "medusa-server")


def git(folder, *args):
    identity = ["-c", "user.name=t", "-c", "user.email=t@example.com"]
    result = subprocess.run(
        ["git", "-C", folder, *identity, *args], capture_output=True, text=True, check=True
    )
    return result.stdout.strip()


class Device:
    """Three checkouts next to each other, each cloned from a stand-in for GitHub."""

    def __init__(self, root):
        self.root = root
        for name in NAMES:
            git(root, "init", "-q", "-b", "main", f"github/{name}")
            self.commit(name, "first", date="2026-01-01T00:00:00Z")
            git(root, "clone", "-q", f"github/{name}", f"home/{name}")
        # The runner's Python: only has to say where medusa_runner is installed.
        python = root / "python"
        python.write_text(f"#!/bin/sh\necho {root}/home/MEDUSA/src/medusa_runner/__init__.py\n")
        python.chmod(0o755)
        self.lock = root / "run.lock"
        self.config = {
            "control": {
                "workdir": str(root / "data"),
                "python_exe": str(python),
                "pid_file": str(root / "pid"),
                "run_lock": str(self.lock),
            },
            "deploy": {"restart": "true"},
        }

    def commit(self, name, text, branch="main", date=None):
        repo = self.root / "github" / name
        if branch != "main":
            git(repo, "switch", "-q", "-C", branch)
        (repo / "file").write_text(text)
        git(repo, "add", ".")
        if date:
            os.environ["GIT_COMMITTER_DATE"] = date
        git(repo, "commit", "-qm", text)
        os.environ.pop("GIT_COMMITTER_DATE", None)
        git(repo, "switch", "-q", "main")

    def deployer(self):
        path = self.root / "server.yml"
        path.write_text(yaml.safe_dump(self.config))
        return Deployer(Settings(path, test_mode=True))

    def files(self):
        return [(self.root / "home" / name / "file").read_text() for name in NAMES]

    def state(self):
        return json.loads((self.root / "data" / "config" / "deploy.json").read_text())


@pytest.fixture
def device(tmp_path, monkeypatch):
    device = Device(tmp_path)
    monkeypatch.setattr(medusa_deploy, "SERVER", tmp_path / "home" / "medusa-server")
    monkeypatch.setattr(Deployer, "check", lambda self, versions: None)
    monkeypatch.setattr(Deployer, "wait_for_server", lambda self, versions: None)
    device.messages = []
    monkeypatch.setattr(Deployer, "notify", lambda self, message: device.messages.append(message))
    return device


def test_update_and_rollback(device):
    device.commit("MEDUSA", "second")
    device.commit("medusa-server", "second")
    device.deployer().update()
    assert device.files() == ["second", "first", "second"]
    device.deployer().rollback()
    assert device.files() == ["first", "first", "first"]
    # A rollback has to last: automatic updates would undo it within minutes.
    device.deployer().update(auto=True)
    assert device.files() == ["first", "first", "first"]
    device.deployer().update("main")
    assert device.files() == ["second", "first", "second"]
    assert not device.state()["paused"]


def test_trying_a_branch(device):
    device.commit("medusa-apps", "trial", branch="feature/x")
    device.commit("MEDUSA", "second", date="2026-01-02T00:00:00Z")
    device.deployer().update("feature/x")
    assert device.files() == ["second", "trial", "first"]
    device.deployer().update(auto=True)
    assert device.files() == ["second", "trial", "first"]
    device.deployer().update("main")
    assert device.files() == ["second", "first", "first"]
    with pytest.raises(DeployError, match="no repository has a branch"):
        device.deployer().update("feature/typo")


def test_automatic_update_waits_for_related_merges(device):
    device.commit("MEDUSA", "just now")
    device.deployer().update(auto=True)
    assert device.files() == ["first", "first", "first"]
    device.commit("MEDUSA", "a while ago", date="2026-01-02T00:00:00Z")
    device.deployer().update(auto=True)
    assert device.files() == ["a while ago", "first", "first"]
    assert "a while ago" in device.messages[0]


@pytest.mark.parametrize("how", ["lock", "pid"])
def test_waits_for_a_run(device, how):
    device.commit("MEDUSA", "second", date="2026-01-02T00:00:00Z")
    if how == "pid":
        (device.root / "pid").write_text(str(os.getpid()))
    with run_lock(device.lock if how == "lock" else device.root / "other.lock"):
        device.deployer().update(auto=True)
        with pytest.raises(DeployError, match="run is in progress"):
            device.deployer().update()
    assert device.files() == ["first", "first", "first"]


def test_run_started_during_the_check_is_left_alone(device, monkeypatch):
    device.commit("MEDUSA", "second")
    deployer = device.deployer()
    monkeypatch.setattr(deployer, "running", lambda: False)
    with run_lock(device.lock), pytest.raises(DeployError, match="not installed"):
        deployer.update()
    assert device.files() == ["first", "first", "first"]


def test_code_that_fails_the_check_is_not_installed_or_retried(device, monkeypatch):
    checks = []

    def check(self, versions):
        checks.append(versions)
        raise Rejected("simulation failed")

    monkeypatch.setattr(Deployer, "check", check)
    device.commit("MEDUSA", "bad", date="2026-01-02T00:00:00Z")
    with pytest.raises(Rejected):
        device.deployer().update(auto=True)
    device.deployer().update(auto=True)
    assert len(checks) == 1
    assert device.files() == ["first", "first", "first"]
    device.commit("MEDUSA", "fixed", date="2026-01-03T00:00:00Z")
    monkeypatch.setattr(Deployer, "check", lambda self, versions: None)
    device.deployer().update(auto=True)
    assert device.files() == ["fixed", "first", "first"]


def test_goes_back_if_the_server_does_not_start(device, monkeypatch):
    def wait(self, versions):
        if (device.root / "home/MEDUSA/file").read_text() == "bad":
            raise Rejected("no answer")

    monkeypatch.setattr(Deployer, "wait_for_server", wait)
    device.commit("MEDUSA", "bad")
    with pytest.raises(Rejected, match="previous version is running again"):
        device.deployer().update()
    assert device.files() == ["first", "first", "first"]
    with run_lock(device.lock):
        pass  # runs are possible again


def test_failed_update_is_reported_once(device):
    device.deployer().report_problem("no network")
    device.deployer().report_problem("no network")
    assert len(device.messages) == 1


def test_refuses_to_lose_local_work(device):
    device.commit("MEDUSA", "second")
    file = device.root / "home/medusa-apps/file"
    file.write_text("edited on the device")
    with pytest.raises(DeployError, match="local changes"):
        device.deployer().update()
    git(file.parent, "commit", "-qam", "edited")
    with pytest.raises(DeployError, match="not on GitHub"):
        device.deployer().update()
    assert device.files() == ["first", "edited on the device", "first"]


def test_refuses_if_the_runner_is_installed_from_elsewhere(device):
    (device.root / "python").write_text("#!/bin/sh\necho /usr/lib/medusa_runner/__init__.py\n")
    device.commit("MEDUSA", "second")
    with pytest.raises(DeployError, match="would do nothing"):
        device.deployer().update()


def test_editors_on_another_device_are_left_out(device):
    device.config["apps_url"] = "http://other:5002"
    assert list(device.deployer().repos) == ["MEDUSA", "medusa-server"]


def test_restart_command_is_required(device):
    device.config["deploy"] = {}
    device.commit("MEDUSA", "second")
    with pytest.raises(DeployError, match="deploy.restart"):
        device.deployer().update()


def test_unit_files_quote_paths(tmp_path):
    service = unit_files(tmp_path / "my 100%" / "server.yml", tmp_path)["service"]
    assert f'"{tmp_path}/my 100%%/server.yml"' in service
    assert f'ExecStart="{sys.executable}"' in service
