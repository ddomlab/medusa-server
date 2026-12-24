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

### control_blueprint.py
Starts and stops the experiment runner, and guards against running a protocol
against the wrong machine graph. See "Graph change guard" below.

### graph_history.py
Read-only mirror of the runner's record of which machine graph the device
last ran live with. The runner
(`MEDUSA/src/medusa_runner/graph_history.py`) owns writing that file; this
module only reads it, so the two can live in separate venvs.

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

## Graph change guard

The machine has one physical configuration at a time. As soon as the hardware
connects on every *live* run, the runner records, in
`<workdir>/config/graph_history.json`, which graph the device is using, which
program ran, and a hash of the graph's contents (canonical JSON, so a cosmetic
re-save by the graph editor is not flagged). The history is per device, not
per program: the next run of *any* program is compared against the last live
run. Dry-runs and sims are deliberately not recorded, so a scratch graph
cannot overwrite what the machine really uses.

- `GET /control/graph-check?yaml_file=<name>[&graph_override=<name>]` returns
  `{status, changed, graph_layout, graph_hash, previous, message}`, where
  status is `ok`, `new`, `changed_file`, `changed_content`, `missing`, or
  `no_graph`.
- `POST /control/start` refuses with **409** and `reason: "graph_changed"`
  when status is `changed_file` or `changed_content`. Re-post the same body
  with `"ack_graph": true` to launch anyway.

The homepage shows the current graph and its short hash under the launch row
and raises a confirmation dialog on the 409; both medusa-tui front-ends prompt
with `y` to confirm.

Optional `control:` keys: `graphs_dir`, `graph_history_file` (defaults shown in
`config-ex.yml`).

## Import from ELN

"Import from ELN" on the homepage copies the program and machine graph attached
to an ELN experiment onto this device and selects the program. It calls
`POST /eln/experiments/<id>/import` (`eln_blueprint.py`, `eln_import.py`):

- **Program**: `instructions.yaml` if attached, otherwise the newest YAML with
  `metadata`, `experiment` and `treatments` sections.
- **Graph**: `graph.json` if attached, otherwise the newest JSON that is a valid
  graph and has every node the program uses. An unusable `graph.json` is an
  error rather than a reason to try other files.
- Both are required; otherwise nothing is saved and the answer is **422**.
- Files are saved as `eln<id>_<name>`, never overwriting a different file. If
  the same graph is already in `graphs/`, that file is used instead. The saved
  program's `graph_layout` points at the graph that was chosen.

The ELN Experiment ID field is left alone, so a run isn't reported to the
imported experiment unless you enter its ID.

## Testing

### Test server

```bash
uv run python app.py --test                # fresh temporary folder, removed on exit
uv run python app.py --test ~/medusa-test  # keep files between runs
```

Opens on http://127.0.0.1:5001 (`--port` to change). It ignores `config.yml`
and touches nothing outside its folder, so it runs on any machine, including
the lab machine during a real experiment:

- **START, COMPILE and SIMULATE** launch the real runner from `../MEDUSA/.venv`
  through `sandbox/runner.py`, which only allows simulated hardware. START
  still behaves like a live run: stage timing, manual interventions, live
  commands, graph-change warnings and ELN uploads. Without that repo the pages
  still work, but these three buttons fail.
- **ELN** is an in-memory fake with experiments 101-108 covering the import
  cases. A run given one of those IDs uploads its results there.
- **Camera** start/stop only toggles a flag.

Example programs and graphs come from `sandbox/seed/`.

### Automated tests

```bash
uv run --with pytest --with pytest-xdist --with-editable ./medusa-tui pytest -n 4   # about 40 s
```

They use the same setup. Tests that launch the runner are skipped without
`../MEDUSA/.venv`.

### By hand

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
