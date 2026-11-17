"""Textual front-end for the MEDUSA control server.

Alternative to the curses TUI in app.py: same server API, same key map
(including the keypad-only bindings: / start, End stop, 0 continue).
Requires the optional 'textual' dependency:

    pip install medusa-tui[textual]
    medusa-tui-textual --url http://localhost:5000
"""

import argparse
import os

from rich.markup import escape
from textual import work
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import ContentSwitcher, Footer, Input, Label, Log, OptionList, Static

from .app import POLL_INTERVAL, _elapsed, _hardware_items, _ports_state
from .client import ClientError, MedusaClient, current_step_from_logs, parse_step_ranges

PAGES = ["page-status", "page-steps", "page-conn"]


# ---------------------------------------------------------------- modals


class PickScreen(ModalScreen[str | None]):
    """Pick a task yaml from the server's programs directory."""

    BINDINGS = [Binding("escape", "dismiss(None)", "back")]

    def __init__(self, files: list[str]):
        super().__init__()
        self.files = files

    def compose(self) -> ComposeResult:
        with Vertical(id="dialog"):
            yield Label("start: pick yaml (enter=ok esc=back)", classes="title")
            yield OptionList(*self.files)

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        self.dismiss(str(event.option.prompt))


class TextPrompt(ModalScreen[str | None]):
    """Single-line text prompt; dismisses with the value, or None on escape."""

    BINDINGS = [Binding("escape", "dismiss(None)", "back")]

    def __init__(self, title: str, prompt: str, restrict: str):
        super().__init__()
        self.title_text = title
        self.prompt_text = prompt
        self.restrict = restrict

    def compose(self) -> ComposeResult:
        with Vertical(id="dialog"):
            yield Label(self.title_text, classes="title")
            yield Label(self.prompt_text)
            yield Input(restrict=self.restrict)

    def on_input_submitted(self, event: Input.Submitted) -> None:
        self.dismiss(event.value)


class ConfirmStop(ModalScreen[bool]):
    """y/0 confirms the stop; any other key cancels (mirrors the curses TUI)."""

    def compose(self) -> ComposeResult:
        with Vertical(id="dialog"):
            yield Label("stop experiment? y/0=yes other=no", classes="danger")

    def on_key(self, event) -> None:
        event.stop()
        self.dismiss(event.key in ("y", "Y", "0"))


class ConfirmGraph(ModalScreen[bool]):
    """Shown when the server refuses a start because the machine graph differs
    from the one the selected program last ran with. y confirms."""

    def __init__(self, message: str):
        super().__init__()
        self.message = message

    def compose(self) -> ComposeResult:
        with Vertical(id="dialog"):
            yield Label("different machine graph", classes="title")
            yield Label(escape(self.message), classes="danger")
            yield Label("start anyway? y=yes other=no")

    def on_key(self, event) -> None:
        event.stop()
        self.dismiss(event.key in ("y", "Y"))


# ------------------------------------------------------------------ app


