import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).parent / "aguiview.py"
EXAMPLES = Path(__file__).parent / "examples"


class AguiViewTests(unittest.TestCase):
    def run_cli(self, *args: str, stdin: str | None = None) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(SCRIPT), *args],
            input=stdin,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )

    def test_broken_stream_catches_all_three_bugs_and_writes_html(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            html_out = Path(tmp) / "trace.html"
            r = self.run_cli(str(EXAMPLES / "broken_run.sse"), "--out", str(html_out), "--check", "--json")
            self.assertEqual(r.returncode, 1)
            data = json.loads(r.stdout)
            rules = {a["rule"] for a in data["anomalies"]}
            self.assertEqual(rules, {"DUPLICATE_TOOL_RESULT", "UNANSWERED_TOOL_CALL", "INCOMPLETE_RUN"})
            page = html_out.read_text(encoding="utf-8")
            self.assertIn("DUPLICATE_TOOL_RESULT", page)
            self.assertIn("charge_card", page)

    def test_clean_stream_passes(self) -> None:
        r = self.run_cli(str(EXAMPLES / "clean_run.sse"), "--check", "--color", "never")
        self.assertEqual(r.returncode, 0)
        self.assertIn("OK: 0 errors, 0 warnings", r.stdout)

    def test_stdin_jsonl_and_strict_warn(self) -> None:
        stream = '\n'.join([
            '{"type":"RUN_STARTED","runId":"r1"}',
            '{"type":"TOOL_CALL_RESULT","toolCallId":"ghost","content":"x"}',
            '{"type":"RUN_FINISHED","runId":"r1"}',
        ])
        r1 = self.run_cli("-", "--check", "--color", "always", stdin=stream)
        self.assertEqual(r1.returncode, 0)
        self.assertIn("\x1b[1;33mWARN ", r1.stdout)

        r2 = self.run_cli("-", "--check", "--strict", "--color", "never", stdin=stream)
        self.assertEqual(r2.returncode, 1)


if __name__ == "__main__":
    unittest.main()
