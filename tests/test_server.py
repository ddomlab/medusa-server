"""End-to-end tests against the --test server, over real HTTP."""

import json
from pathlib import Path

import pytest
import yaml

import sandbox
from conftest import needs_runner

# ---------------------------------------------------------------- server


@pytest.mark.parametrize("path", ["/", "/logs", "/camera", "/graph/", "/program/", "/live/"])
def test_pages_load(server, path):
    assert server.get(path).status_code == 200


def test_health_reports_test_mode(server):
    assert server.get("/health").json()["test_mode"] is True


def test_config_stays_inside_the_workspace(server):
    config = yaml.safe_load((server.root / "config.yml").read_text())
    control = {k: v for k, v in config["control"].items() if k != "runner_cmd"}
    for path in [
        *control.values(),
        *config["managed_directories"].values(),
        config["eln_api_key_path"],
        config["apps_home"],
    ]:
        assert Path(path).is_relative_to(server.root)


def test_existing_files_are_kept(tmp_path):
    sandbox.write_workspace(tmp_path, 1)
    program = tmp_path / "programs" / "quick_transfer.yaml"
    program.write_text("edited")
    sandbox.write_workspace(tmp_path, 1)
    assert program.read_text() == "edited"


def test_fake_camera(server):
    server.post("/api/camera/start")
    assert server.get("/api/camera/status").json()["active"] is True


@needs_runner
def test_live_session_program_is_added_if_missing(server):
    program = server.root / "config" / "live_control.yaml"
    program.unlink()
    r = server.post("/control/start", {"live_session": True})
    assert (r.status_code, r.json()["yaml_file"]) == (200, "live_control.yaml"), r.text
    assert program.exists()


# ---------------------------------------------------------------- ELN import


def test_eln_search(server):
    assert len(server.get("/eln/experiments").json()) == 8
    assert [e["id"] for e in server.get("/eln/experiments?q=another").json()] == [102]


def do_import(server, exp_id):
    r = server.post(f"/eln/experiments/{exp_id}/import")
    assert r.status_code == 200, r.text
    result = r.json()
    program = yaml.safe_load((server.root / "programs" / result["yaml_file"]).read_text())
    assert program["metadata"]["graph_layout"] == result["graph_file"]
    assert (server.root / "graphs" / result["graph_file"]).exists()
    return result


@pytest.mark.parametrize(
    "exp_id, source_graph", [(101, "graph.json"), (102, "setup.json")], ids=["graph.json", "other name"]
)
def test_import_reuses_identical_graph(server, exp_id, source_graph):
    result = do_import(server, exp_id)
    assert (result["graph_file"], result["source_graph"]) == ("test_machine.json", source_graph)


def test_import_saves_different_graph_separately(server):
    # The same content as test_machine_rewired.json, so remove that to force a save.
    (server.root / "graphs" / "test_machine_rewired.json").unlink()
    original = (server.root / "graphs" / "test_machine.json").read_bytes()
    assert do_import(server, 103)["graph_file"] == "eln103_test_machine.json"
    assert (server.root / "graphs" / "test_machine.json").read_bytes() == original


def test_import_warns_when_graph_json_lacks_nodes(server):
    assert "Vial#1" in do_import(server, 104)["missing_nodes"]


def test_reimport_keeps_local_edits(server):
    first = do_import(server, 101)["yaml_file"]
    assert do_import(server, 101)["yaml_file"] == first
    path = server.root / "programs" / first
    path.write_text(path.read_text() + "# edited\n")
    assert do_import(server, 101)["yaml_file"] != first
    assert path.read_text().endswith("# edited\n")


@pytest.mark.parametrize(
    "exp_id, status, message",
    [
        (105, 422, "compatible graph"),
        (106, 422, "graph.json is not usable"),
        (107, 422, "no program"),
        (108, 422, "no program"),
        (999, 404, "404"),
    ],
)
def test_failed_import_saves_nothing(server, exp_id, status, message):
    before = sorted(server.root.rglob("*"))
    r = server.post(f"/eln/experiments/{exp_id}/import")
    assert (r.status_code, message in r.json()["error"]) == (status, True), r.text
    assert sorted(server.root.rglob("*")) == before


def test_import_graph_alone(server):
    # 107 has no program, so only the graph can be imported.
    r = server.post("/eln/experiments/107/import?want=graph")
    assert (r.status_code, r.json()["graph_file"], r.json()["graph_reused"]) == (
        200,
        "test_machine.json",
        True,
    )
    assert server.post("/eln/experiments/106/import?want=graph").status_code == 422
    assert "graph attached" in server.post("/eln/experiments/108/import?want=graph").json()["error"]


