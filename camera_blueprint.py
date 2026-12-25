"""Camera stream control via SSH to the camera's computer.

Settings (`camera:` in the config file), with their defaults:

  ssh_host:    picam@picam
  service:     stream.service          systemd user service that streams
  status_file: /home/picam/youtube-stream-dashboard/stream_status.json   on that computer
  live_url:    http://picam:8889/cam/  shown on the Camera Live page
"""

import json
import subprocess
from flask import Blueprint, jsonify


def create_blueprint(camera: dict):
    bp = Blueprint("camera", __name__)

    ssh_host = camera.get("ssh_host", "picam@picam")
    service = camera.get("service", "stream.service")
    status_file = camera.get("status_file", "/home/picam/youtube-stream-dashboard/stream_status.json")
    ssh_base = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5", ssh_host]

    def _ssh(args):
        result = subprocess.run(
            ssh_base + ["systemctl", "--user"] + args,
            capture_output=True,
            text=True,
            timeout=10,
        )
        return result

    @bp.route("/start", methods=["POST"])
    def start_stream():
        result = _ssh(["start", service])
        return jsonify(
            {
                "success": result.returncode == 0,
                "output": (result.stdout or result.stderr).strip(),
            }
        )

    @bp.route("/stop", methods=["POST"])
    def stop_stream():
        result = _ssh(["stop", service])
        return jsonify(
            {
                "success": result.returncode == 0,
                "output": (result.stdout or result.stderr).strip(),
            }
        )

    @bp.route("/status", methods=["GET"])
    def stream_status():
        result = _ssh(["is-active", service])
        status = result.stdout.strip() or "unknown"
        return jsonify(
            {
                "active": status == "active",
                "status": status,
            }
        )

    @bp.route("/stream-info", methods=["GET"])
    def stream_info():
        result = subprocess.run(
            ssh_base + ["cat", status_file],
            capture_output=True,
            text=True,
            timeout=10,
        )
        if result.returncode != 0:
            return jsonify({"error": result.stderr.strip() or "Could not read stream status"})
        try:
            return jsonify(json.loads(result.stdout))
        except json.JSONDecodeError:
            return jsonify({"error": "Invalid JSON in stream status file"})

    return bp
