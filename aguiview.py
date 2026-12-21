#!/usr/bin/env python3
"""aguiview: Compile AG-UI / Agent SSE & JSONL event streams into an interactive HTML waterfall + protocol checker."""

from __future__ import annotations

import argparse
import ctypes
import html
import json
import os
import sys
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any


@dataclass
class Anomaly:
    event_index: int
    rule: str
    severity: str  # "ERROR" | "WARN"
    message: str


@dataclass
class EventItem:
    index: int
    etype: str
    category: str  # "run" | "tool" | "text" | "state" | "other"
    rel_ms: int
    label: str
    payload: dict[str, Any]


def use_color(mode: str) -> bool:
    if mode != "auto":
        return mode == "always"
    if os.environ.get("NO_COLOR") is not None or not sys.stdout.isatty():
        return False
    if os.name == "nt":
        try:
            k32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
            h, m = k32.GetStdHandle(-11), ctypes.c_uint()
            if k32.GetConsoleMode(h, ctypes.byref(m)):
                k32.SetConsoleMode(h, m.value | 0x0004)
        except Exception:
            return False
    return True


def fmt(text: str, code: str, color: bool) -> str:
    return f"\x1b[{code}m{text}\x1b[0m" if color else text


def classify_event(etype: str) -> str:
    up = etype.upper()
    if up.startswith(("RUN_", "STEP_")):
        return "run"
    if up.startswith("TOOL_"):
        return "tool"
    if up.startswith("TEXT_"):
        return "text"
    if up.startswith("STATE_"):
        return "state"
    return "other"


def summarize_event(ev: dict[str, Any]) -> str:
    et = str(ev.get("type", "UNKNOWN"))
    if et == "TOOL_CALL_START":
        return f"{ev.get('toolCallName', '?')} (id={ev.get('toolCallId', '?')})"
    if et in ("TOOL_CALL_ARGS", "TOOL_CALL_RESULT"):
        body = str(ev.get("delta") or ev.get("content") or "")
        return f"id={ev.get('toolCallId', '?')}  {body[:70]}"
    if et == "TOOL_CALL_END":
        return f"id={ev.get('toolCallId', '?')}"
    if et == "TEXT_MESSAGE_CONTENT":
        return str(ev.get("delta") or "")[:80]
    if et.startswith("RUN_"):
        return f"runId={ev.get('runId', '?')} threadId={ev.get('threadId', '?')}"
    if et == "STATE_DELTA":
        d = ev.get("delta")
        return f"{len(d)} patch op(s)" if isinstance(d, list) else "invalid delta"
    return str(ev.get("message") or ev.get("stepName") or "")[:80]


