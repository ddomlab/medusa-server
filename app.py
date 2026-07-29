"""
MEDUSA Flask Application
Main application entry point
"""

import yaml
from pathlib import Path
from flask import Flask, jsonify, send_from_directory
import logging

from file_management_blueprint import file_mgmt_bp, init_file_manager
from camera_blueprint import camera_bp
from medusa_graph_editor import create_blueprint as graph_editor_blueprint
from medusa_yaml_editor import create_blueprint as yaml_editor_blueprint
from medusa_file_management import create_blueprint as file_management_blueprint
from medusa_live_control import create_blueprint as live_control_blueprint
from control_blueprint import create_blueprint as control_blueprint
from eln_blueprint import create_blueprint as eln_blueprint

logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s')
logger = logging.getLogger(__name__)


class MedusaApp:
    """Main MEDUSA Flask application"""
    
    def __init__(self, config_path: str = "config.yml"):
        self.app = Flask(__name__)
        self.config_path = config_path
        self.managed_dirs = {}
        
        self._load_config()
        init_file_manager(self.managed_dirs)
        self._register_blueprints()
        self._register_base_routes()
        
        logger.info("MEDUSA application initialized")
    
    def _load_config(self):
        """Load server configuration from YAML file"""
        with open(self.config_path, 'r') as f:
            config = yaml.safe_load(f)
        
        for dir_name, dir_path in config.get('managed_directories', {}).items():
            path = Path(dir_path).resolve()
            if not path.exists():
                logger.warning(f"Creating directory: {path}")
                path.mkdir(parents=True, exist_ok=True)
            self.managed_dirs[dir_name] = path
            logger.info(f"Registered '{dir_name}': {path}")
        
        self.host = config.get('server', {}).get('host', '0.0.0.0')
        self.port = config.get('server', {}).get('port', 5000)
        self.debug = config.get('server', {}).get('debug', False)
    
    def _register_blueprints(self):
        """Register all blueprints"""
        self.app.register_blueprint(file_mgmt_bp)
        self.app.register_blueprint(camera_bp, url_prefix='/api/camera')
        self.app.register_blueprint(graph_editor_blueprint(config_path=self.config_path), url_prefix='/graph')
        self.app.register_blueprint(yaml_editor_blueprint(config_path=self.config_path), url_prefix='/program')
        self.app.register_blueprint(file_management_blueprint(config_path=self.config_path), url_prefix='/files')
        self.app.register_blueprint(live_control_blueprint(config_path=self.config_path), url_prefix='/live')
        self.app.register_blueprint(control_blueprint(config_path=self.config_path), url_prefix='/control')
        self.app.register_blueprint(eln_blueprint(config_path=self.config_path), url_prefix='/eln')
        logger.info("Registered file management blueprint at /files")
        logger.info("Registered graph editor blueprint at /graph")
        logger.info("Registered YAML editor blueprint at /program")
        logger.info("Registered live control blueprint at /live")
        logger.info("Registered ELN proxy blueprint at /eln")
    
    def _register_base_routes(self):
        """Register base application routes"""
        
        @self.app.route('/health', methods=['GET'])
        def health_check():
            return jsonify({
                'status': 'healthy',
                'managed_directories': list(self.managed_dirs.keys())
            })
        
        @self.app.route('/', methods=['GET'])
        def index():
            """Serve homepage"""
            return send_from_directory('static/', 'index.html')
        @self.app.route('/logs', methods=['GET'])
        def logs_page():
            """Serve log viewer page"""
            return send_from_directory('static/', 'logs.html')

        @self.app.route('/camera', methods=['GET'])
        def camera_page():
            """Serve camera control page"""
            return send_from_directory('static/', 'camera.html')

        @self.app.route('/camera-live', methods=['GET'])
        def camera_live_page():
            """Serve camera live stream page"""
            return send_from_directory('static/', 'camera-live.html')
    
    def register_blueprint(self, blueprint, **options):
        """Register a custom Flask Blueprint"""
        self.app.register_blueprint(blueprint, **options)
        logger.info(f"Registered custom blueprint: {blueprint.name}")
    
    def run(self):
        """Start the Flask server"""
        logger.info(f"Starting MEDUSA server on {self.host}:{self.port}")
        self.app.run(host=self.host, port=self.port, debug=self.debug, threaded=True)


# Module-level Flask app so WSGI servers can serve `app:app`.
# Gunicorn must run from the repo root (config.yml is resolved relatively).
medusa_app = MedusaApp()
app = medusa_app.app

if __name__ == '__main__':
    medusa_app.run()
