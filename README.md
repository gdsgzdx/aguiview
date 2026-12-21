# aguiview

Turn raw AG-UI / AI agent SSE (`data: {...}`) or JSONL event streams into a self-contained, interactive single-file HTML waterfall timeline—and automatically flag protocol bugs like duplicate tool results, unanswered tool calls, and incomplete runs.

Zero dependencies (Python 3.9+ stdlib only). Single file. Zero CDN scripts in the generated HTML.

![aguiview terminal demo](assets/demo.svg)

## What Problem Does This Solve?

When an AG-UI or agent adapter misbehaves, you're stuck scrolling through hundreds of raw `data: {"type":"TOOL_CALL_ARGS",...}` lines trying to figure out which tool call hung, duplicated, or dropped state:

| Raw SSE / JSONL headache | With `aguiview` | Result |
| :--- | :--- | :--- |
| Adapter appends a second tool result to an already-answered call | `python aguiview.py examples/broken_run.sse --check` | Flags `ERROR [DUPLICATE_TOOL_RESULT]` with exact event index & `toolCallId` |
| Agent hits iteration limit and drops a pending tool call without a result | Automatic tool-call lifecycle tracking | Flags `ERROR [UNANSWERED_TOOL_CALL]` before your UI hangs |
| Stream cuts off mid-run without `RUN_FINISHED` / `RUN_ERROR` | Run-lifecycle & `STATE_DELTA` check | Flags `ERROR [INCOMPLETE_RUN]` and exits `1` in CI |
| Hard to inspect timing and JSON payloads across 200+ raw events | `python aguiview.py examples/broken_run.sse --out trace.html` | Opens a filterable, searchable single-file HTML waterfall timeline in any browser |

## Quick Start

Requires Python 3.9+. No `pip install` needed.

```bash
git clone https://github.com/gdsgzdx/aguiview.git
cd aguiview
python aguiview.py examples/broken_run.sse --out trace.html --check
```

> **Note:** `examples/broken_run.sse` is an **intentional failure fixture** containing 3 protocol errors (duplicate tool result, unanswered tool call, and missing `RUN_FINISHED`). With `--check`, this command writes `trace.html` and is **expected to exit with code `1`** (not a program crash).

Run it on the healthy stream fixture to see the passing state (expected exit code `0`):

```bash
python aguiview.py examples/clean_run.sse --check
```

Or emit machine-readable JSON for CI / coding-agent hooks:

```bash
python aguiview.py examples/broken_run.sse --check --json
```

## Rules Checked

| Rule ID | Severity | What it catches |
| :--- | :---: | :--- |
| `DUPLICATE_TOOL_RESULT` | `ERROR` | More than one `TOOL_CALL_RESULT` emitted for the same `toolCallId` |
| `UNANSWERED_TOOL_CALL` | `ERROR` | A `TOOL_CALL_START` never received a matching `TOOL_CALL_RESULT` |
| `INCOMPLETE_RUN` | `ERROR` | `RUN_STARTED` without a closing `RUN_FINISHED` / `RUN_ERROR`, or malformed `STATE_DELTA` |
| `UNCLOSED_TOOL_CALL` | `WARN` | `TOOL_CALL_START` missing `TOOL_CALL_END` before result or stream end |
| `UNKNOWN_TOOL_REF` | `WARN` | `TOOL_CALL_ARGS` / `END` / `RESULT` referencing an unknown `toolCallId` |
| `MALFORMED_JSON` | `ERROR` | Unparseable JSON line in the SSE/JSONL stream |

## Options

| Flag | Default | Description |
| :--- | :--- | :--- |
| `--out <file.html>` | none | Write a self-contained, zero-CDN interactive HTML waterfall timeline |
| `--check` | off | Exit `1` if any `ERROR` anomaly is found (or `WARN` with `--strict`) |
| `--strict` | off | Treat warnings (`WARN`) as failures under `--check` |
| `--json` | off | Print machine-readable summary and anomalies as JSON |
| `--color <mode>` | `auto` | ANSI colored terminal output: `auto`, `always`, or `never` |

## Exit Codes

- `0` — Stream parsed cleanly (and 0 errors when `--check` is set).
- `1` — One or more protocol errors found under `--check` (or warnings under `--strict`).
- `2` — Input file not found or empty/unreadable.

## Known Limitations

- **Offline trace inspection, not a live proxy**: Reads saved `.sse` / `.jsonl` files (or stdin via `-`); does not attach to a live HTTP stream in real time yet.
- **AG-UI event schema focus**: Recognizes standard AG-UI event types (`RUN_*`, `TOOL_CALL_*`, `TEXT_MESSAGE_*`, `STATE_*`, `STEP_*`); custom vendor event types are still rendered in the HTML timeline but not lifecycle-validated.
- **Timestamp fallback**: If events omit a `timestamp` field, relative timing in the waterfall falls back to event sequence order.
