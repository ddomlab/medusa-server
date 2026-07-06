"""Curses front-end for the MEDUSA control server.

Designed to stay usable on very small terminals (down to ~40x10):
single-column layout, one-line header/footer, everything clipped.
"""

import argparse
import curses
import os
import threading
import time
from datetime import datetime, timezone

from .client import ClientError, MedusaClient, ports_from_logs

POLL_INTERVAL = 2.0
MSG_TTL = 5.0

# UI modes
MAIN, PICK, ELN, CONFIRM_STOP = range(4)

# color pair ids
C_OK, C_WARN, C_ERR, C_ACCENT = 1, 2, 3, 4


def _init_colors() -> bool:
    if not curses.has_colors():
        return False
    curses.start_color()
    try:
        curses.use_default_colors()
        bg = -1
    except curses.error:
        bg = curses.COLOR_BLACK
    curses.init_pair(C_OK, curses.COLOR_GREEN, bg)
    curses.init_pair(C_WARN, curses.COLOR_YELLOW, bg)
    curses.init_pair(C_ERR, curses.COLOR_RED, bg)
    curses.init_pair(C_ACCENT, curses.COLOR_CYAN, bg)
    return True


class Poller(threading.Thread):
    """Background thread: keeps status/logs/hardware fresh without blocking the UI."""

    def __init__(self, client: MedusaClient):
        super().__init__(daemon=True)
        self.client = client
        self.lock = threading.Lock()
        self.stop_event = threading.Event()
        self.status: dict | None = None
        self.log_lines: list[str] = []
        self.hardware: dict | None = None
        self.error: str | None = None

    def run(self):
        while not self.stop_event.is_set():
            status = logs = hw = None
            err = None
            try:
                status = self.client.status()
                logs = self.client.logs(200)
                try:
                    hw = self.client.hardware()
                except ClientError:
                    hw = None  # endpoint absent on older servers
            except ClientError as e:
                err = str(e)
            with self.lock:
                self.error = err
                if status is not None:
                    self.status = status
                if logs is not None:
                    self.log_lines = logs.get("lines", [])
                self.hardware = hw
            self.stop_event.wait(POLL_INTERVAL)

    def snapshot(self):
        with self.lock:
            return self.status, list(self.log_lines), self.hardware, self.error


def _elapsed(started_at: str | None) -> str:
    if not started_at:
        return ""
    try:
        t0 = datetime.fromisoformat(started_at)
    except ValueError:
        return ""
    secs = int((datetime.now(timezone.utc) - t0).total_seconds())
    if secs < 0:
        return ""
    h, rem = divmod(secs, 3600)
    m, s = divmod(rem, 60)
    return f"{h:02d}:{m:02d}:{s:02d}"


def _hardware_items(hardware: dict | None, log_lines: list[str]) -> tuple[list[str], str]:
    """Return (compact 'name:port' items, source label)."""
    if hardware and hardware.get("available"):
        state = hardware.get("state") or {}
        items = []
        # Accept either {"valves": {...}, "pumps": {...}} or a flat mapping.
        groups = state.items() if any(isinstance(v, dict) for v in state.values()) else [("", state)]
        for _, group in groups:
            if isinstance(group, dict):
                items += [f"{k}:{v}" for k, v in group.items()]
        return items, "state file"
    ports = ports_from_logs(log_lines)
    if ports:
        return [f"{k}:{v}" for k, v in ports.items()], "from logs"
    return [], ""


