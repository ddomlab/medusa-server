"""Camera stream control via SSH to picam"""

import subprocess
from flask import Blueprint, jsonify

camera_bp = Blueprint('camera', __name__)

_SSH_PREFIX = [
    '/usr/bin/ssh',
    '-o', 'BatchMode=yes',
    '-o', 'ConnectTimeout=5',
    'picam@picam',
    'systemctl', '--user',
]


def _ssh(args):
    result = subprocess.run(
        _SSH_PREFIX + args,
        capture_output=True,
        text=True,
        timeout=10,
    )
    return result


@camera_bp.route('/start', methods=['POST'])
def start_stream():
    result = _ssh(['start', 'stream.service'])
    return jsonify({
        'success': result.returncode == 0,
        'output': (result.stdout or result.stderr).strip(),
    })


@camera_bp.route('/stop', methods=['POST'])
def stop_stream():
    result = _ssh(['stop', 'stream.service'])
    return jsonify({
        'success': result.returncode == 0,
        'output': (result.stdout or result.stderr).strip(),
    })


@camera_bp.route('/status', methods=['GET'])
def stream_status():
    result = _ssh(['is-active', 'stream.service'])
    status = result.stdout.strip() or 'unknown'
    return jsonify({
        'active': status == 'active',
        'status': status,
    })
