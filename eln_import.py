"""
Turn the attachments of an ELN experiment into a runnable program + graph pair.

No Flask or HTTP here: `eln_blueprint` supplies the upload list and a function
that downloads one upload, and this module picks the files and saves them into
the runner's programs/ and graphs/ directories.

The runner attaches instructions.yaml, versions.yaml, compiled.yaml, graph.json
and pth.json to an experiment, so a file extension alone doesn't identify a
program or a graph; the contents are checked as well.
"""

import json
import re
from collections.abc import Callable
from pathlib import Path

import yaml

# Attached by the runner, never a program or a graph: not worth downloading.
RUNNER_OUTPUTS = {"versions.yaml", "compiled.yaml", "pth.json"}

# What a run attaches its own program and graph as. An import prefers these.
RUN_INPUTS = {"instructions.yaml", "graph.json"}

# Medusa rejects any other link type (MedusaGraph.EDGE_TYPES).
LINK_TYPES = {"volumetric", "gas", "thermal", "mechanical"}

# Program keys whose values name graph nodes, at any nesting level.
NODE_KEYS = {"source", "destination", "pump_id", "rinse_source", "hotplate", "vials"}


class ImportFailed(Exception):
    """The experiment has no usable program/graph pair; the message is shown to the user."""


def program_error(cfg) -> str | None:
    """Why a parsed YAML file isn't an experiment program, or None if it is one."""
    if not isinstance(cfg, dict) or not isinstance(cfg.get("metadata"), dict):
        return "no metadata section"
    for key in ("experiment", "treatments"):
        if not isinstance(cfg.get(key), list):
            return f"no {key} list"
    return None


def graph_error(graph) -> str | None:
    """Why a parsed JSON file isn't a machine graph, or None if it is one."""
    if not isinstance(graph, dict):
        return "not a graph"
    nodes, links = graph.get("nodes"), graph.get("links")
    if not isinstance(nodes, list) or not isinstance(links, list) or not nodes:
        return "no nodes/links lists"
    names = set()
    for node in nodes:
        if not isinstance(node, dict) or not all(isinstance(node.get(k), str) for k in ("name", "type")):
            return "a node has no name or type"
        names.add(node["name"])
    for link in links:
        if not isinstance(link, dict):
            return "a link is not a mapping"
        for end in (link.get("source"), link.get("target")):
            if not isinstance(end, str) or end not in names:
                return f"a link refers to unknown node {end!r}"
        if link.get("type") not in LINK_TYPES:
            return f"unknown link type {link.get('type')!r}"
    return None


def referenced_nodes(value) -> set[str]:
    """Names of all graph nodes a program refers to."""
    found: set[str] = set()
    if isinstance(value, list):
        for item in value:
            found |= referenced_nodes(item)
    elif isinstance(value, dict):
        for key, item in value.items():
            if key in NODE_KEYS:
                found |= {n for n in (item if isinstance(item, list) else [item]) if isinstance(n, str) and n}
            else:
                found |= referenced_nodes(item)
        prefix, count = value.get("vial_prefix"), value.get("num_replicates")
        if prefix and isinstance(count, int):
            found |= {f"{prefix}{i + 1}" for i in range(count)}
    return found


def missing_nodes(cfg: dict, graph: dict) -> list[str]:
    """Nodes the program refers to that the graph doesn't have."""
    return sorted(referenced_nodes(cfg) - {n["name"] for n in graph["nodes"]})


def _candidates(uploads: list[dict], suffixes: tuple[str, ...], preferred: str) -> list[dict]:
    """Uploads with one of the suffixes: the preferred name first, then newest first."""
    named = [(u, str(u.get("real_name") or "").lower()) for u in uploads]
    matching = [(u, n) for u, n in named if n.endswith(suffixes) and n not in RUNNER_OUTPUTS]
    matching.sort(key=lambda un: (un[1] == preferred, un[0]["id"]), reverse=True)
    return [u for u, _ in matching]


def _pick_program(uploads: list[dict], download: Callable[[dict], bytes]) -> tuple[dict, str, dict]:
    rejected = []
    for upload in _candidates(uploads, (".yaml", ".yml"), "instructions.yaml"):
        try:
            text = download(upload).decode("utf-8-sig")
            cfg = yaml.safe_load(text)
            error = program_error(cfg)
        except (ValueError, yaml.YAMLError):
            error = "not valid YAML"
        if error is None:
            return upload, text, cfg
        rejected.append(f"{upload['real_name']} ({error})")
    detail = f" Checked: {', '.join(rejected)}." if rejected else ""
    raise ImportFailed(f"This experiment has no program .yaml attached.{detail}")


