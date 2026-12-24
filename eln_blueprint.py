"""
ELN (electronic lab notebook) experiment lookup proxy.

Endpoints:
  GET  /eln/experiments?q=<query>    — proxy to the ELN API with the configured API key attached
  POST /eln/experiments/<id>/import  — save the experiment's attached program and graph on this device
"""

import logging
import os
from pathlib import Path
from typing import Optional

import requests
import yaml
from flask import Blueprint, jsonify, request

import eln_import

logger = logging.getLogger(__name__)

DEFAULT_ELN_URL = "https://eln.ddomlab.org/api/v2/experiments"


class ElnError(Exception):
    """An ELN request failed; carries the HTTP status to answer with."""

    def __init__(self, message: str, status: int):
        super().__init__(message)
        self.status = status


def create_blueprint(config_path: str = "config.yml"):
    bp = Blueprint("eln", __name__)

    with open(config_path, "r") as f:
        config = yaml.safe_load(f)

    api_key_path = config.get("eln_api_key_path")
    experiments_url = config.get("eln_url", DEFAULT_ELN_URL).rstrip("/") + "/"

    # Where imports are saved; same keys and defaults as control_blueprint.
    ctrl = config.get("control", {})
    workdir = Path(ctrl.get("workdir", "~/MEDUSA")).expanduser()
    programs_dir = Path(
        ctrl.get("programs_dir", ctrl.get("tasks_yaml_dir", "~/MEDUSA/programs"))
    ).expanduser()
    graphs_dir = Path(ctrl.get("graphs_dir", workdir / "graphs")).expanduser()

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

    def _eln_get(path: str = "", params: dict | None = None) -> requests.Response:
        """GET a path below the ELN experiments endpoint; raises ElnError on any failure."""
        api_key = _load_api_key()
        if not api_key:
            logger.warning("ELN API key not configured; rejecting ELN request")
            raise ElnError("ELN API key not configured", 500)
        try:
            r = requests.get(
                experiments_url + path,
                params=params,
                headers={"Authorization": api_key},
                timeout=10,
            )
            r.raise_for_status()
            return r
        except requests.Timeout:
            raise ElnError("ELN request timed out", 504)
        except requests.HTTPError:
            raise ElnError(f"ELN server returned {r.status_code}", r.status_code)
        except requests.RequestException:
            raise ElnError("could not reach ELN server", 502)

    @bp.errorhandler(ElnError)
    def handle_eln_error(exc: ElnError):
        return jsonify({"error": str(exc)}), exc.status

    @bp.route("/experiments", methods=["GET"])
    def list_experiments():
        q = request.args.get("q")
        return jsonify(_eln_get(params={"q": q} if q else {}).json())

    @bp.route("/experiments/<int:exp_id>/import", methods=["POST"])
    def import_experiment(exp_id: int):
        """Save the experiment's program and graph; see eln_import for how they are chosen."""

        def download(upload: dict) -> bytes:
            return _eln_get(f"{exp_id}/uploads/{upload['id']}", {"format": "binary"}).content

        uploads = _eln_get(f"{exp_id}/uploads").json()
        try:
            result = eln_import.import_experiment(exp_id, uploads, download, programs_dir, graphs_dir)
        except eln_import.ImportFailed as exc:
            return jsonify({"error": str(exc)}), 422
        except OSError as exc:
            logger.error(f"Could not save import from ELN experiment {exp_id}: {exc}")
            return jsonify({"error": f"could not save files: {exc}"}), 500
        logger.info(f"Imported ELN experiment {exp_id}: {result}")
        return jsonify(result)

    return bp