class MedusaApp(App):
    TITLE = "MEDUSA"

    CSS = """
    #header, #ports { height: auto; }
    #ports { color: cyan; }
    Log { border: none; padding: 0; }
    PickScreen, TextPrompt, ConfirmStop, ConfirmGraph { align: center middle; }
    #dialog {
        width: 90%;
        max-width: 70;
        height: auto;
        max-height: 80%;
        border: round $accent;
        padding: 0 1;
        background: $surface;
    }
    #dialog .title { text-style: bold reverse; width: 100%; }
    #dialog .danger { color: red; text-style: bold; }
    """

    BINDINGS = [
        Binding("tab", "next_page", "pg", priority=True),
        Binding("slash,s", "start", "start"),
        Binding("*,x,end", "stop", "stop"),
        Binding("0,c", "continue_experiment", "cont"),
        Binding("4,q", "quit", "quit"),
        Binding("j,down", "scroll(1)", show=False),
        Binding("k,up", "scroll(-1)", show=False),
    ]

    def __init__(self, client: MedusaClient, programs_dir: str):
        super().__init__()
        self.client = client
        self.programs_dir = programs_dir
        # True while the steps/connections pages should auto-follow the
        # current step; cleared by manual scrolling, restored on page change.
        self.follow = True

    def compose(self) -> ComposeResult:
        yield Static("MEDUSA  connecting...", id="header")
        yield Static("", id="ports")
        with ContentSwitcher(initial="page-steps", id="pages"):
            yield Log(id="page-status")
            with VerticalScroll(id="page-steps"):
                yield Static(id="steps-body")
            with VerticalScroll(id="page-conn"):
                yield Static(id="conn-body")
        yield Footer()

    def on_mount(self) -> None:
        self.poll()
        self.set_interval(POLL_INTERVAL, self.poll)

    # ------------------------------------------------------------- polling

    @work(thread=True, exclusive=True, group="poll")
    def poll(self) -> None:
        status = logs = hw = conn = comp = None
        err = None

        def optional(call):
            # endpoints absent on older servers
            try:
                return call()
            except ClientError:
                return None

        try:
            status = self.client.status()
            logs = self.client.logs(200)
            hw = optional(self.client.hardware)
            conn = optional(self.client.connections)
            comp = optional(self.client.compiled)
        except ClientError as e:
            err = str(e)
        log_lines = (logs or {}).get("lines", [])
        self.call_from_thread(self.apply_snapshot, status, log_lines, hw, conn, comp, err)

    def apply_snapshot(self, status, log_lines, hardware, conn, comp, err) -> None:
        self.update_header(status, err)
        self.update_ports(log_lines, hardware)
        self.update_log(log_lines)
        self.update_steps(comp, log_lines)
        self.update_connections(conn, log_lines, hardware, comp)

    # ----------------------------------------------------------- rendering

    def update_header(self, status, err) -> None:
        if err:
            text = f"[bold reverse red]MEDUSA  OFFLINE  {escape(err)}[/]"
        elif status is None:
            text = "[bold yellow]MEDUSA  connecting...[/]"
        elif status.get("running"):
            text = (
                f"[bold reverse green]MEDUSA  RUN {_elapsed(status.get('started_at'))}"
                f"  pid {status.get('pid')}[/]"
            )
        else:
            text = "[bold reverse yellow]MEDUSA  IDLE[/]"

        intervention = (status or {}).get("intervention")
        if intervention:
            note = intervention.get("message") if isinstance(intervention, dict) else str(intervention)
            text += (
                f"\n[bold reverse yellow]! PAUSED: {escape(str(note or 'intervention'))} (c/0=continue)[/]"
            )
        self.query_one("#header", Static).update(text)

    def update_ports(self, log_lines, hardware) -> None:
        items, source = _hardware_items(hardware, log_lines)
        if items:
            text = f"ports ({source}): " + " ".join(escape(i) for i in items)
        else:
            text = "[dim]ports: n/a[/]"
        self.query_one("#ports", Static).update(text)

    def update_log(self, log_lines) -> None:
        log = self.query_one("#page-status", Log)
        log.clear()
        if log_lines:
            log.write_lines(log_lines)

    def update_steps(self, comp, log_lines) -> None:
        body = self.query_one("#steps-body", Static)
        if not comp or not comp.get("available"):
            body.update("[dim]steps: no compiled yaml[/]")
            return
        steps = comp.get("steps", [])
        cur = current_step_from_logs(log_lines)
        cur_idx = cur[0] - 1 if cur else -1
        pos = str(cur[0]) if cur else "-"
        lines = [
            f"[bold reverse cyan]steps: {escape(str(comp.get('name') or '?'))}"
            f"  {pos}/{comp.get('total_steps')}[/]"
        ]

        # display lines: stage-marker rows interleaved with step rows
        cur_line = 0
        prev_stage = object()
        for idx, st in enumerate(steps):
            if st.get("stage") != prev_stage:
                prev_stage = st.get("stage")
                at = st.get("at")
                label = f"-- {prev_stage or '?'}" + (f" @ {at}" if at else "")
                lines.append(f"[bold reverse]{escape(label)}[/]")
            if st.get("action") == "transfer":
                vol = st.get("volume_mL")
                vol_s = f"{vol:g}mL" if isinstance(vol, (int, float)) else "?"
                text = f"{idx + 1:>3} {vol_s:>6} {st.get('source')} > {st.get('destination')}"
            else:
                text = f"{idx + 1:>3}        {st.get('action')}"
            text = escape(text)
            if idx == cur_idx:
                cur_line = len(lines)
                lines.append(f"[bold reverse green]{text}[/]")
            elif idx < cur_idx:
                lines.append(f"[dim]{text}[/]")
            else:
                lines.append(text)
        body.update("\n".join(lines))

        if self.follow and cur_idx >= 0:
            pane = self.query_one("#page-steps", VerticalScroll)
            pane.scroll_to(y=max(0, cur_line - pane.size.height // 2), animate=False)

    def update_connections(self, conn, log_lines, hardware, comp) -> None:
        body = self.query_one("#conn-body", Static)
        lines: list[str] = []

        # one-line current-step summary, mirroring the steps page
        cur = current_step_from_logs(log_lines)
        if cur:
            text = f"step {cur[0]}/{cur[1]}"
            steps = (comp or {}).get("steps") or []
            if (comp or {}).get("available") and 0 < cur[0] <= len(steps):
                st = steps[cur[0] - 1]
                if st.get("action") == "transfer":
                    text += f": {st.get('source')} > {st.get('destination')}"
                else:
                    text += f": {st.get('action')}"
            lines.append(f"[bold green]{escape(text)}[/]")

        lines.append("[bold reverse cyan]connections[/]")
        if not conn or not conn.get("available"):
            lines.append("[dim]no graph file on server[/]")
            body.update("\n".join(lines))
            return
        current_ports, _ = _ports_state(hardware, log_lines)
        for dev in conn.get("devices", []):
            active = current_ports.get(str(dev.get("name")))
            lines.append(f"[bold cyan]- {escape(str(dev.get('name')))}:[/]")
            for p in dev.get("ports", []):
                row = f"| {p.get('port')}. {p.get('target')}"
                if active is not None and str(p.get("port")) == active:
                    lines.append(f"[bold reverse green]{escape(row)} <[/]")
                else:
                    lines.append(escape(row))
        body.update("\n".join(lines))

    # -------------------------------------------------------------- actions

    def action_next_page(self) -> None:
        switcher = self.query_one("#pages", ContentSwitcher)
        switcher.current = PAGES[(PAGES.index(switcher.current) + 1) % len(PAGES)]
        self.follow = True

    def action_scroll(self, dy: int) -> None:
        current = self.query_one("#pages", ContentSwitcher).current
        if current == "page-status":
            return
        self.follow = False
        self.query_one(f"#{current}", VerticalScroll).scroll_relative(y=dy, animate=False)

    def action_start(self) -> None:
        self.start_flow()

    @work(thread=True, group="action")
    def start_flow(self) -> None:
        try:
            files = self.client.list_programs(self.programs_dir)
        except ClientError as e:
            self.call_from_thread(self.notify, f"list failed: {e}", severity="error")
            return
        if not files:
            self.call_from_thread(self.notify, f"no yaml files in '{self.programs_dir}'", severity="warning")
            return
        self.call_from_thread(self.ask_yaml, files)

    # The three prompts chain via callbacks; escape (None) steps back one
    # stage, like the curses flow.

    def ask_yaml(self, files: list[str]) -> None:
        def on_pick(yaml_file: str | None) -> None:
            if yaml_file is not None:
                self.ask_eln(files, yaml_file)

        self.push_screen(PickScreen(files), on_pick)

    def ask_eln(self, files: list[str], yaml_file: str) -> None:
        def on_eln(eln: str | None) -> None:
            if eln is None:
                self.ask_yaml(files)
            else:
                self.ask_steps(files, yaml_file, eln)

        self.push_screen(TextPrompt(yaml_file, "ELN id (blank=none):", r"[0-9]*"), on_eln)

    def ask_steps(self, files: list[str], yaml_file: str, eln: str) -> None:
        def on_steps(text: str | None) -> None:
            if text is None:
                self.ask_eln(files, yaml_file)
                return
            steps = None
            if text.strip():
                steps = parse_step_ranges(text)
                if steps is None:
                    self.notify("bad step range (use N, N:M, N:, or :M; - = :)", severity="error")
                    self.ask_steps(files, yaml_file, eln)
                    return
            self.do_start(yaml_file, int(eln) if eln else None, steps)

        self.push_screen(
            TextPrompt(yaml_file, "steps, e.g. 1:5 or 1-5 (blank=all):", r"[0-9:\- ]*"), on_steps
        )

    @work(thread=True, group="action")
    def do_start(
        self,
        yaml_file: str,
        eln: int | None,
        steps: list[str] | None,
        ack_graph: bool = False,
    ) -> None:
        try:
            r = self.client.start(yaml_file, eln, steps, ack_graph=ack_graph)
            self.call_from_thread(self.notify, f"started pid {r.get('pid')}")
        except ClientError as e:
            # The server refuses once when the program would run against a
            # different (or since-edited) machine graph; ask before overriding.
            if e.payload.get("reason") == "graph_changed":
                self.call_from_thread(self.ask_graph, yaml_file, eln, steps, str(e))
                return
            self.call_from_thread(self.notify, f"start failed: {e}", severity="error")

    def ask_graph(self, yaml_file: str, eln: int | None, steps: list[str] | None, message: str) -> None:
        def on_confirm(yes: bool | None) -> None:
            if yes:
                self.do_start(yaml_file, eln, steps, ack_graph=True)
            else:
                self.notify("start cancelled (graph mismatch)", severity="warning")

        self.push_screen(ConfirmGraph(message), on_confirm)

    def action_stop(self) -> None:
        def on_confirm(yes: bool | None) -> None:
            if yes:
                self.do_stop()

        self.push_screen(ConfirmStop(), on_confirm)

    @work(thread=True, group="action")
    def do_stop(self) -> None:
        try:
            r = self.client.stop()
            self.call_from_thread(self.notify, f"stop: {r.get('status')}")
        except ClientError as e:
            self.call_from_thread(self.notify, f"stop failed: {e}", severity="error")

    def action_continue_experiment(self) -> None:
        self.do_continue()

    @work(thread=True, group="action")
    def do_continue(self) -> None:
        try:
            self.client.continue_experiment()
            self.call_from_thread(self.notify, "continued")
        except ClientError as e:
            self.call_from_thread(self.notify, f"continue failed: {e}", severity="error")


def main():
    parser = argparse.ArgumentParser(description="Textual UI for the MEDUSA control server")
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

    MedusaApp(MedusaClient(args.url), args.programs_dir).run()


if __name__ == "__main__":
    main()
