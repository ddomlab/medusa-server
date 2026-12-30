# MEDUSA Flask Server - Usage Guide

## Quick Start

```bash
uv sync                                        # needs ../medusa-apps, see "Editors on another device"
mkdir -p ~/medusa-data/config
cp config-ex.yml ~/medusa-data/config/server.yml   # then edit
export MEDUSA_WORKDIR=~/medusa-data
uv run python app.py
curl http://localhost:5000/health
```

With gunicorn, from this folder: `uv run gunicorn -b 0.0.0.0:5000 --threads 8 app:app`,
or `"app:create_app('/path/to/server.yml')"` for a specific config file. Use one
worker process.

## Where things are

Nothing specific to one machine has to be inside the code:

```
~/medusa-data/            control.workdir, or $MEDUSA_WORKDIR
├── config/
│   ├── server.yml        this server's settings (see config-ex.yml)
│   ├── apikey.yaml       ELN_API_KEY: ...
│   ├── default_settings/, live_control.yaml   added by the runner if missing
│   └── graph_history.json
├── programs/  graphs/  logs/
~/medusa-apps-data/       apps_home: editor schemas changed in the browser
```

The config file is looked for in: `--config`, `$MEDUSA_WORKDIR/config/server.yml`,
then `config.yml` in the current folder. A setting in the file wins over the
environment variable. The start of the log says which file and folder are used.

The files the runner and server share during a run stay in `/tmp`. The runner's
paths are fixed, so they can't be changed in the config (`settings.py` lists them).

### Moving an existing device to a data folder

`scripts/move_data_folder.py` copies the data out of the checkouts and writes
`server.yml` from the current `config.yml`. It never moves, deletes or overwrites
anything, and without `--apply` it only shows the plan.

Run it **before updating the checkouts**, because the MEDUSA update removes
`config/default_settings` and `config/live_control.yaml`:

```bash
cd ~/medusa-server
git fetch
git show origin/main:scripts/move_data_folder.py > ~/move_data_folder.py
.venv/bin/python ~/move_data_folder.py            # check the plan
.venv/bin/python ~/move_data_folder.py --apply    # prints the remaining steps
```

`--server`, `--medusa`, `--apps`, `--data` and `--apps-data` change the folders.

### Editors on another device

The graph editor, YAML editor and live control come from medusa-apps and are
served here by default. To run them elsewhere:

1. On the other device, install medusa-apps and start `medusa-apps` (see its
   README) with `server_url` and `home_url` pointing at this server, and `host: 0.0.0.0`.
2. Here, set `apps_url: http://<other device>:5002`. The home page links stay the
   same; `/graph`, `/program` and `/live` redirect.
3. Optionally leave the package out: `uv sync --frozen --no-group apps`, then start
   with `.venv/bin/python app.py`. `--frozen` is needed if there is no
   `../medusa-apps` folder.

The runner has to stay on this device.

There is no login on either side. Anyone who can reach this port can start a run
or delete files, so limit both ports to the devices that need them.

## Updating the device

`medusa_deploy.py` updates the MEDUSA, medusa-apps and medusa-server checkouts
together. Set `deploy.restart` in `server.yml` first, then run it with this
server's Python:

```bash
.venv/bin/python medusa_deploy.py status            # installed and available commits
.venv/bin/python medusa_deploy.py update            # install the newest main
.venv/bin/python medusa_deploy.py preview feature/x # test server only, simulated hardware
.venv/bin/python medusa_deploy.py use feature/x     # install a branch to try it on the hardware
.venv/bin/python medusa_deploy.py use main          # back to main
.venv/bin/python medusa_deploy.py rollback          # back to what was installed before
.venv/bin/python medusa_deploy.py auto on           # install main automatically
```

A feature that spans repositories uses the same branch name in each one.
Repositories without that branch use `main`.

Each update:

1. Downloads the new code to a temporary folder. A test server there opens the
   pages, then compiles and simulates a program with this device's own drivers.
   Any error in the log rejects the new code.
2. Waits for the run lock, so no experiment is running and none can start.
3. Changes the checkouts, restarts the server and checks that `/health` reports
   the new commits. If not, it puts the old code back and restarts again.

With `auto on`, a systemd timer does this every five minutes. It waits until
`main` has been unchanged for ten minutes, so that pull requests merged one after
another are installed together. It reports updates and failures to Slack, and
does not retry rejected commits. `use <branch>` and `rollback` pause it until
`use main`.

Things to know:

- The checkouts are left on a commit instead of a branch ("detached HEAD"), so
  use this script on the device and not `git pull`. It refuses to run if a
  checkout has local changes or commits that are not on GitHub.
- It never changes the device drivers. If the runner needs a new or newer
  package, the check fails until you install that package by hand.
- What is installed is recorded in `<workdir>/config/deploy.json`.

## Files Explained

### app.py
Reads the settings (`settings.py`), registers the blueprints and starts the server.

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

## Versions in the ELN

A run with an ELN ID uploads `versions.yaml` with the git commit of each part.
The runner finds its own and the drivers' commits; this server passes along its
commit and medusa-apps' (`versions.py`), read when the server started. `-dirty`
after a commit means tracked files had local edits. Packages installed from PyPI
show a version number instead.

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

Opens on http://127.0.0.1:5001 (`--port` to change). It ignores your config file
and touches nothing outside its folder, so it runs on any machine, including
the lab machine during a real experiment:

- **START, COMPILE and SIMULATE** launch the real runner from `../MEDUSA/.venv` (or `$MEDUSA_REPO/.venv`)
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