def test_uploaded_files_can_be_imported(server):
    program = (server.root / "programs" / "quick_transfer.yaml").read_text() + "# from the editor\n"
    graph = (server.root / "graphs" / "test_machine.json").read_text()
    files = [{"name": "mine.yaml", "content": program}, {"name": "test_machine.json", "content": graph}]
    r = server.post("/eln/experiments/108/uploads", {"files": files})
    assert (r.status_code, r.json()) == (
        200,
        {"uploaded": ["mine.yaml", "test_machine.json"], "run_files": []},
    )
    result = do_import(server, 108)
    assert result["source_yaml"] == "mine.yaml"
    assert (server.root / "programs" / result["yaml_file"]).read_text().endswith("# from the editor\n")


def test_upload_says_when_a_run_has_its_own_files(server):
    files = [{"name": "mine.yaml", "content": "metadata: {}\n"}]
    r = server.post("/eln/experiments/101/uploads", {"files": files})
    assert r.json()["run_files"] == ["graph.json", "instructions.yaml"]


@pytest.mark.parametrize(
    "body, status",
    [
        ({}, 400),
        ({"files": [{"name": "../x.yaml", "content": ""}]}, 400),
        ({"files": [{"name": "x.exe", "content": ""}]}, 400),
        ({"files": [{"name": "x.yaml", "content": 1}]}, 400),
    ],
)
def test_bad_uploads_are_refused(server, body, status):
    assert server.post("/eln/experiments/108/uploads", body).status_code == status


def test_upload_to_a_missing_experiment(server):
    files = [{"name": "x.yaml", "content": ""}]
    assert server.post("/eln/experiments/999/uploads", {"files": files}).status_code == 404


# ---------------------------------------------------------------- runner


@needs_runner
@pytest.mark.parametrize("mode", ["dry_run", "sim"])
def test_compile_and_simulate(server, mode):
    log = server.run_to_end(yaml_file="quick_transfer.yaml", mode=mode)
    assert "All stages complete" in log and "ERROR" not in log, log
    assert server.get("/control/compiled").json()["total_steps"] == 5


@needs_runner
def test_overflow_is_reported(server):
    assert "ERROR" in server.run_to_end(yaml_file="overflow.yaml", mode="sim")


@needs_runner
def test_live_run_uploads_to_eln_and_can_be_imported(server):
    log = server.run_to_end(yaml_file="quick_transfer.yaml", eln_id=108)
    assert "All stages complete" in log and "ERROR" not in log, log
    headers = {"Authorization": "test"}
    uploads = server.get("/fake-eln/experiments/108/uploads", headers=headers).json()
    names = {"instructions.yaml", "versions.yaml", "graph.json", "compiled.yaml", "pth.json"}
    assert {u["real_name"] for u in uploads} == names
    metadata = json.loads(server.get("/fake-eln/experiments/108", headers=headers).json()["metadata"])
    assert metadata["extra_fields"]["Average Temperature"]["value"] == "21.60"
    assert do_import(server, 108)["graph_reused"] is True

    # Same graph: fine. Different graph: must be acknowledged.
    check = server.get("/control/graph-check?yaml_file=quick_transfer.yaml").json()
    assert check["status"] == "ok"
    r = server.post("/control/start", {"yaml_file": "rewired_graph.yaml"})
    assert (r.status_code, r.json()["reason"]) == (409, "graph_changed")


@needs_runner
def test_manual_intervention(server):
    server.post("/control/start", {"yaml_file": "manual_intervention.yaml"})
    status = server.wait(lambda s: s["intervention"])
    assert "Load the vials" in status["intervention"]["message"]
    assert server.post("/control/continue").status_code == 200
    server.wait(lambda s: not s["running"])
    assert "All stages complete" in server.log()


@needs_runner
def test_live_control_and_stop(server):
    r = server.post("/live/api/start", {"graph_override": "test_machine.json"})
    assert r.status_code == 200, r.text
    server.wait(lambda s: s["awaiting_command"])
    action = {"action": "transfer", "source": "Stock B", "destination": "Vial#1", "volume_mL": 0.5}
    assert server.post("/live/api/command", action).status_code == 200
    server.wait(lambda s: "Transfer of 0.5 mL" in server.log())
    assert server.post("/control/stop").json()["status"] == "stopped"
    assert server.get("/control/status").json()["running"] is False
