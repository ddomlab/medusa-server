"""Config lookup, path defaults, and running with the editors elsewhere or missing."""

import sys
from pathlib import Path

import pytest
import yaml

import app as app_module
import sandbox
import versions
from app import MedusaApp
from settings import SHARED_FILES, Settings, find_config


@pytest.fixture
def data(tmp_path, monkeypatch):
    """A data folder with an empty server.yml, found through MEDUSA_WORKDIR."""
    folder = tmp_path / "medusa-data"
    (folder / "config").mkdir(parents=True)
    write_config(folder, {})
    monkeypatch.setenv("MEDUSA_WORKDIR", str(folder))
    return folder


def write_config(data, config):
    (data / "config" / "server.yml").write_text(yaml.safe_dump(config))


def test_config_lookup(data, monkeypatch, tmp_path):
    assert find_config() == data / "config" / "server.yml"
    monkeypatch.setenv("MEDUSA_WORKDIR", str(tmp_path))
    assert find_config() == Path("config.yml")


def test_everything_defaults_to_the_data_folder(data):
    settings = Settings()
    assert settings.workdir == data
    assert settings.managed_directories == {n: data / n for n in ("programs", "graphs", "logs")}
    assert settings.eln_api_key_path == data / "config" / "apikey.yaml"
    assert settings.graph_history_file == data / "config" / "graph_history.json"
    assert settings.live_program == data / "config" / "live_control.yaml"
    assert {k: str(v) for k, v in settings.shared_files.items()} == SHARED_FILES


def test_existing_config_keeps_working(tmp_path, monkeypatch):
    """The layout of config-ex.yml before the data folder, with the environment variable unset."""
    monkeypatch.delenv("MEDUSA_WORKDIR", raising=False)
    path = tmp_path / "config.yml"
    path.write_text(
        yaml.safe_dump(
            {
                "managed_directories": {"programs": str(tmp_path / "p")},
                "control": {"workdir": "~/MEDUSA", "tasks_yaml_dir": "~/MEDUSA/tasks", **SHARED_FILES},
                "live_control_yaml": "../config/live_control.yaml",
            }
        )
    )
    settings = Settings(path)
    home = Path.home()
    assert settings.programs_dir == home / "MEDUSA" / "tasks"
    assert settings.graphs_dir == home / "MEDUSA" / "graphs"
    assert settings.python_exe == home / "MEDUSA" / ".venv" / "bin" / "python"
    assert settings.live_program.resolve() == (home / "MEDUSA/config/live_control.yaml").resolve()
    assert settings.managed_directories == {"programs": tmp_path / "p"}


def test_shared_files_cannot_be_moved(data, caplog):
    write_config(data, {"control": {"command_file": "/elsewhere/commands.yaml"}})
    assert str(Settings().shared_files["command_file"]) == SHARED_FILES["command_file"]
    assert "control.command_file" in caplog.text


def test_example_config_is_valid():
    settings = Settings(sandbox.REPO / "config-ex.yml")
    assert settings.workdir == Path.home() / "medusa-data"
    assert not settings.apps_url


def test_redirect_to_apps_on_another_device(data):
    write_config(data, {"apps_url": "http://other:5002/"})
    client = MedusaApp().app.test_client()
    for path in ("/graph/", "/program/", "/live/", "/graph/api/config?a=1"):
        response = client.get(path)
        assert (response.status_code, response.location) == (302, f"http://other:5002{path}")
    assert client.get("/graph", follow_redirects=False).status_code in (301, 308)
    assert client.get("/").status_code == 200


def test_runs_without_medusa_apps(data, monkeypatch):
    monkeypatch.setattr(app_module, "find_spec", lambda name: None)
    client = MedusaApp().app.test_client()
    response = client.get("/graph/")
    assert response.status_code == 503
    assert "apps_url" in response.text
    assert client.get("/api/files").status_code == 200


def test_missing_runner_is_explained(data):
    (data / "programs").mkdir()
    (data / "programs" / "a.yaml").write_text("{}")
    response = MedusaApp().app.test_client().post("/control/start", json={"yaml_file": "a.yaml"})
    assert response.status_code == 500
    assert "control.python_exe" in response.json["error"]


def test_lab_addresses(data):
    write_config(data, {"pth_dashboard_url": "http://pth", "camera": {"live_url": "http://cam/?a=1&b"}})
    client = MedusaApp().app.test_client()
    assert client.get("/health").json["pth_dashboard_url"] == "http://pth"
    assert 'src="http://cam/?a=1&amp;b"' in client.get("/camera-live").text
    write_config(data, {})
    assert app_module.DEFAULT_CAMERA_LIVE_URL in MedusaApp().app.test_client().get("/camera-live").text


def test_test_server_refuses_a_real_data_folder(data):
    with pytest.raises(SystemExit, match="real data folder"):
        sandbox.write_workspace(data, 1)


def test_versions_name_both_repositories():
    assert set(versions.collect_versions()) == {"medusa-server", "medusa-apps"}


def test_config_option(data, monkeypatch, tmp_path):
    other = tmp_path / "other.yml"
    other.write_text(yaml.safe_dump({"server": {"port": 1234}}))
    started = []
    monkeypatch.setattr(MedusaApp, "run", lambda self: started.append(self.settings.port))
    monkeypatch.setattr(sys, "argv", ["app.py", "--config", str(other)])
    app_module.main()
    assert started == [1234]
