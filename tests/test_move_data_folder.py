"""scripts/move_data_folder.py on made-up devices."""

import os
import subprocess
import sys

import pytest
import yaml

import sandbox

SCRIPT = sandbox.REPO / "scripts" / "move_data_folder.py"


def write(root, files):
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)


@pytest.fixture
def home(tmp_path):
    """A device with everything inside the checkouts."""
    medusa = tmp_path / "MEDUSA"
    write(
        tmp_path,
        {
            "MEDUSA/programs/a.yaml": "a",
            "MEDUSA/programs/sub/b.yaml": "b",
            "MEDUSA/graphs/g.json": "{}",
            "MEDUSA/logs/run.log": "log",
            "MEDUSA/config/apikey.yaml": "ELN_API_KEY: secret",
            "MEDUSA/config/slackbot.py": "x = 1",
            "MEDUSA/config/slack_bot_token": "t",
            "MEDUSA/config/default_settings/GraphDefaults.json": '{"edited": true}',
            "MEDUSA/config/__pycache__/slackbot.pyc": "",
            "MEDUSA/.venv/bin/python": "",
            "medusa-apps/src/medusa_graph_editor/schema.json": '{"edited": 1}',
            "medusa-apps/src/medusa_graph_editor/schema.default.json": "{}",
            "medusa-apps/src/medusa_yaml_editor/schema.default.yaml": "a: 1",
            "medusa-server/example/x.txt": "",
            "medusa-server/config.yml": yaml.safe_dump(
                {
                    "server": {"port": 5000},
                    "managed_directories": {
                        "example": "./example",
                        **{n: str(medusa / n) for n in ("programs", "graphs", "logs")},
                    },
                    "control": {
                        "workdir": str(medusa),
                        "programs_dir": str(medusa / "programs"),
                        "command_file": "/tmp/medusa_live_commands.yaml",
                        "pid_file": str(tmp_path / "experiment.pid"),
                    },
                    "device_url": "http://localhost:5000//graph",
                    "device_name": "MEDUSA",
                    "eln_api_key_path": str(medusa / "config" / "apikey.yaml"),
                }
            ),
        },
    )
    return tmp_path


def run(home, *args):
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args],
        env={**os.environ, "HOME": str(home)},
        capture_output=True,
        text=True,
    )


def snapshot(folder):
    return {p: p.read_bytes() for p in folder.rglob("*") if p.is_file()}


def test_plan_changes_nothing(home):
    before = snapshot(home)
    result = run(home)
    assert result.returncode == 0, result.stderr
    assert "Nothing was changed" in result.stdout
    assert snapshot(home) == before


def test_apply(home):
    before = snapshot(home)
    result = run(home, "--apply")
    assert result.returncode == 0, result.stderr
    after = snapshot(home)
    assert {p: after[p] for p in before} == before  # only copies

    data, medusa = home / "medusa-data", home / "MEDUSA"
    copied = {str(p.relative_to(data)) for p in data.rglob("*") if p.is_file()}
    assert copied == {
        "programs/a.yaml",
        "programs/sub/b.yaml",
        "graphs/g.json",
        "logs/run.log",
        "config/apikey.yaml",
        "config/slackbot.py",
        "config/slack_bot_token",
        "config/default_settings/GraphDefaults.json",
        "config/server.yml",
    }
    schemas = home / "medusa-apps-data" / "schemas"
    assert (schemas / "graph_editor.json").read_text() == '{"edited": 1}'
    assert (schemas / "yaml_editor.yaml").read_text() == "a: 1"

    assert yaml.safe_load((data / "config" / "server.yml").read_text()) == {
        "server": {"port": 5000},
        "control": {
            "workdir": str(data),
            "python_exe": str(medusa / ".venv/bin/python"),
            "pid_file": str(home / "experiment.pid"),
        },
        "managed_directories": {
            "example": str(home / "medusa-server/example"),
            **{n: str(data / n) for n in ("programs", "graphs", "logs")},
        },
        "device_name": "MEDUSA",
        "server_url": "http://localhost:5000//graph",
        "apps_home": str(home / "medusa-apps-data"),
    }


def test_second_run_keeps_newer_files(home):
    run(home, "--apply")
    program = home / "medusa-data" / "programs" / "a.yaml"
    program.write_text("newer")
    config = home / "medusa-data" / "config" / "server.yml"
    config.write_text("edited: true")
    result = run(home, "--apply")
    assert result.returncode == 0, result.stderr
    assert f"left alone: {program}" in result.stdout
    assert (program.read_text(), config.read_text()) == ("newer", "edited: true")


def test_refuses_during_an_experiment(home):
    (home / "experiment.pid").write_text(str(os.getpid()))
    result = run(home, "--apply")
    assert result.returncode == 1
    assert "experiment is running" in result.stderr
    assert not (home / "medusa-data").exists()


def test_layout_from_before_the_package(tmp_path):
    write(
        tmp_path,
        {
            "MEDUSA/tasks_yaml/a.yaml": "a",
            "MEDUSA/tasks/config/10Valve.json": "{}",
            "MEDUSA/tasks/config/apikey.yaml": "ELN_API_KEY: secret",
            "MEDUSA/tasks/config/default_settings/GraphDefaults.json": "{}",
            "medusa-server/config.yml": yaml.safe_dump(
                {
                    "managed_directories": {"programs": str(tmp_path / "MEDUSA/tasks_yaml")},
                    "control": {
                        "tasks_yaml_dir": "~/MEDUSA/tasks_yaml",
                        "experiment_runner": "~/MEDUSA/experimentrunner.py",
                        "python_exe_config": "~/miniconda3/envs/medusa/bin/python",
                    },
                }
            ),
        },
    )
    result = run(tmp_path, "--apply")
    assert result.returncode == 0, result.stderr
    data = tmp_path / "medusa-data"
    for name in ("programs/a.yaml", "graphs/10Valve.json", "config/default_settings/GraphDefaults.json"):
        assert (data / name).is_file()
    assert not (data / "config" / "10Valve.json").exists()
    config = yaml.safe_load((data / "config" / "server.yml").read_text())
    assert config["control"] == {
        "workdir": str(data),
        "python_exe": "~/miniconda3/envs/medusa/bin/python",
    }
    assert config["managed_directories"] == {"programs": str(data / "programs")}
