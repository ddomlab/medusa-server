"""
MEDUSA Flask Application
Main application entry point

  python app.py [--config FILE]    serve
  python app.py --test [DIR]       serve a self-contained test setup (see sandbox/)

Without --config, the settings come from $MEDUSA_WORKDIR/config/server.yml, or
config.yml in the current folder.

The editors and live control (medusa-apps) are served here when the package is
installed. With `apps_url` set, they run elsewhere and /graph, /program and
/live redirect there.
"""

import argparse
import html
import json
from importlib.util import find_spec
from pathlib import Path
from flask import Flask, jsonify, redirect, request, send_from_directory
import logging

from file_management_blueprint import file_mgmt_bp, init_file_manager
from camera_blueprint import create_blueprint as camera_blueprint
from control_blueprint import create_blueprint as control_blueprint
from eln_blueprint import create_blueprint as eln_blueprint
from settings import Settings
from versions import collect_versions

logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s")
logger = logging.getLogger(__name__)

DEFAULT_CAMERA_LIVE_URL = "http://picam:8889/cam/"  # as written in static/camera-live.html


class MedusaApp:
    """Main MEDUSA Flask application"""

    def __init__(
        self, config_path: str | Path | None = None, custom_camera_blueprint=None, test_mode: bool = False
    ):
        self.app = Flask(__name__)
        self.settings = Settings(config_path, test_mode)
        logger.info(f"Settings from {self.settings.config_path}, data folder {self.settings.workdir}")
        self.camera_blueprint = custom_camera_blueprint or camera_blueprint(self.settings.camera)
        self.test_mode = test_mode
        self.managed_dirs = {}
        self.versions = collect_versions()  # of the code now running, whatever happens to the checkout later

        self._create_managed_dirs()
        init_file_manager(self.managed_dirs)
        self._register_blueprints()
        self._register_apps()
        self._register_base_routes()

        logger.info("MEDUSA application initialized")

    def _create_managed_dirs(self):
        for dir_name, dir_path in self.settings.managed_directories.items():
            path = dir_path.resolve()
            if not path.exists():
                logger.warning(f"Creating directory: {path}")
                path.mkdir(parents=True, exist_ok=True)
            self.managed_dirs[dir_name] = path
            logger.info(f"Registered '{dir_name}': {path}")

    def _register_blueprints(self):
        self.app.register_blueprint(file_mgmt_bp)
        self.app.register_blueprint(self.camera_blueprint, url_prefix="/api/camera")
        self.app.register_blueprint(control_blueprint(self.settings), url_prefix="/control")
        self.app.register_blueprint(eln_blueprint(self.settings), url_prefix="/eln")

    def _register_apps(self):
        """The graph editor, YAML editor and live control: served here, or redirected to."""
        if self.settings.apps_url:
            self._register_app_routes(self._redirect_to_apps)
            logger.info(f"Editors and live control redirect to {self.settings.apps_url}")
        elif find_spec("medusa_graph_editor") is None:
            self._register_app_routes(self._apps_missing)
            logger.warning("medusa-apps is not installed and apps_url is not set: no editors or live control")
        else:
            from medusa_file_management import create_blueprint as file_management_blueprint
            from medusa_graph_editor import create_blueprint as graph_editor_blueprint
            from medusa_live_control import create_blueprint as live_control_blueprint
            from medusa_yaml_editor import create_blueprint as yaml_editor_blueprint

            for create, prefix in (
                (graph_editor_blueprint, "/graph"),
                (yaml_editor_blueprint, "/program"),
                (live_control_blueprint, "/live"),
                (file_management_blueprint, "/files"),
            ):
                self.app.register_blueprint(
                    create(config_path=str(self.settings.config_path)), url_prefix=prefix
                )

    def _register_app_routes(self, view):
        for name in ("graph", "program", "live"):
            self.app.add_url_rule(f"/{name}/", f"apps_{name}", view, defaults={"path": f"{name}/"})
            self.app.add_url_rule(
                f"/{name}/<path:rest>", f"apps_{name}_path", view, defaults={"path": f"{name}/"}
            )

    def _redirect_to_apps(self, path: str, rest: str = ""):
        query = f"?{request.query_string.decode()}" if request.query_string else ""
        return redirect(f"{self.settings.apps_url}/{path}{rest}{query}")

    def _apps_missing(self, path: str, rest: str = ""):
        return (
            "The MEDUSA editors are not installed on this server. Install medusa-apps here, or set "
            f"apps_url in {html.escape(str(self.settings.config_path))} to the device that runs them.",
            503,
        )

    def _register_base_routes(self):
        """Register base application routes"""

        @self.app.route("/health", methods=["GET"])
        def health_check():
            return jsonify(
                {
                    "status": "healthy",
                    "managed_directories": list(self.managed_dirs.keys()),
                    "test_mode": self.test_mode,
                    "pth_dashboard_url": self.settings.pth_dashboard_url,
                    "versions": self.versions,
                    "trial_branch": self._trial_branch(),
                }
            )

        @self.app.route("/", methods=["GET"])
        def index():
            """Serve homepage"""
            return send_from_directory("static/", "index.html")

        @self.app.route("/logs", methods=["GET"])
        def logs_page():
            """Serve log viewer page"""
            return send_from_directory("static/", "logs.html")

        @self.app.route("/camera", methods=["GET"])
        def camera_page():
            """Serve camera control page"""
            return send_from_directory("static/", "camera.html")

        @self.app.route("/camera-live", methods=["GET"])
        def camera_live_page():
            """Serve camera live stream page"""
            page = (Path(self.app.root_path) / "static" / "camera-live.html").read_text()
            live_url = self.settings.camera.get("live_url")
            return page.replace(DEFAULT_CAMERA_LIVE_URL, html.escape(live_url)) if live_url else page

    def _trial_branch(self) -> str | None:
        """The feature branch medusa_deploy.py installed here, or None on main."""
        try:
            follow = json.loads(self.settings.deploy_state.read_text()).get("follow")
        except (OSError, ValueError):
            return None
        return follow if follow != "main" else None

    def register_blueprint(self, blueprint, **options):
        """Register a custom Flask Blueprint"""
        self.app.register_blueprint(blueprint, **options)
        logger.info(f"Registered custom blueprint: {blueprint.name}")

    def run(self):
        """Start the Flask server"""
        settings = self.settings
        logger.info(f"Starting MEDUSA server on {settings.host}:{settings.port}")
        self.app.run(host=settings.host, port=settings.port, debug=settings.debug, threaded=True)


