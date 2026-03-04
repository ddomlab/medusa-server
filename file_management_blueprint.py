"""
File Management Blueprint for MEDUSA Flask Server
All file operations under /api/files/
"""

import json
from pathlib import Path
from typing import Dict, Optional
from flask import Blueprint, request, jsonify, send_file
import logging

logger = logging.getLogger(__name__)

# Create blueprint
file_mgmt_bp = Blueprint('file_management', __name__, url_prefix='/api/files')


class FileManager:
    """Handles file operations with security validation"""
    
    def __init__(self, managed_dirs: Dict[str, Path]):
        self.managed_dirs = managed_dirs
    
    def validate_path(self, directory: str, filename: str = None) -> Optional[Path]:
        """
        Validate directory and optionally filename, return full path if valid.
        Returns None if invalid (prevents directory traversal attacks).
        """
        if directory not in self.managed_dirs:
            return None
        
        if filename is None:
            return self.managed_dirs[directory]
        
        file_path = self.managed_dirs[directory] / filename
        
        # Security check: ensure file is within managed directory
        try:
            file_path = file_path.resolve()
            base_path = self.managed_dirs[directory].resolve()
            if not str(file_path).startswith(str(base_path)):
                return None
        except Exception:
            return None
        
        return file_path


# Global file manager instance (set by app.py)
_file_manager: Optional[FileManager] = None


def init_file_manager(managed_dirs: Dict[str, Path]):
    """Initialize the file manager with managed directories"""
    global _file_manager
    _file_manager = FileManager(managed_dirs)
    logger.info("File manager initialized")


@file_mgmt_bp.route('', methods=['GET'])
def list_directories():
    """
    List all managed directories
    
    GET /api/files
    Returns: {"directories": ["configs", "experiments", ...]}
    """
    if _file_manager is None:
        return jsonify({'error': 'File manager not initialized'}), 500
    
    return jsonify({
        'directories': list(_file_manager.managed_dirs.keys())
    })


@file_mgmt_bp.route('/<directory>', methods=['GET'])
def list_files(directory: str):
    """
    List files in a directory
    
    GET /api/files/configs
    GET /api/files/configs?pattern=*.json
    GET /api/files/configs?recursive=true
    
    Query params:
        - pattern: Glob pattern (default: "*")
        - recursive: Search subdirectories (default: false)
    
    Returns: {"directory": "configs", "files": ["file1.json", ...]}
    """
    if _file_manager is None:
        return jsonify({'error': 'File manager not initialized'}), 500
    
    dir_path = _file_manager.validate_path(directory)
    if dir_path is None:
        return jsonify({'error': f"Directory '{directory}' not managed"}), 404
    
    pattern = request.args.get('pattern', '*')
    recursive = request.args.get('recursive', 'false').lower() == 'true'
    
    try:
        if recursive:
            files = [
                str(f.relative_to(dir_path))
                for f in dir_path.rglob(pattern)
                if f.is_file()
            ]
        else:
            files = [
                f.name
                for f in dir_path.glob(pattern)
                if f.is_file()
            ]
        
        return jsonify({
            'directory': directory,
            'files': sorted(files)
        })
    except Exception as e:
        logger.error(f"Error listing files in '{directory}': {e}")
        return jsonify({'error': str(e)}), 500


@file_mgmt_bp.route('/<directory>/<path:filename>', methods=['GET'])
def get_file(directory: str, filename: str):
    """
    Download or read a file
    
    GET /api/files/configs/pump.json
    GET /api/files/configs/pump.json?as_json=true
    
    Query params:
        - as_json: Return parsed JSON (default: false, downloads file)
    
    Returns: File download or JSON object
    """
    if _file_manager is None:
        return jsonify({'error': 'File manager not initialized'}), 500
    
    file_path = _file_manager.validate_path(directory, filename)
    if file_path is None:
        return jsonify({'error': 'Invalid path'}), 403
    
    if not file_path.exists():
        return jsonify({'error': f"File not found: {filename}"}), 404
    
    # Return parsed JSON if requested
    as_json = request.args.get('as_json', 'false').lower() == 'true'
    if as_json and file_path.suffix == '.json':
        try:
            with open(file_path, 'r') as f:
                content = json.load(f)
            return jsonify(content)
        except json.JSONDecodeError as e:
            return jsonify({'error': f'Invalid JSON: {e}'}), 400
    
    return send_file(file_path, as_attachment=True)


@file_mgmt_bp.route('/<directory>/<path:filename>', methods=['PUT'])
def upload_file(directory: str, filename: str):
    """
    Upload a file (always overwrites if exists)
    
    PUT /api/files/configs/pump.json
    Body: JSON object, raw data, or multipart file
    
    Always overwrites existing files.
    Creates parent directories if needed.
    
    Returns: {"success": true, "file": "pump.json", "overwritten": true/false}
    """
    if _file_manager is None:
        return jsonify({'error': 'File manager not initialized'}), 500
    
    file_path = _file_manager.validate_path(directory, filename)
    if file_path is None:
        return jsonify({'error': 'Invalid path'}), 403
    
    # Track if we're overwriting
    existed = file_path.exists()
    
    # Create parent directories if needed
    file_path.parent.mkdir(parents=True, exist_ok=True)
    
    try:
        # Handle JSON content
        if request.is_json:
            content = request.get_json()
            with open(file_path, 'w') as f:
                json.dump(content, f, indent=2)
            logger.info(f"{'Overwrote' if existed else 'Created'} JSON: {file_path}")
        
        # Handle multipart file upload
        elif 'file' in request.files:
            file = request.files['file']
            file.save(file_path)
            logger.info(f"{'Overwrote' if existed else 'Uploaded'} file: {file_path}")
        
        # Handle raw data
        else:
            with open(file_path, 'wb') as f:
                f.write(request.data)
            logger.info(f"{'Overwrote' if existed else 'Wrote'} raw data: {file_path}")
        
        return jsonify({
            'success': True,
            'file': filename,
            'overwritten': existed
        }), 200
        
    except Exception as e:
        logger.error(f"Error writing file '{filename}': {e}")
        return jsonify({'error': str(e)}), 500


@file_mgmt_bp.route('/<directory>/<path:filename>', methods=['DELETE'])
def delete_file(directory: str, filename: str):
    """
    Delete a file
    
    DELETE /api/files/configs/old_config.json
    
    Returns: {"success": true, "file": "old_config.json"}
    """
    if _file_manager is None:
        return jsonify({'error': 'File manager not initialized'}), 500
    
    file_path = _file_manager.validate_path(directory, filename)
    if file_path is None:
        return jsonify({'error': 'Invalid path'}), 403
    
    if not file_path.exists():
        return jsonify({'error': f"File not found: {filename}"}), 404
    
    try:
        file_path.unlink()
        logger.info(f"Deleted: {file_path}")
        return jsonify({
            'success': True,
            'file': filename
        }), 200
    except Exception as e:
        logger.error(f"Error deleting file '{filename}': {e}")
        return jsonify({'error': str(e)}), 500