class Tui:
    def __init__(self, stdscr, client: MedusaClient, programs_dir: str):
        self.scr = stdscr
        self.client = client
        self.programs_dir = programs_dir
        self.poller = Poller(client)
        self.mode = MAIN
        self.msg = ""
        self.msg_until = 0.0
        self.files: list[str] = []
        self.sel = 0
        self.pick_top = 0
        self.eln_buf = ""
        self.pending_yaml = ""
        self.has_colors = False

    # ------------------------------------------------------------------ util

    def col(self, pair: int, extra: int = 0) -> int:
        if self.has_colors:
            return curses.color_pair(pair) | extra
        return extra

    def say(self, text: str):
        self.msg = text
        self.msg_until = time.time() + MSG_TTL

    def put(self, y: int, x: int, text: str, attr=0):
        h, w = self.scr.getmaxyx()
        if 0 <= y < h and x < w:
            try:
                self.scr.addnstr(y, x, text, w - x - 1, attr)
            except curses.error:
                pass

    # --------------------------------------------------------------- actions

    def open_picker(self):
        try:
            self.files = self.client.list_programs(self.programs_dir)
        except ClientError as e:
            self.say(f"list failed: {e}")
            return
        if not self.files:
            self.say(f"no yaml files in '{self.programs_dir}'")
            return
        self.sel = 0
        self.pick_top = 0
        self.mode = PICK

    def do_start(self):
        eln = int(self.eln_buf) if self.eln_buf else None
        try:
            r = self.client.start(self.pending_yaml, eln)
            self.say(f"started pid {r.get('pid')}")
        except ClientError as e:
            self.say(f"start failed: {e}")
        self.mode = MAIN

    def do_stop(self):
        try:
            r = self.client.stop()
            self.say(f"stop: {r.get('status')}")
        except ClientError as e:
            self.say(f"stop failed: {e}")
        self.mode = MAIN

    def do_continue(self):
        try:
            self.client.continue_experiment()
            self.say("continued")
        except ClientError as e:
            self.say(f"continue failed: {e}")

    # ------------------------------------------------------------- rendering

    def draw(self):
        self.scr.erase()
        h, w = self.scr.getmaxyx()
        status, log_lines, hardware, err = self.poller.snapshot()

        if self.mode == PICK:
            self.draw_picker(h, w)
        elif self.mode == ELN:
            self.draw_eln(h, w)
        else:
            self.draw_main(h, w, status, log_lines, hardware, err)
        self.scr.refresh()

    def draw_main(self, h, w, status, log_lines, hardware, err):
        bold = curses.A_BOLD
        rev = curses.A_REVERSE

        # header
        if err:
            self.put(0, 0, f"MEDUSA  OFFLINE  {err}", self.col(C_ERR, bold | rev))
        elif status is None:
            self.put(0, 0, "MEDUSA  connecting...", self.col(C_WARN, bold))
        elif status.get("running"):
            head = f"MEDUSA  RUN {_elapsed(status.get('started_at'))}  pid {status.get('pid')}"
            self.put(0, 0, head, self.col(C_OK, bold | rev))
        else:
            self.put(0, 0, "MEDUSA  IDLE", self.col(C_WARN, bold | rev))

        row = 1
        intervention = (status or {}).get("intervention")
        if intervention:
            note = intervention.get("message") if isinstance(intervention, dict) else str(intervention)
            self.put(row, 0, f"! PAUSED: {note or 'intervention'} (c=continue)", self.col(C_WARN, bold | rev))
            row += 1

        # hardware panel: compact "name:port" tokens wrapped over up to 3 lines
        items, source = _hardware_items(hardware, log_lines)
        if items:
            label = f"ports ({source}): "
            lines, cur = [], label
            for it in items:
                if len(cur) + len(it) + 1 > w - 1 and cur != label:
                    lines.append(cur)
                    cur = "  "
                cur += it + " "
            lines.append(cur)
            for ln in lines[:3]:
                self.put(row, 0, ln, self.col(C_ACCENT))
                row += 1
        elif h > 8:
            self.put(row, 0, "ports: n/a", self.col(C_ACCENT, curses.A_DIM))
            row += 1

        self.put(row, 0, "-" * (w - 1), curses.A_DIM)
        row += 1

        # log tail fills remaining space above footer
        log_rows = max(0, h - 1 - row)
        for i, line in enumerate(log_lines[-log_rows:]):
            self.put(row + i, 0, line)

        # footer: transient message wins over the key hints
        if self.mode == CONFIRM_STOP:
            self.put(h - 1, 0, "stop experiment? y/n", self.col(C_ERR, bold | rev))
        elif self.msg and time.time() < self.msg_until:
            attr = self.col(C_ERR if "fail" in self.msg else C_OK, rev)
            self.put(h - 1, 0, self.msg, attr)
        else:
            self.put(h - 1, 0, "s:start x:stop c:cont q:quit", self.col(C_ACCENT, rev))

    def draw_picker(self, h, w):
        self.put(0, 0, "start: pick yaml (enter=ok esc=back)", self.col(C_ACCENT, curses.A_BOLD | curses.A_REVERSE))
        view = h - 2
        if self.sel < self.pick_top:
            self.pick_top = self.sel
        elif self.sel >= self.pick_top + view:
            self.pick_top = self.sel - view + 1
        for i, name in enumerate(self.files[self.pick_top:self.pick_top + view]):
            idx = self.pick_top + i
            attr = curses.A_REVERSE if idx == self.sel else 0
            self.put(1 + i, 0, name, attr)
        self.put(h - 1, 0, f"{self.sel + 1}/{len(self.files)}", self.col(C_ACCENT, curses.A_REVERSE))

    def draw_eln(self, h, w):
        self.put(0, 0, self.pending_yaml, self.col(C_ACCENT, curses.A_BOLD | curses.A_REVERSE))
        self.put(1, 0, "ELN id (blank=none):")
        self.put(2, 0, self.eln_buf + "_", curses.A_BOLD)
        self.put(h - 1, 0, "enter=start esc=back", self.col(C_ACCENT, curses.A_REVERSE))

    # ------------------------------------------------------------------ keys

    def handle_key(self, ch):
        if self.mode == MAIN:
            if ch in (ord("q"), ord("Q")):
                return False
            if ch == ord("s"):
                self.open_picker()
            elif ch == ord("x"):
                self.mode = CONFIRM_STOP
            elif ch == ord("c"):
                self.do_continue()
        elif self.mode == CONFIRM_STOP:
            if ch in (ord("y"), ord("Y")):
                self.do_stop()
            else:
                self.mode = MAIN
        elif self.mode == PICK:
            if ch in (curses.KEY_UP, ord("k")):
                self.sel = max(0, self.sel - 1)
            elif ch in (curses.KEY_DOWN, ord("j")):
                self.sel = min(len(self.files) - 1, self.sel + 1)
            elif ch in (curses.KEY_ENTER, 10, 13):
                self.pending_yaml = self.files[self.sel]
                self.eln_buf = ""
                self.mode = ELN
            elif ch == 27:
                self.mode = MAIN
        elif self.mode == ELN:
            if ch in (curses.KEY_ENTER, 10, 13):
                self.do_start()
            elif ch == 27:
                self.mode = PICK
            elif ch in (curses.KEY_BACKSPACE, 127, 8):
                self.eln_buf = self.eln_buf[:-1]
            elif ord("0") <= ch <= ord("9"):
                self.eln_buf += chr(ch)
        return True

    # ------------------------------------------------------------------ loop

    def run(self):
        self.has_colors = _init_colors()
        try:
            curses.curs_set(0)
        except curses.error:
            pass
        self.scr.timeout(200)
        self.poller.start()
        try:
            while True:
                self.draw()
                ch = self.scr.getch()
                if ch == -1 or ch == curses.KEY_RESIZE:
                    continue
                if not self.handle_key(ch):
                    break
        finally:
            self.poller.stop_event.set()


def main():
    parser = argparse.ArgumentParser(description="Terminal UI for the MEDUSA control server")
    parser.add_argument(
        "--url",
        default=os.environ.get("MEDUSA_URL", "http://localhost:5000"),
        help="server base URL (default: $MEDUSA_URL or http://localhost:5000)",
    )
    parser.add_argument(
        "--programs-dir",
        default=os.environ.get("MEDUSA_PROGRAMS_DIR", "programs"),
        help="managed directory name that holds task YAMLs (default: programs)",
    )
    args = parser.parse_args()

    client = MedusaClient(args.url)
    curses.wrapper(lambda scr: Tui(scr, client, args.programs_dir).run())


if __name__ == "__main__":
    main()