def create_app(config: str | None = None) -> Flask:
    """For a WSGI server that should use a given config file: `gunicorn "app:create_app('server.yml')"`."""
    return MedusaApp(config).app


def __getattr__(name: str):
    """Build the Flask app when a WSGI server asks for `app:app`.

    Gunicorn must run from the repo root, where this module is. Built on demand
    so that importing this module, as --test and the tests do, doesn't need a
    config file.
    """
    if name in ("app", "medusa_app"):
        medusa_app = MedusaApp()
        globals().update(medusa_app=medusa_app, app=medusa_app.app)
        return globals()[name]
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def main():
    parser = argparse.ArgumentParser(description="MEDUSA server")
    parser.add_argument(
        "--config", metavar="FILE", help="default: $MEDUSA_WORKDIR/config/server.yml, then ./config.yml"
    )
    parser.add_argument(
        "--test",
        nargs="?",
        const="",
        metavar="DIR",
        help="run with simulated hardware and a fake ELN and camera, ignoring the config file; "
        "files go to DIR and are kept, or to a temporary folder if DIR is omitted",
    )
    parser.add_argument("--port", type=int, default=5001, help="port for --test (default: 5001)")
    args = parser.parse_args()

    if args.test is None:
        MedusaApp(args.config).run()
    else:
        import sandbox

        sandbox.run(args.test or None, args.port)


if __name__ == "__main__":
    main()
