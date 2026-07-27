"""Thin stdlib-only HTTP client for the MEDUSA control server."""

import json
import re
import urllib.error
import urllib.parse
import urllib.request

_PORT_LOG_RE = re.compile(r"Set device (\S+) to port (\S+)")
_STEP_LOG_RE = re.compile(r"(?:Executing|Skipping) .*?Step (\d+)/(\d+)")
# N, N:M, N: (to end), :M (from start); '-' is interchangeable with ':'
_STEP_RANGE_RE = re.compile(r"\d+([:-]\d*)?|[:-]\d+")


class ClientError(Exception):
    """Raised for connection failures or non-2xx responses."""


class MedusaClient:
    def __init__(self, base_url: str, timeout: float = 4.0):
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout

    # ------------------------------------------------------------- internals

    def _request(self, method: str, path: str, body: dict | None = None) -> dict:
        url = self.base_url + path
        data = None
        headers = {"Accept": "application/json"}
        if body is not None:
            data = json.dumps(body).encode()
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                return json.loads(resp.read().decode() or "{}")
        except urllib.error.HTTPError as e:
            try:
                payload = json.loads(e.read().decode())
                msg = payload.get("error") or payload.get("status") or str(e)
            except Exception:
                msg = f"HTTP {e.code}"
            raise ClientError(msg) from e
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            reason = getattr(e, "reason", e)
            raise ClientError(f"server unreachable ({reason})") from e
        except json.JSONDecodeError as e:
            raise ClientError("invalid JSON from server") from e

    # --------------------------------------------------------------- control

    def status(self) -> dict:
        return self._request("GET", "/control/status")

    def start(self, yaml_file: str, eln_id: int | None = None,
              steps: list[str] | None = None) -> dict:
        body: dict = {"yaml_file": yaml_file}
        if eln_id is not None:
            body["eln_id"] = eln_id
        if steps:
            body["steps"] = steps
        return self._request("POST", "/control/start", body)

    def stop(self) -> dict:
        return self._request("POST", "/control/stop", {})

    def continue_experiment(self) -> dict:
        return self._request("POST", "/control/continue", {})

    def logs(self, n: int = 100) -> dict:
        return self._request("GET", f"/control/logs?n={n}")

    def hardware(self) -> dict:
        return self._request("GET", "/control/hardware")

    def connections(self) -> dict:
        return self._request("GET", "/control/connections")

    def compiled(self) -> dict:
        return self._request("GET", "/control/compiled")

    # ----------------------------------------------------------------- files

    def list_programs(self, directory: str) -> list[str]:
        path = f"/api/files/{urllib.parse.quote(directory)}"
        files = self._request("GET", path).get("files", [])
        return [f for f in files if f.endswith((".yaml", ".yml"))]


def ports_from_logs(lines: list[str]) -> dict[str, str]:
    """Best-effort device→port map parsed from experiment log lines.

    Relies on medusa core's 'Set device <name> to port <port>' debug lines;
    the latest occurrence per device wins.
    """
    state: dict[str, str] = {}
    for line in lines:
        m = _PORT_LOG_RE.search(line)
        if m:
            state[m.group(1)] = m.group(2)
    return state


def parse_step_ranges(text: str) -> list[str] | None:
    """Split '1:5 30-36 3' into validated range tokens; None if any is invalid."""
    tokens = text.split()
    if all(_STEP_RANGE_RE.fullmatch(t) for t in tokens):
        return tokens
    return None


def current_step_from_logs(lines: list[str]) -> tuple[int, int] | None:
    """Latest (step, total) from 'Executing/Skipping <desc>, Step n/m' log lines."""
    for line in reversed(lines):
        m = _STEP_LOG_RE.search(line)
        if m:
            return int(m.group(1)), int(m.group(2))
    return None
