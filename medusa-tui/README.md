# medusa-tui

A compact curses terminal UI for the MEDUSA control server. Mirrors the
`/control` blueprint (start / stop / continue / status / logs) and shows live
pump/valve port state when available. No dependencies beyond the Python
standard library; stays usable down to ~40x10 terminals.

## Install

```bash
pip install ./medusa-tui        # from the repo root
```

## Run

```bash
medusa-tui --url http://<server>:5000 --programs-dir programs
```

Both flags fall back to the `MEDUSA_URL` and `MEDUSA_PROGRAMS_DIR` environment
variables. `--programs-dir` is the name of the managed directory (see
`managed_directories` in the server's `config.yml`) containing task YAMLs.

## Textual variant

An alternative front-end built on [Textual](https://textual.textualize.io/)
lives alongside the curses one — same server API, pages, and key map (plus
mouse support and Textual's built-in footer/notifications). It needs the
optional `textual` dependency:

```bash
pip install './medusa-tui[textual]'
medusa-tui-textual --url http://<server>:5000
```

## Keys

| key | keypad | action |
|-----|--------|--------|
| `tab` | Tab | cycle pages: status/logs → steps → connections |
| `j`/`k` | arrows | scroll the steps/connections pages |
| `s` | `/` | start: pick a task YAML, optionally enter an ELN id and a step filter |
| `y` | `0` (Textual only) | confirm a start the server flagged as using a different machine graph |
| `x` | `*` or End | stop the running experiment (then `y` or `0` to confirm) |
| `c` | `0` | continue past a pending intervention |
| `q` | `4` | quit |

The Textual variant also has:

| key | keypad | action |
|-----|--------|--------|
| `i` | `+` | import a program and graph from the ELN, then start it |
| | PgUp/PgDn | scroll a page (also works on the log) |
| | Home | resume following the current step or the end of the log |

Its screens need nothing but a numeric keypad with arrows, Enter and Esc:
separate step ranges with `,` or `+` (`1-5,30-36`), and use Delete at the end of
a field as Backspace. On the import screen, scroll the list or type an
experiment ID; with a full keyboard you can also search by title.

Everything refreshes automatically every 2 s.

If the selected program would run against a different machine graph than the
device's last live run (of any program) — a different file, or the same file
after it was edited — the server refuses the start (HTTP 409, `reason: graph_changed`) and the TUI shows the
mismatch and waits for `y` before re-sending with `ack_graph`.

## Keypad

The Textual interface must stay fully usable from this 34-key keypad:

- Digits `0`–`9`, and `00`
- `+` `-` `*` `/` `=` `.` `,`
- Enter, Esc, Tab, Clear, Insert, Delete
- Home, End, Page Up, Page Down
- Up, Down, Left, Right
- Search, Calculator, Computer (top-left icon)

There are no letters, Space, `:` or Backspace, so nothing may depend on them.
Don't bind Search, Calculator, Computer or Clear either: the first three
normally go to the desktop rather than the terminal, and what Clear sends
hasn't been checked. `00` arrives as two presses of `0`.

`tests/test_tui.py` in the repo root drives the interface with these keys only.

## Pages

1. **Status** — ports line, log tail (the original view).
2. **Steps** — the compiled experiment (`GET /control/compiled`, serving the
   file configured as `control.compiled_yaml`, default
   `/tmp/medusa_compiled.yaml`). Shows step number, volume, and
   `source > destination` for each transfer, centered on the current step,
   which is highlighted; earlier steps are dimmed. The current step is parsed
   from the experiment's `Executing/Skipping <desc>, Step n/m` log lines.

The start flow's step filter (`1:5 30:36`, `3`, open-ended `6:` / `:6`, or
blank for all; `-` works in place of `:`, handy on a bare numpad) is forwarded
to the runner's `--steps` flag; the numbers match the `Step X/Y` numbers shown
on the steps page and in the log, so you can re-run exactly the steps where a
previous run failed.
3. **Connections** — volumetric port map per pump/valve
   (`GET /control/connections`), derived from the current run's machine graph
   JSON configured as `control.graph_file` (default `/tmp/current_graph.json`):

   ```
   - Pump:
   | 1. Gas Reservoir Vessel
   | 2. Waste Vessel
   ```

## Pump/valve port display

The `ports:` line shows which port each pump/valve is currently switched to.
Two sources, in order of preference:

1. **State file** — `GET /control/hardware` serves the JSON file configured as
   `control.hardware_state` (default `/tmp/medusa_hardware.json`). The
   experiment side must write it, e.g.:

   ```json
   {"valves": {"V1": 3, "V2": 7}, "pumps": {"P1": 2}}
   ```

   A flat `{"device": port}` mapping also works.

2. **Log parsing** — falls back to scanning the experiment log for medusa
   core's `Set device <name> to port <port>` lines. These are emitted at DEBUG
   level, so the experiment must run with debug logging for this to populate.

If neither source is available the panel shows `ports: n/a`.
