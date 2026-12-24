"""In-memory stand-ins for the ELN (elabFTW API v2), the PTH sensor and the camera."""

from pathlib import Path

from flask import Blueprint, Response, abort, jsonify, request


def create_eln_blueprint(seed: Path) -> Blueprint:
    """The parts of the ELN and PTH APIs that the server and the runner call."""
    bp = Blueprint("fake_eln", __name__)

    program = (seed / "programs" / "quick_transfer.yaml").read_bytes()
    graph = (seed / "graphs" / "test_machine.json").read_bytes()
    rewired = (seed / "graphs" / "test_machine_rewired.json").read_bytes()
    small_graph = b'{"nodes": [{"name": "Pump", "type": "RunzePump"}], "links": []}'
    not_programs = {"versions.yaml": b"MEDUSA: abc123\n", "compiled.yaml": b"metadata: {}\nstages: []\n"}

    experiments = {}
    uploads = {}  # upload id -> (experiment id, filename, content)

    def attach(exp_id: int, name: str, content: bytes) -> int:
        upload_id = len(uploads) + 1
        uploads[upload_id] = (exp_id, name, content)
        return upload_id

    def experiment(exp_id: int, title: str, files: dict[str, bytes]) -> None:
        experiments[exp_id] = {"id": exp_id, "title": title, "metadata": None}
        for name, content in files.items():
            attach(exp_id, name, content)

    experiment(
        101,
        "Complete run, same graph as this device",
        {"instructions.yaml": program, "graph.json": graph, "pth.json": b"[]", **not_programs},
    )
    experiment(102, "Graph under another name", {"my_program.yaml": program, "setup.json": graph})
    experiment(103, "Different graph", {"instructions.yaml": program, "graph.json": rewired})
    experiment(104, "graph.json lacks nodes", {"instructions.yaml": program, "graph.json": small_graph})
    experiment(105, "No compatible graph", {"instructions.yaml": program, "other.json": small_graph})
    experiment(106, "Broken graph.json", {"instructions.yaml": program, "graph.json": b"{"})
    experiment(107, "No program", {"graph.json": graph, **not_programs})
    experiment(108, "No attachments (use this ID to receive a run's uploads)", {})

    @bp.before_request
    def check_key():
        if not request.path.endswith("/pth") and request.headers.get("Authorization") != "test":
            abort(401)

    @bp.route("/experiments/")
    def list_experiments():
        q = request.args.get("q", "").lower()
        return jsonify([e for e in experiments.values() if q in f"{e['id']} {e['title']}".lower()])

    @bp.route("/experiments/<int:exp_id>", methods=["GET", "PATCH"])
    def one_experiment(exp_id: int):
        if exp_id not in experiments:
            abort(404)
        if request.method == "PATCH":
            experiments[exp_id].update(request.get_json())
        return jsonify(experiments[exp_id])

    @bp.route("/experiments/<int:exp_id>/uploads", methods=["GET", "POST"])
    def experiment_uploads(exp_id: int):
        if exp_id not in experiments:
            abort(404)
        if request.method == "POST":
            file = request.files["file"]
            return jsonify({"id": attach(exp_id, file.filename, file.read())}), 201
        found = [{"id": i, "real_name": name} for i, (owner, name, _) in uploads.items() if owner == exp_id]
        return jsonify(found[::-1])  # newest first, like elabFTW

    @bp.route("/experiments/<int:exp_id>/uploads/<int:upload_id>")
    def one_upload(exp_id: int, upload_id: int):
        owner, name, content = uploads.get(upload_id, (None, None, None))
        if owner != exp_id:
            abort(404)
        if request.args.get("format") == "binary":
            return Response(content, mimetype="application/octet-stream")
        return jsonify({"id": upload_id, "real_name": name})

    @bp.route("/pth")
    def pth():
        return jsonify(
            [
                {"time": request.args.get(when), "pressure": p, "temperature": t, "humidity": h}
                for when, p, t, h in (("start", 101300, 21.5, 40), ("end", 101350, 21.7, 41))
            ]
        )

    return bp


def create_camera_blueprint() -> Blueprint:
    """Same routes as camera_blueprint, without SSHing to the camera."""
    bp = Blueprint("camera", __name__)
    state = {"active": False}

    @bp.route("/start", methods=["POST"])
    def start():
        state["active"] = True
        return jsonify({"success": True, "output": ""})

    @bp.route("/stop", methods=["POST"])
    def stop():
        state["active"] = False
        return jsonify({"success": True, "output": ""})

    @bp.route("/status")
    def status():
        return jsonify({"active": state["active"], "status": "active" if state["active"] else "inactive"})

    @bp.route("/stream-info")
    def stream_info():
        return jsonify({"error": "No stream in test mode"})

    return bp
