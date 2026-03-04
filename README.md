# MEDUSA Flask Server - Usage Guide

## Project Structure

```
medusa_project/
├── app.py                           # Main application
├── file_management_blueprint.py     # File API blueprint
├── example_custom_blueprint.py      # Example custom blueprint
├── server_config.yml                # Configuration
│
├── configs/                         # Managed directories
├── experiments/
├── graphs/
├── data/
└── logs/
```

## Quick Start

### 1. Install Dependencies
```bash
pip install flask pyyaml
```

### 2. Run Server
```bash
python app.py
```

### 3. Test
```bash
curl http://localhost:5000/health
curl http://localhost:5000/api/files
```

## Files Explained

### app.py
Main application that:
- Loads `server_config.yml`
- Initializes file manager
- Registers blueprints
- Starts Flask server

### file_management_blueprint.py
Blueprint for file operations:
- `GET /api/files` - List directories
- `GET /api/files/<dir>` - List files
- `GET /api/files/<dir>/<file>` - Download
- `PUT /api/files/<dir>/<file>` - Upload (overwrites!)
- `DELETE /api/files/<dir>/<file>` - Delete

### example_custom_blueprint.py
Shows how to add custom endpoints

## Adding Custom Blueprints

### Create Blueprint
```python
# my_blueprint.py
from flask import Blueprint, jsonify

my_bp = Blueprint('myfeature', __name__, url_prefix='/api/myfeature')

@my_bp.route('/status', methods=['GET'])
def status():
    return jsonify({'status': 'ok'})
```

### Register Blueprint
```python
# run_server.py
from app import MedusaApp
from my_blueprint import my_bp

app = MedusaApp()
app.register_blueprint(my_bp)
app.run()
```

### Test
```bash
python run_server.py
curl http://localhost:5000/api/myfeature/status
```

## Example: MEDUSA Control Blueprint

```python
# medusa_control_blueprint.py
from flask import Blueprint, request, jsonify

medusa_bp = Blueprint('medusa', __name__, url_prefix='/api/medusa')

@medusa_bp.route('/transfer', methods=['POST'])
def transfer():
    data = request.get_json()
    # Implement transfer logic
    return jsonify({'success': True})

# Use it:
# from app import MedusaApp
# from medusa_control_blueprint import medusa_bp
# 
# app = MedusaApp()
# app.register_blueprint(medusa_bp)
# app.run()
```

## Testing

```bash
# Health check
curl http://localhost:5000/health

# List directories
curl http://localhost:5000/api/files

# Upload file
curl -X PUT http://localhost:5000/api/files/configs/test.json \
  -H "Content-Type: application/json" \
  -d '{"test": "data"}'

# Delete file
curl -X DELETE http://localhost:5000/api/files/configs/test.json
```

## See Also

- **CLAUDE_API_GUIDE.md** - Complete API documentation
- **API_RESTRUCTURING.md** - Architecture changes
- **example_custom_blueprint.py** - Blueprint template