def _pick_graph(
    uploads: list[dict], download: Callable[[dict], bytes], cfg: dict | None
) -> tuple[dict, bytes, dict]:
    """graph.json if attached, otherwise the newest JSON that is a graph fitting the program, if given."""
    rejected = []
    for upload in _candidates(uploads, (".json",), "graph.json"):
        is_graph_json = upload["real_name"].lower() == "graph.json"
        raw = download(upload)
        try:
            graph = json.loads(raw)
            error = graph_error(graph)
        except ValueError:
            error = "not valid JSON"
        if error is None and cfg is not None and not is_graph_json:
            missing = missing_nodes(cfg, graph)
            if missing:
                error = f"lacks {', '.join(missing)}"
        if error is None:
            return upload, raw, graph
        if is_graph_json:
            # Don't quietly swap in another graph for the one that was meant.
            raise ImportFailed(f"The attached graph.json is not usable: {error}.")
        rejected.append(f"{upload['real_name']} ({error})")
    detail = f" Checked: {', '.join(rejected)}." if rejected else ""
    raise ImportFailed(
        f"This experiment has no graph.json or other {'compatible ' if cfg else ''}graph attached.{detail}"
    )


def _slug(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9_-]+", "_", name).strip("_")


def _save(directory: Path, stem: str, suffix: str, content: bytes) -> str:
    """Save without overwriting a different file, adding _2, _3... as needed. Returns the filename."""
    directory.mkdir(parents=True, exist_ok=True)
    n = 1
    while True:
        path = directory / (f"{stem}{suffix}" if n == 1 else f"{stem}_{n}{suffix}")
        try:
            with open(path, "xb") as f:
                f.write(content)
            return path.name
        except FileExistsError:
            if path.read_bytes() == content:
                return path.name
        n += 1


def _find_same_graph(graphs_dir: Path, graph: dict, declared: str) -> str | None:
    """A graph already on this device with the same contents, preferring the declared name.

    The graph-change guard compares filenames too, so saving a second copy
    under a new name would raise a false warning.
    """
    for path in [graphs_dir / declared, *sorted(graphs_dir.glob("*.json"))]:
        try:
            if json.loads(path.read_bytes()) == graph:
                return path.name
        except (OSError, ValueError):
            continue
    return None


def _save_graph(exp_id: int, graphs_dir: Path, declared: str, raw: bytes, graph: dict) -> tuple[str, bool]:
    """Returns the filename, and whether an identical graph was already there."""
    declared = Path(declared).name
    existing = _find_same_graph(graphs_dir, graph, declared)
    if existing is not None:
        return existing, True
    stem = f"eln{exp_id}_{_slug(Path(declared).stem) or 'graph'}"
    return _save(graphs_dir, stem, ".json", raw), False


def _set_graph_layout(text: str, cfg: dict, graph_file: str) -> str:
    """Point the program at graph_file, keeping its formatting and comments where possible."""
    if cfg["metadata"].get("graph_layout") == graph_file:
        return text
    wanted = {**cfg, "metadata": {**cfg["metadata"], "graph_layout": graph_file}}
    edited = re.sub(r"(?m)^([ \t]+graph_layout:)[^\r\n]*", rf"\g<1> {graph_file}", text, count=1)
    try:
        if yaml.safe_load(edited) == wanted:
            return edited
    except (ValueError, yaml.YAMLError):
        pass
    return yaml.safe_dump(wanted, sort_keys=False, allow_unicode=True)


def import_experiment(
    exp_id: int,
    uploads: list[dict],
    download: Callable[[dict], bytes],
    programs_dir: Path,
    graphs_dir: Path,
) -> dict:
    """Pick, check and save the experiment's program and graph.

    Nothing is written unless both are usable. Raises ImportFailed otherwise.
    """
    program_upload, text, cfg = _pick_program(uploads, download)
    graph_upload, raw_graph, graph = _pick_graph(uploads, download, cfg)

    declared = str(cfg["metadata"].get("graph_layout") or graph_upload["real_name"])
    graph_file, graph_reused = _save_graph(exp_id, graphs_dir, declared, raw_graph, graph)

    text = _set_graph_layout(text, cfg, graph_file)
    name = cfg["metadata"].get("name") or Path(program_upload["real_name"]).stem
    stem = f"eln{exp_id}_{_slug(str(name))[:80] or 'program'}"
    yaml_file = _save(programs_dir, stem, ".yaml", text.encode("utf-8"))

    return {
        "yaml_file": yaml_file,
        "graph_file": graph_file,
        "graph_reused": graph_reused,
        "source_yaml": program_upload["real_name"],
        "source_graph": graph_upload["real_name"],
        "missing_nodes": missing_nodes(cfg, graph),
    }


def import_graph(
    exp_id: int, uploads: list[dict], download: Callable[[dict], bytes], graphs_dir: Path
) -> dict:
    """Save only the experiment's graph, for the graph editor. It needs no program."""
    upload, raw, graph = _pick_graph(uploads, download, None)
    graph_file, reused = _save_graph(exp_id, graphs_dir, upload["real_name"], raw, graph)
    return {"graph_file": graph_file, "graph_reused": reused, "source_graph": upload["real_name"]}