def parse_and_audit(raw_text: str) -> tuple[list[EventItem], list[Anomaly], dict[str, Any]]:
    events: list[EventItem] = []
    anomalies: list[Anomaly] = []
    base_ts: int | None = None
    run_started = False
    run_closed = False
    tool_starts: dict[str, dict[str, Any]] = {}
    tool_ended: set[str] = set()
    tool_results: dict[str, int] = {}

    ev_idx = 0
    for line_no, raw in enumerate(raw_text.splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith(":") or line.startswith(("event:", "id:", "retry:")):
            continue
        if line.startswith("data:"):
            line = line[5:].strip()
            if not line or line == "[DONE]":
                continue
        ev_idx += 1
        try:
            obj = json.loads(line)
            if not isinstance(obj, dict):
                raise ValueError("event must be a JSON object")
        except (ValueError, json.JSONDecodeError) as exc:
            anomalies.append(Anomaly(ev_idx, "MALFORMED_JSON", "ERROR", f"line {line_no}: {exc}"))
            continue

        et = str(obj.get("type") or obj.get("event") or "UNKNOWN")
        ts = obj.get("timestamp")
        if isinstance(ts, (int, float)):
            ts_int = int(ts)
            if base_ts is None:
                base_ts = ts_int
            rel_ms = max(0, ts_int - base_ts)
        else:
            rel_ms = (ev_idx - 1) * 50

        events.append(EventItem(ev_idx, et, classify_event(et), rel_ms, summarize_event(obj), obj))

        if et == "RUN_STARTED":
            run_started = True
        elif et in ("RUN_FINISHED", "RUN_ERROR"):
            run_closed = True
        elif et == "STATE_DELTA" and not isinstance(obj.get("delta"), list):
            anomalies.append(Anomaly(ev_idx, "INCOMPLETE_RUN", "ERROR", "STATE_DELTA 'delta' is not a JSON Patch list"))
        elif et == "TOOL_CALL_START":
            cid = str(obj.get("toolCallId") or "")
            tool_starts[cid] = {"name": str(obj.get("toolCallName") or "?"), "start_idx": ev_idx, "start_ms": rel_ms}
        elif et == "TOOL_CALL_ARGS":
            cid = str(obj.get("toolCallId") or "")
            if cid not in tool_starts:
                anomalies.append(Anomaly(ev_idx, "UNKNOWN_TOOL_REF", "WARN", f"TOOL_CALL_ARGS for unknown toolCallId '{cid}'"))
        elif et == "TOOL_CALL_END":
            cid = str(obj.get("toolCallId") or "")
            if cid not in tool_starts:
                anomalies.append(Anomaly(ev_idx, "UNKNOWN_TOOL_REF", "WARN", f"TOOL_CALL_END for unknown toolCallId '{cid}'"))
            tool_ended.add(cid)
        elif et == "TOOL_CALL_RESULT":
            cid = str(obj.get("toolCallId") or "")
            if cid not in tool_starts:
                anomalies.append(Anomaly(ev_idx, "UNKNOWN_TOOL_REF", "WARN", f"TOOL_CALL_RESULT for unknown toolCallId '{cid}'"))
            elif cid not in tool_ended:
                anomalies.append(Anomaly(ev_idx, "UNCLOSED_TOOL_CALL", "WARN", f"TOOL_CALL_RESULT arrived before TOOL_CALL_END for '{cid}'"))
            tool_results[cid] = tool_results.get(cid, 0) + 1
            if tool_results[cid] > 1:
                tname = tool_starts.get(cid, {}).get("name", "?")
                anomalies.append(Anomaly(
                    ev_idx, "DUPLICATE_TOOL_RESULT", "ERROR",
                    f"duplicate TOOL_CALL_RESULT (#{tool_results[cid]}) for '{cid}' ({tname})",
                ))

    for cid, meta in tool_starts.items():
        if tool_results.get(cid, 0) == 0:
            anomalies.append(Anomaly(
                meta["start_idx"], "UNANSWERED_TOOL_CALL", "ERROR",
                f"tool call '{cid}' ({meta['name']}) started at #{meta['start_idx']} never received TOOL_CALL_RESULT",
            ))
        elif cid not in tool_ended:
            anomalies.append(Anomaly(
                meta["start_idx"], "UNCLOSED_TOOL_CALL", "WARN",
                f"tool call '{cid}' ({meta['name']}) never emitted TOOL_CALL_END",
            ))
    if run_started and not run_closed:
        anomalies.append(Anomaly(ev_idx, "INCOMPLETE_RUN", "ERROR", "RUN_STARTED without closing RUN_FINISHED or RUN_ERROR"))

    duration_ms = events[-1].rel_ms if events else 0
    stats = {
        "events": len(events),
        "tool_calls": len(tool_starts),
        "duration_ms": duration_ms,
        "errors": sum(1 for a in anomalies if a.severity == "ERROR"),
        "warnings": sum(1 for a in anomalies if a.severity == "WARN"),
    }
    return events, anomalies, stats


def build_html(title: str, events: list[EventItem], anomalies: list[Anomaly], stats: dict[str, Any]) -> str:
    anom_by_idx: dict[int, list[Anomaly]] = {}
    for a in anomalies:
        anom_by_idx.setdefault(a.event_index, []).append(a)
    max_ms = max(1, stats["duration_ms"])
    healthy = stats["errors"] == 0
    badge_cls = "ok" if healthy else "err"
    badge_txt = "HEALTHY" if healthy else f"{stats['errors']} ERROR(S)"

    anom_cards = "".join(
        f'<div class="anom {a.severity.lower()}"><b>{html.escape(a.severity)}</b> '
        f'<code>[{html.escape(a.rule)}]</code> #{a.event_index}: {html.escape(a.message)}</div>'
        for a in anomalies
    ) or '<div class="anom ok">No protocol anomalies detected.</div>'

    rows_html: list[str] = []
    for ev in events:
        pct = min(98.0, round(ev.rel_ms / max_ms * 100.0, 1))
        has_err = ev.index in anom_by_idx
        cat = ev.category
        cls_flag = " has-anom" if has_err else ""
        pretty = html.escape(json.dumps(ev.payload, indent=2, ensure_ascii=False))
        rows_html.append(
            f'<details class="row{cls_flag}" data-cat="{cat}" data-anom="{1 if has_err else 0}">'
            f'<summary><span class="idx">#{ev.index}</span>'
            f'<span class="ms">+{ev.rel_ms}ms</span>'
            f'<span class="tag {cat}">{html.escape(ev.etype)}</span>'
            f'<span class="lbl">{html.escape(ev.label)}</span>'
            f'<span class="bar-wrap"><span class="bar {cat}" style="left:{pct}%"></span></span></summary>'
            f'<pre>{pretty}</pre></details>'
        )

    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>aguiview — {html.escape(title)}</title>
<style>
:root{{--bg:#0b101b;--panel:#111827;--line:#1f2937;--fg:#e2e8f0;--dim:#94a3b8;--ok:#4ade80;--err:#f87171;--warn:#fbbf24;--tool:#c084fc;--text:#38bdf8;--run:#4ade80;--state:#fbbf24;--other:#94a3b8}}
*{{box-sizing:border-box}}body{{margin:0;padding:24px;background:var(--bg);color:var(--fg);font:14px/1.5 ui-sans-serif,system-ui,sans-serif}}
.wrap{{max-width:1080px;margin:0 auto}}.hdr{{display:flex;justify-content:space-between;align-items:center;gap:12px;margin-bottom:16px}}
h1{{margin:0;font-size:18px}}.pill{{padding:4px 10px;border-radius:999px;font:700 12px ui-monospace,monospace}}.pill.ok{{background:#14532d;color:#bbf7d0}}.pill.err{{background:#7f1d1d;color:#fecaca}}
.kpis{{display:grid;grid-template-columns:repeat(4,1fr);gap:10px;margin-bottom:16px}}.kpi{{background:var(--panel);border:1px solid var(--line);border-radius:10px;padding:12px}}
.kpi b{{display:block;font-size:20px}}.kpi span{{color:var(--dim);font-size:12px}}
.anoms{{margin-bottom:16px;display:flex;flex-direction:column;gap:6px}}.anom{{padding:9px 12px;border-radius:8px;font:13px ui-monospace,monospace;background:var(--panel);border:1px solid var(--line)}}
.anom.error{{border-color:#7f1d1d;color:#fecaca}}.anom.warn{{border-color:#78350f;color:#fde68a}}.anom.ok{{border-color:#14532d;color:#bbf7d0}}
.controls{{display:flex;gap:8px;flex-wrap:wrap;margin-bottom:12px}}.controls button{{background:var(--panel);color:var(--fg);border:1px solid var(--line);border-radius:8px;padding:6px 12px;cursor:pointer}}
.controls button.active{{border-color:#38bdf8;color:#38bdf8}}.controls input{{margin-left:auto;background:var(--panel);color:var(--fg);border:1px solid var(--line);border-radius:8px;padding:6px 10px;min-width:220px}}
.row{{background:var(--panel);border:1px solid var(--line);border-radius:8px;margin-bottom:6px}}.row.has-anom{{border-color:#ef4444}}
.row summary{{display:grid;grid-template-columns:46px 68px 188px 1fr 140px;align-items:center;gap:8px;padding:8px 12px;cursor:pointer;list-style:none;font:12.5px ui-monospace,monospace}}
.idx,.ms{{color:var(--dim)}}.tag{{font-weight:700}}.tag.tool{{color:var(--tool)}}.tag.text{{color:var(--text)}}.tag.run{{color:var(--run)}}.tag.state{{color:var(--state)}}
.lbl{{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}}.bar-wrap{{position:relative;height:8px;background:#1e293b;border-radius:4px}}.bar{{position:absolute;top:0;width:10px;height:8px;border-radius:4px;background:var(--text)}}
.bar.tool{{background:var(--tool)}}.bar.run{{background:var(--run)}}.bar.state{{background:var(--state)}}
pre{{margin:0;padding:10px 14px;border-top:1px solid var(--line);overflow:auto;font:12px ui-monospace,monospace;color:#cbd5e1;background:#0f172a}}
</style></head><body><div class="wrap">
<div class="hdr"><h1>aguiview · {html.escape(title)}</h1><span class="pill {badge_cls}">{badge_txt}</span></div>
<div class="kpis">
  <div class="kpi"><b>{stats['events']}</b><span>Events</span></div>
  <div class="kpi"><b>{stats['tool_calls']}</b><span>Tool Calls</span></div>
  <div class="kpi"><b>{stats['errors']} / {stats['warnings']}</b><span>Errors / Warnings</span></div>
  <div class="kpi"><b>{stats['duration_ms']} ms</b><span>Stream Span</span></div>
</div>
<div class="anoms">{anom_cards}</div>
<div class="controls">
  <button class="active" data-f="all">All</button><button data-f="tool">Tool Calls</button><button data-f="text">Text</button><button data-f="state">State</button><button data-f="anom">Anomalies</button>
  <input id="q" type="search" placeholder="Filter events...">
</div>
<div id="list">{''.join(rows_html)}</div>
</div>
<script>
let mode='all';const rows=[...document.querySelectorAll('.row')],q=document.getElementById('q');
function apply(){{const s=q.value.toLowerCase();rows.forEach(r=>{{const m=mode==='all'||(mode==='anom'?r.dataset.anom==='1':r.dataset.cat===mode);r.style.display=(m&&r.textContent.toLowerCase().includes(s))?'':'none';}});}}
document.querySelectorAll('.controls button').forEach(b=>b.onclick=()=>{{document.querySelectorAll('.controls button').forEach(x=>x.classList.remove('active'));b.classList.add('active');mode=b.dataset.f;apply();}});
q.oninput=apply;
</script></body></html>
"""


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="aguiview", description="AG-UI / Agent SSE & JSONL waterfall visualizer and protocol checker.")
    p.add_argument("source", help="Path to .sse / .jsonl file, or '-' for stdin")
    p.add_argument("--out", "-o", type=Path, help="Write self-contained interactive HTML waterfall to path")
    p.add_argument("--check", action="store_true", help="Exit 1 if any ERROR anomaly is found")
    p.add_argument("--strict", action="store_true", help="Also fail on WARN under --check")
    p.add_argument("--json", action="store_true", help="Output JSON summary")
    p.add_argument("--color", choices=("auto", "always", "never"), default="auto")
    args = p.parse_args(argv)

    try:
        if args.source == "-":
            raw = sys.stdin.read()
            label = "stdin"
        else:
            src = Path(args.source)
            if not src.is_file():
                print(f"error: file not found: {src}", file=sys.stderr)
                return 2
            raw = src.read_text(encoding="utf-8", errors="replace")
            label = src.as_posix()
    except OSError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    events, anomalies, stats = parse_and_audit(raw)
    if not events and not anomalies:
        print(f"error: no SSE/JSONL events found in {label}", file=sys.stderr)
        return 2

    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(build_html(label, events, anomalies, stats), encoding="utf-8")

    failed = args.check and (stats["errors"] > 0 or (args.strict and stats["warnings"] > 0))
    if args.json:
        print(json.dumps({
            "source": label, "html_out": args.out.as_posix() if args.out else None,
            "stats": stats, "passed": not failed, "anomalies": [asdict(a) for a in anomalies],
        }, indent=2))
    else:
        color = use_color(args.color)
        for a in anomalies:
            badge = fmt("ERROR", "1;31", color) if a.severity == "ERROR" else fmt("WARN ", "1;33", color)
            print(f"{badge} {fmt(f'[{a.rule}]', '35', color)} {fmt(f'#{a.event_index}', '2', color)} {a.message}")
        if args.out:
            print(fmt(f"HTML waterfall written to {args.out.as_posix()}", "36", color))
        if anomalies:
            st = fmt("FAIL", "1;31", color) if failed else fmt("SUMMARY", "1;33", color)
            print(f"{st}: {stats['errors']} error(s), {stats['warnings']} warning(s) across {stats['events']} events ({stats['tool_calls']} tool calls, {stats['duration_ms']}ms).")
        else:
            print(f"{fmt('OK', '1;32', color)}: 0 errors, 0 warnings across {stats['events']} events ({stats['tool_calls']} tool calls, {stats['duration_ms']}ms).")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
