"""Camera stream control via SSH to picam"""

import json
import subprocess
from flask import Blueprint, jsonify

camera_bp = Blueprint("camera", __name__)

_SSH_BASE = [
    "/usr/bin/ssh",
    "-o",
    "BatchMode=yes",
    "-o",
    "ConnectTimeout=5",
    "picam@picam",
]

_SSH_PREFIX = _SSH_BASE + ["systemctl", "--user"]

_STREAM_STATUS_PATH = "/home/picam/youtube-stream-dashboard/stream_status.json"


def _ssh(args):
    result = subprocess.run(
        _SSH_PREFIX + args,
        capture_output=True,
        text=True,
        timeout=10,
    )
    return result


@camera_bp.route("/start", methods=["POST"])
def start_stream():
    result = _ssh(["start", "stream.service"])
    return jsonify(
        {
            "success": result.returncode == 0,
            "output": (result.stdout or result.stderr).strip(),
        }
    )


@camera_bp.route("/stop", methods=["POST"])
def stop_stream():
    result = _ssh(["stop", "stream.service"])
    return jsonify(
        {
            "success": result.returncode == 0,
            "output": (result.stdout or result.stderr).strip(),
        }
    )


@camera_bp.route("/status", methods=["GET"])
def stream_status():
    result = _ssh(["is-active", "stream.service"])
    status = result.stdout.strip() or "unknown"
    return jsonify(
        {
            "active": status == "active",
            "status": status,
        }
    )


@camera_bp.route("/stream-info", methods=["GET"])
def stream_info():
    result = subprocess.run(
        _SSH_BASE + ["cat", _STREAM_STATUS_PATH],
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
