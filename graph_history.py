"""
Read-only mirror of the runner's last-used-graph record.

The MEDUSA runner (`medusa_runner.graph_history`) records, for every live run,
which machine graph a protocol used and a content hash of that graph. This
module reads the same file so the server can warn *before* launching that a
protocol is about to run against a different graph — or against the same
graph file after it was edited.

The two implementations live in different repos and different venvs on
purpose; the JSON file is the contract between them. Keep the format and the
status vocabulary in sync with
`MEDUSA/src/medusa_runner/graph_history.py`, which owns writing it.
"""

import hashlib
import json
from pathlib import Path

HISTORY_FILENAME = "graph_history.json"


def graph_hash(graph_path: Path | None) -> str | None:
    """Content hash of a graph file as ``sha256:<hex>``; None if unreadable.

    Hashes canonical JSON (sorted keys, no whitespace) so that a cosmetic
    re-save by the graph editor does not read as a change.
    """
    if graph_path is None:
        return None
    try:
        raw = Path(graph_path).read_bytes()
    except OSError:
        return None
    try:
        canonical = json.dumps(json.loads(raw.decode("utf-8")), sort_keys=True, separators=(",", ":")).encode(
            "utf-8"
        )
    except (ValueError, UnicodeDecodeError):
        canonical = raw
    return "sha256:" + hashlib.sha256(canonical).hexdigest()


def load_history(history_file: Path) -> dict:
    """Program → record map. Missing or corrupt files read as empty."""
    try:
        data = json.loads(Path(history_file).read_text())
    except (OSError, ValueError):
        return {}
    programs = data.get("programs")
    return programs if isinstance(programs, dict) else {}


def check(
    history_file: Path,
    program: str,
    graph_layout: str | None,
    graph_path: Path | None,
) -> dict:
    """Compare the graph a program is about to use with the last recorded one.

    status: ok | new | changed_file | changed_content | missing | no_graph.
    ``changed`` is True only for the two cases worth stopping the user for.
    """
    current_hash = graph_hash(graph_path)
    previous = load_history(history_file).get(program)

    if not graph_layout:
        status = "no_graph"
    elif current_hash is None:
        status = "missing"
    elif previous is None:
        status = "new"
    elif previous.get("graph_layout") != graph_layout:
        status = "changed_file"
    elif previous.get("graph_hash") != current_hash:
        status = "changed_content"
    else:
        status = "ok"

    return {
        "status": status,
        "changed": status in ("changed_file", "changed_content"),
        "program": program,
        "graph_layout": graph_layout,
        "graph_hash": current_hash,
        "previous": previous,
    }


def describe(result: dict) -> str:
    """One-line human-readable summary of a :func:`check` result."""
    short = (result.get("graph_hash") or "")[7:15]
    prev = result.get("previous") or {}
    prev_short = (prev.get("graph_hash") or "")[7:15]
    status = result["status"]
    if status == "changed_file":
        return (
            f"{result['program']} last ran with graph '{prev.get('graph_layout')}' "
            f"({prev_short}, {prev.get('last_used')}) but is now set to "
            f"'{result['graph_layout']}' ({short})."
        )
    if status == "changed_content":
        return (
            f"Graph '{result['graph_layout']}' has been edited since {result['program']} "
            f"last ran with it ({prev_short} on {prev.get('last_used')} → {short})."
        )
    if status == "new":
        return (
            f"No previous graph recorded for {result['program']} (now '{result['graph_layout']}', {short})."
        )
    if status == "missing":
        return f"Graph file not found for {result['program']}."
    if status == "no_graph":
        return f"{result['program']} declares no graph_layout."
    return f"{result['program']} is using its usual graph '{result['graph_layout']}' ({short})."
