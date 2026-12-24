"""The Textual interface against the --test server, using only keys found on the keypad."""

import asyncio

import pytest
from conftest import needs_runner

pytest.importorskip("textual")
textual_app = pytest.importorskip("medusa_tui.textual_app")
from medusa_tui.client import MedusaClient  # noqa: E402
from textual.widgets import Input, Log, OptionList  # noqa: E402

KEYPAD = {
    *"0123456789",
    *("plus", "minus", "asterisk", "slash", "equals_sign", "full_stop", "comma"),
    *("add", "subtract", "multiply", "divide", "separator"),  # the same keys, as some terminals name them
    *("enter", "escape", "tab", "insert", "delete", "home", "end", "pageup", "pagedown"),
    *("up", "down", "left", "right"),
}


class Tui:
    def __init__(self, server, pilot):
        self.server, self.pilot, self.app = server, pilot, pilot.app

    async def press(self, *keys):
        assert set(keys) <= KEYPAD, f"not on the keypad: {set(keys) - KEYPAD}"
        await self.pilot.press(*keys)

    async def until(self, condition, timeout=60):
        for _ in range(int(timeout / 0.05)):
            if condition():
                return
            await self.pilot.pause(0.05)
        pytest.fail(f"timed out on {self.app.screen}; {self.messages()}\n{self.server.log()}")

    async def screen(self, name):
        await self.until(lambda: type(self.app.screen).__name__ == name, 10)

    def messages(self):
        return [n.message for n in self.app._notifications]

    async def message(self, text):
        await self.until(lambda: any(text in m for m in self.messages()))

    def options(self):
        options = self.app.screen.query_one(OptionList)
        return [str(options.get_option_at_index(i).prompt) for i in range(options.option_count)]

    @property
    def value(self):
        return self.app.screen.query_one(Input).value


def run(server, scenario, size=(60, 20)):
    async def main():
        app = textual_app.MedusaApp(MedusaClient(server.url), "programs")
        async with app.run_test(size=size, notifications=True) as pilot:
            await scenario(Tui(server, pilot))

    asyncio.run(main())


async def pick_program(tui, name):
    await tui.press("slash")
    await tui.screen("PickScreen")
    await tui.press("home", *["down"] * tui.options().index(name), "enter")
    await tui.screen("TextPrompt")


@pytest.mark.parametrize("size", [(60, 20), (40, 10)])
def test_import_from_list(server, size):
    async def scenario(tui):
        await tui.press("plus")
        await tui.screen("ImportScreen")
        await tui.until(lambda: len(tui.options()) == 8)
        await tui.press("pagedown", "pageup", "down", "enter")
        await tui.message("imported eln102_Quick_transfer.yaml")
        await tui.screen("TextPrompt")
        assert tui.app.screen.title_text == "eln102_Quick_transfer.yaml"
        await tui.press("escape")  # back to the program list, which has the new file
        await tui.screen("PickScreen")
        assert "eln102_Quick_transfer.yaml" in tui.options()

    run(server, scenario, size)


def test_import_by_typed_id(server):
    async def scenario(tui):
        await tui.press("add")
        await tui.screen("ImportScreen")
        await tui.press("1", "0", "5", "delete", "4", "enter")  # Delete as Backspace; no wait for results
        await tui.message("imported eln104_")
        await tui.message("graph lacks nodes")

    run(server, scenario)


def test_failed_import_is_reported(server):
    async def scenario(tui):
        await tui.press("plus")
        await tui.screen("ImportScreen")
        await tui.press("1", "0", "7", "enter")
        await tui.message("no program .yaml")
        await tui.screen("Screen")

    run(server, scenario)


def test_step_ranges_without_space_or_colon(server):
    started = []

    async def scenario(tui):
        tui.app.do_start = lambda *args: started.append(args)
        await pick_program(tui, "quick_transfer.yaml")
        await tui.press("1", "0", "8", "enter")
        await tui.until(lambda: "steps" in tui.app.screen.prompt_text)
        await tui.press("1", "minus", "2", "comma", "4", "subtract", "separator", "5", "enter")
        await tui.until(lambda: started)

    run(server, scenario)
    assert started == [("quick_transfer.yaml", 108, ["1-2", "4-", "5"])]


def test_scrolling_the_log(server):
    log_file = server.root / "run" / "experiment.err"
    log_file.write_text("".join(f"line {i}\n" for i in range(100)))

    async def scenario(tui):
        log = tui.app.query_one(Log)
        await tui.press("tab", "tab")
        await tui.until(lambda: log.scroll_y > 0)
        end = log.scroll_y
        await tui.press("pageup", "up")
        await tui.until(lambda: log.scroll_y < end - 5)
        position = log.scroll_y
        with log_file.open("a") as f:
            f.write("new line\n")
        await tui.until(lambda: log.line_count == 101 or "new line" in log.lines)
        await tui.pilot.pause()
        assert log.scroll_y == position  # polling doesn't pull the view away
        await tui.press("home")
        await tui.until(lambda: log.scroll_y >= end)

    run(server, scenario)


@needs_runner
@pytest.mark.parametrize("stop_key", ["end", "asterisk", "multiply"])
def test_start_continue_and_stop(server, stop_key):
    async def scenario(tui):
        await pick_program(tui, "manual_intervention.yaml")
        await tui.press("enter")
        await tui.until(lambda: "steps" in tui.app.screen.prompt_text)
        await tui.press("enter")
        await tui.message("started pid")
        await tui.until(lambda: server.get("/control/status").json()["intervention"])
        await tui.press("0")
        await tui.message("continued")
        await tui.press(stop_key)
        await tui.screen("ConfirmStop")
        await tui.press("0")
        await tui.message("stop: stopped")

    run(server, scenario)


@needs_runner
def test_graph_change_can_be_confirmed(server):
    server.run_to_end(yaml_file="overflow.yaml")  # records test_machine.json as the last graph

    async def scenario(tui):
        for answer, message in (("enter", "start cancelled"), ("0", "started pid")):
            await pick_program(tui, "rewired_graph.yaml")
            await tui.press("enter")
            await tui.until(lambda: "steps" in tui.app.screen.prompt_text)
            await tui.press("enter")
            await tui.screen("ConfirmGraph")
            await tui.press(answer)
            await tui.message(message)

    run(server, scenario)
