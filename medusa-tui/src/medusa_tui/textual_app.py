"""Textual front-end for the MEDUSA control server.

Alternative to the curses TUI in app.py: same server API and key map, plus
importing programs from the ELN. Every screen must stay usable from a numeric
keypad: digits, + - * / = . , Enter Esc Tab Insert Delete Home End PgUp PgDn
and arrows. There is no space, Backspace or letter. (The keypad's Search,
Calculator and Computer keys go to the desktop, not the terminal.)
Requires the optional 'textual' dependency:

    pip install medusa-tui[textual]
    medusa-tui-textual --url http://localhost:5000
"""

import argparse
import os
import re

from rich.markup import escape
from rich.text import Text
from textual import work
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import ContentSwitcher, Footer, Input, Label, Log, OptionList, Static
from textual.widgets.option_list import Option

from .app import POLL_INTERVAL, _elapsed, _hardware_items, _ports_state
from .client import ClientError, MedusaClient, current_step_from_logs, parse_step_ranges

PAGES = ["page-status", "page-steps", "page-conn"]
SEARCH_DELAY = 0.35

# Some terminals report numpad keys by name, without the character they type.
NUMPAD_CHARACTERS = {"subtract": "-", "add": "+", "separator": ",", "decimal": "."}


class KeypadInput(Input):
    """Input that can be edited from a keypad."""

    async def _on_key(self, event) -> None:
        if event.character is None and event.key in NUMPAD_CHARACTERS:
            event.stop()
            event.prevent_default()
            self.insert_text_at_cursor(NUMPAD_CHARACTERS[event.key])
        else:
            await super()._on_key(event)

    def action_delete_right(self) -> None:
        """Delete doubles as Backspace at the end of the text."""
        if self.selection.is_empty and self.cursor_position >= len(self.value):
            self.action_delete_left()
        else:
            super().action_delete_right()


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
            yield KeypadInput(restrict=self.restrict)

    def on_input_submitted(self, event: Input.Submitted) -> None:
        self.dismiss(event.value)


class ImportScreen(ModalScreen[int | None]):
    """Pick an ELN experiment from a list, by typing its ID, or by searching titles."""

    BINDINGS = [
        Binding("escape", "dismiss(None)", "back"),
        # The input keeps focus, so pass list navigation on.
        Binding("up", "list('cursor_up')", show=False),
        Binding("down", "list('cursor_down')", show=False),
        Binding("pageup", "list('page_up')", show=False),
        Binding("pagedown", "list('page_down')", show=False),
    ]

    def __init__(self, client: MedusaClient):
        super().__init__()
        self.client = client
        self.timer = None

    def compose(self) -> ComposeResult:
        with Vertical(id="dialog"):
            yield Label("import from ELN (enter=ok esc=back)", classes="title")
            yield KeypadInput(placeholder="type an ID, or pick with up/down")
            yield OptionList()
            yield Label("", id="import-status")

    def on_mount(self) -> None:
        self.query_one(OptionList).can_focus = False
        self.set_status("loading...")
        self.search("")

    def set_status(self, text: str) -> None:
        self.query_one("#import-status", Label).update(escape(text))

    def show(self, experiments: list[dict]) -> None:
        """List the experiments, led by a typed ID: a text search may not find it."""
        typed = self.query_one(Input).value.strip()
        if typed.isdecimal():
            exp_id = int(typed)
            match = [e for e in experiments if e.get("id") == exp_id]
            rest = [e for e in experiments if e.get("id") != exp_id]
            experiments = (match or [{"id": exp_id, "title": "(import by ID)"}]) + rest
        options = self.query_one(OptionList)
        options.clear_options()
        options.add_options(
            [Option(Text(f"{e['id']} - {e.get('title') or ''}"), id=str(e["id"])) for e in experiments]
        )
        options.highlighted = 0 if experiments else None

    def on_input_changed(self, event: Input.Changed) -> None:
        # Drop the old results at once, so Enter can't pick one of them.
        self.show([])
        self.set_status("searching...")
        if self.timer:
            self.timer.stop()
        query = event.value.strip()
        self.timer = self.set_timer(SEARCH_DELAY, lambda: self.search(query))

    @work(thread=True, exclusive=True, group="search")
    def search(self, query: str) -> None:
        experiments, status = [], ""
        try:
            experiments = self.client.eln_experiments(query)
            if not experiments:
                status = "no matches"
        except ClientError as e:
            status = f"search failed: {e}"
        self.app.call_from_thread(self.show_results, query, experiments, status)

    def show_results(self, query: str, experiments: list[dict], status: str) -> None:
        if self.is_attached and query == self.query_one(Input).value.strip():
            self.show(experiments)
            self.set_status(status)

    def action_list(self, action: str) -> None:
        getattr(self.query_one(OptionList), f"action_{action}")()

    def on_input_submitted(self) -> None:
        self.query_one(OptionList).action_select()

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        self.dismiss(int(event.option.id))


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
    from the device's last live run. y/0 confirms."""

    def __init__(self, message: str):
        super().__init__()
        self.message = message

    def compose(self) -> ComposeResult:
        with Vertical(id="dialog"):
            yield Label("different machine graph", classes="title")
            yield Label(escape(self.message), classes="danger")
            yield Label("start anyway? y/0=yes other=no")

    def on_key(self, event) -> None:
        event.stop()
        self.dismiss(event.key in ("y", "Y", "0"))


