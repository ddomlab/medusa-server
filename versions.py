"""
Git commits of medusa-server and medusa-apps, for the runner's ELN record.

The runner has its own environment and cannot see these two, so the server
passes them along when it starts a run. Same rules as
`MEDUSA/src/medusa_runner/versions.py`; keep the two in sync.
"""

import json
import subprocess
from importlib.metadata import Distribution, distributions
from pathlib import Path
from urllib.parse import urlparse
from urllib.request import url2pathname

SERVER_VERSIONS_ENV_VAR = "MEDUSA_SERVER_VERSIONS"


def _git(folder: Path, *args: str) -> str:
    result = subprocess.run(["git", "-C", str(folder), *args], capture_output=True, text=True, timeout=10)
    if result.returncode != 0:
        raise RuntimeError(result.stderr.strip())
    return result.stdout.strip()


def folder_version(folder: Path) -> str:
    """HEAD commit of the checkout holding folder, with '-dirty' if tracked files were edited."""
    try:
        commit = _git(folder, "rev-parse", "HEAD")
        edited = _git(folder, "status", "--porcelain", "--untracked-files=no")
    except (OSError, RuntimeError, subprocess.SubprocessError) as e:
        return f"ERROR: {e}"
    return f"{commit}-dirty" if edited else commit


def package_version(dist: Distribution) -> str:
    """Commit of an installed package, or its version number if it has no commit."""
    source = json.loads(dist.read_text("direct_url.json") or "{}")
    if "vcs_info" in source:
        return source["vcs_info"]["commit_id"]
    if "dir_info" in source:
        return folder_version(Path(url2pathname(urlparse(source["url"]).path)))
    return f"version {dist.version}"


def collect_versions() -> dict[str, str]:
    """medusa-server, and medusa-apps if it is installed here."""
    versions = {"medusa-server": folder_version(Path(__file__).parent)}
    apps = [d for d in distributions() if (d.metadata["Name"] or "").replace("_", "-") == "medusa-apps"]
    if apps:
        # A leftover .egg-info can list the package again without its install source.
        apps.sort(key=lambda d: d.read_text("direct_url.json") is None)
        versions["medusa-apps"] = package_version(apps[0])
    return versions
