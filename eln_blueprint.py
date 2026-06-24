"""
ELN (electronic lab notebook) experiment lookup proxy.

Endpoint:
  GET /eln/experiments?q=<query>  — proxy to the ELN API with the configured API key attached
"""

import logging
import os
from pathlib import Path
from typing import Optional

import requests
import yaml
from flask import Blueprint, jsonify, request

logger = logging.getLogger(__name__)

ELN_EXPERIMENTS_URL = "https://eln.ddomlab.org/api/v2/experiments/"


def create_blueprint(config_path: str = "config.yml"):
    bp = Blueprint("eln", __name__)

    with open(config_path, "r") as f:
        config = yaml.safe_load(f)

    api_key_path = config.get("eln_api_key_path")

    def _load_api_key() -> Optional[str]:
        """Load the ELN API key from the configured YAML file, falling back to the ELN_API_KEY env var."""
        if api_key_path:
            path = Path(api_key_path).expanduser()
            if path.exists():
                try:
                    key = yaml.safe_load(path.read_text()).get("ELN_API_KEY")
                    if key:
                        return key
                except Exception as exc:
                    logger.warning(f"Could not read {path}: {exc}")
        return os.getenv("ELN_API_KEY") or None

    @bp.route("/experiments", methods=["GET"])
    def list_experiments():
        api_key = _load_api_key()
        if not api_key:
            logger.warning("ELN API key not configured; rejecting experiment lookup")
            return jsonify({"error": "ELN API key not configured"}), 500

        params = {}
        q = request.args.get("q")
        if q:
            params["q"] = q

        try:
            r = requests.get(
                ELN_EXPERIMENTS_URL,
                params=params,
                headers={"Authorization": api_key},
                timeout=10,
            )
            r.raise_for_status()
            return jsonify(r.json())
        except requests.Timeout:
            return jsonify({"error": "ELN request timed out"}), 504
        except requests.ConnectionError:
            return jsonify({"error": "could not reach ELN server"}), 502
        except requests.HTTPError:
            return jsonify({"error": f"ELN server returned {r.status_code}"}), r.status_code

    return bp