# ------------------------------------------------------------------ app


class MedusaApp(App):
    TITLE = "MEDUSA"

    CSS = """
    #header, #ports { height: auto; }
    #ports { color: cyan; }
    Log { border: none; padding: 0; }
    PickScreen, TextPrompt, ImportScreen, ConfirmStop, ConfirmGraph { align: center middle; }
    #dialog {
        width: 90%;
        max-width: 70;
        height: auto;
        max-height: 100%;
        border: round $accent;
        padding: 0 1;
        background: $surface;
    }
    #dialog OptionList { height: auto; max-height: 50vh; }
    #dialog .title { text-style: bold reverse; width: 100%; }
    #dialog .danger { color: red; text-style: bold; }
    """

    BINDINGS = [
        Binding("tab", "next_page", "pg", priority=True),
        Binding("slash,divide,s", "start", "start"),
        Binding("plus,add,i", "import_eln", "import"),
        Binding("*,multiply,x,end", "stop", "stop"),
        Binding("0,c", "continue_experiment", "cont"),
        Binding("4,q", "quit", "quit"),
        Binding("j,down", "scroll(1)", show=False),
        Binding("k,up", "scroll(-1)", show=False),
        Binding("pagedown", "scroll_page(1)", show=False),
        Binding("pageup", "scroll_page(-1)", show=False),
        Binding("home", "follow", "follow"),
    ]

    def __init__(self, client: MedusaClient, programs_dir: str):
        super().__init__()
        self.client = client
        self.programs_dir = programs_dir
        # True while the pages should auto-follow the current step or the end
        # of the log; cleared by manual scrolling, restored by Home or a page change.
        self.follow = True
        self.log_lines: list[str] = []
        self.running = False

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
        # A focused pane would take the arrows and End for itself, before the
        # bindings above see them.
        for page in PAGES:
            self.query_one(f"#{page}").can_focus = False
        self.screen.set_focus(None)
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
        self.running = bool((status or {}).get("running"))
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
        if log_lines == self.log_lines:
            return
        self.log_lines = log_lines
        log = self.query_one("#page-status", Log)
        y = log.scroll_y
        log.clear()
        log.write_lines(log_lines, scroll_end=self.follow)
        if not self.follow:
            log.scroll_to(y=y, animate=False)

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
        self.follow = False
        self.current_page().scroll_relative(y=dy, animate=False)

    def action_scroll_page(self, direction: int) -> None:
        self.action_scroll(direction * max(1, self.current_page().size.height - 1))

    def action_follow(self) -> None:
        """Back to the current step, the end of the log, or the top of the connections."""
        self.follow = True
        page = self.current_page()
        if page.id == "page-status":
            page.scroll_end(animate=False)
        elif page.id == "page-conn":
            page.scroll_home(animate=False)
        self.poll()

    def current_page(self):
        return self.query_one(f"#{self.query_one('#pages', ContentSwitcher).current}")

    def action_import_eln(self) -> None:
        if self.running:
            self.notify("an experiment is running", severity="warning")
            return

        def on_pick(exp_id: int | None) -> None:
            if exp_id is not None:
                self.notify(f"importing ELN {exp_id}...")
                self.do_import(exp_id)

        self.push_screen(ImportScreen(self.client), on_pick)

    @work(thread=True, exclusive=True, group="import")
    def do_import(self, exp_id: int) -> None:
        try:
            result = self.client.eln_import(exp_id)
            files = self.client.list_programs(self.programs_dir)
        except ClientError as e:
            self.call_from_thread(self.notify, escape(f"import failed: {e}"), severity="error", timeout=15)
            return
        self.call_from_thread(self.imported, result, files)

    def imported(self, result: dict, files: list[str]) -> None:
        """Report what was imported and carry on to the start prompts."""
        self.notify(escape(f"imported {result['yaml_file']}, graph {result['graph_file']}"))
        if result.get("missing_nodes"):
            missing = ", ".join(result["missing_nodes"])
            self.notify(escape(f"graph lacks nodes: {missing}"), severity="warning", timeout=20)
        self.ask_eln(files, result["yaml_file"])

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
                steps = parse_step_ranges(re.sub(r"[,+]", " ", text))
                if steps is None:
                    self.notify("bad step range (use N, N-M, N-, or -M)", severity="error")
                    self.ask_steps(files, yaml_file, eln)
                    return
            self.do_start(yaml_file, int(eln) if eln else None, steps)

        self.push_screen(
            TextPrompt(yaml_file, "steps, e.g. 1-5,30-36 (blank=all):", r"[0-9:\-,+ ]*"), on_steps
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
