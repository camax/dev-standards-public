#!/usr/bin/env python3
"""[2026-10-19 ADD] 外部AIに接続せず、引数検証と実プロセスのタイムアウトを検証する。
[2026-11-17 MOD] 旧 agy / hydrogen 外部自動呼び出し廃止・共有キュー手動運用整合・モック回帰試験を追加。
"""

import contextlib
import importlib.util
import io
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.dont_write_bytecode = True
SCRIPT = Path(__file__).resolve().parent.parent / "scripts/multi_perspective_review.py"
spec = importlib.util.spec_from_file_location("multi_perspective_review", SCRIPT)
review = importlib.util.module_from_spec(spec)
spec.loader.exec_module(review)


class TestMultiPerspectiveReview(unittest.TestCase):
    def test_missing_prompt_is_error(self):
        result = subprocess.run(
            [sys.executable, str(SCRIPT)], input="", text=True,
            capture_output=True, timeout=5,
        )
        self.assertEqual(result.returncode, 2)
        self.assertIn("レビュー依頼文が指定されていません", result.stderr)

    def test_timeout_preserves_partial_output(self):
        result = review.run_command(
            "テスト", [sys.executable, "-c",
                    "import sys, time; print('途中出力', flush=True); "
                    "print('途中エラー', file=sys.stderr, flush=True); time.sleep(30)"],
            timeout=1,
        )
        self.assertEqual(result["status"], "timeout (exceeded 1s)")
        self.assertEqual(result["error"], "TimeoutExpired")
        self.assertEqual(result["returncode"], -1)
        self.assertIn("途中出力", result["output"])
        self.assertIn("途中エラー", result["output"])
        self.assertLess(result["duration_sec"], 10)

    def test_success_captures_both_streams(self):
        result = review.run_command(
            "テスト", [sys.executable, "-c",
                    "import sys; print('script.py L12'); print('診断', file=sys.stderr)"],
            timeout=5,
        )
        self.assertEqual(result["status"], "success")
        self.assertEqual(result["returncode"], 0)
        self.assertEqual(result["stdout"], "script.py L12\n")
        self.assertEqual(result["stderr"], "診断\n")
        self.assertTrue(result["evidence_check"]["has_file_ref"])
        self.assertTrue(result["evidence_check"]["has_line_ref"])

    def test_nonzero_exit_is_recorded(self):
        result = review.run_command(
            "テスト", [sys.executable, "-c", "raise SystemExit(7)"], timeout=5,
        )
        self.assertEqual(result["status"], "failed (code 7)")
        self.assertEqual(result["returncode"], 7)

    def test_dry_run_from_other_directory(self):
        result = subprocess.run(
            [sys.executable, str(SCRIPT), "-p", "レビュー依頼", "--dry-run"],
            cwd=SCRIPT.parent.parent.parent, text=True,
            capture_output=True, timeout=5,
        )
        self.assertEqual(result.returncode, 0)
        for marker in ("[DRY-RUN]", "Codex:", "Claude Code:", "Antigravity:", "gemini-brief"):
            self.assertIn(marker, result.stdout)
        self.assertNotIn("agy", result.stdout)
        self.assertNotIn("hydrogen", result.stdout)

    def test_run_command_blocks_forbidden_clis_without_spawning(self):
        with mock.patch.object(review.subprocess, "run") as mock_run:
            for forbidden in ("agy", "/usr/local/bin/agy", "hydrogen", "/home/user/.local/bin/hydrogen"):
                res = review.run_command("Forbidden", [forbidden, "-p", "テスト"], timeout=5)
                self.assertEqual(res["returncode"], -1)
                self.assertEqual(res["error"], "ForbiddenCLIError")
                self.assertTrue(res["status"].startswith("blocked (retired CLI:"))
                self.assertIn("gemini-brief", res["output"])
            mock_run.assert_not_called()

    def test_deprecated_gemini_model_option_warns_on_dry_run(self):
        stdout_buf = io.StringIO()
        stderr_buf = io.StringIO()
        with mock.patch.object(review.subprocess, "run") as mock_run, \
             mock.patch.object(sys, "argv", [str(SCRIPT), "-p", "レビュー依頼", "--gemini-model", "gemini-3.8-flash-high", "--dry-run"]), \
             contextlib.redirect_stdout(stdout_buf), \
             contextlib.redirect_stderr(stderr_buf):
            review.main()
            mock_run.assert_not_called()

        self.assertIn("--gemini-model ('gemini-3.8-flash-high') は廃止されました", stderr_buf.getvalue())
        self.assertIn("[DRY-RUN]", stdout_buf.getvalue())
        self.assertNotIn("agy", stdout_buf.getvalue())
        self.assertNotIn("hydrogen", stdout_buf.getvalue())

    def test_normal_execution_mocks_codex_and_claude_and_marks_gemini_uncollected(self):
        called_cmds = []

        def fake_subprocess_run(cmd, **kwargs):
            called_cmds.append(list(cmd))
            exe = Path(cmd[0]).name
            if exe in ("agy", "hydrogen"):
                raise AssertionError(f"禁止CLIが呼び出されました: {cmd}")
            if exe == "codex":
                return subprocess.CompletedProcess(
                    cmd, 0, stdout="src/service.py L42: 境界値チェックが必要\n", stderr=""
                )
            if exe == "claude":
                return subprocess.CompletedProcess(
                    cmd, 0, stdout="tests/test_service.py line 18: テストケース追加推奨\n", stderr="info log\n"
                )
            raise AssertionError(f"想定外のコマンド: {cmd}")

        with tempfile.TemporaryDirectory() as tmpdir:
            target_file = Path(tmpdir) / "sample.py"
            target_file.write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")
            out_file = Path(tmpdir) / "review_out.md"

            stdout_buf = io.StringIO()
            stderr_buf = io.StringIO()
            with mock.patch.object(review.subprocess, "run", side_effect=fake_subprocess_run) as mock_run, \
                 mock.patch.object(
                     sys, "argv",
                     [str(SCRIPT), "-p", "この変更をレビューしてください", "-t", str(target_file), "-o", str(out_file), "--gemini-model", "legacy-gemini"]
                 ), \
                 contextlib.redirect_stdout(stdout_buf), \
                 contextlib.redirect_stderr(stderr_buf):
                review.main()
                self.assertEqual(mock_run.call_count, 2)

            exe_names = {Path(c[0]).name for c in called_cmds}
            self.assertEqual(exe_names, {"codex", "claude"})
            self.assertTrue(out_file.is_file())
            report_text = out_file.read_text(encoding="utf-8")

        stdout_text = stdout_buf.getvalue()
        stderr_text = stderr_buf.getvalue()

        # 廃止オプション警告が出力されていること
        self.assertIn("--gemini-model ('legacy-gemini') は廃止されました", stderr_text)

        # 未取得のGemini回答を成功・全回答収集完了・レビュー合格と表示しないこと
        self.assertNotIn("=== 全社回答収集完了 ===", stdout_text)
        self.assertIn("Antigravity は手動キュー未取得", stdout_text)
        self.assertNotIn("Antigravity: success", report_text)
        self.assertIn("Antigravity: manual_queue_pending (未取得: 共有キュー手動実行待ち)", report_text)
        self.assertIn("全回答収集完了・レビュー合格ではありません", report_text)
        self.assertIn("指定された廃止オプション --gemini-model (legacy-gemini) は外部自動呼び出し廃止のため無視されました", report_text)

        # Codex / Claude の生回答と根拠検出が維持されていること
        self.assertIn("src/service.py L42: 境界値チェックが必要", report_text)
        self.assertIn("tests/test_service.py line 18: テストケース追加推奨", report_text)
        self.assertIn("- Codex: success", report_text)
        self.assertIn("ファイル参照あり (src/service.py); 行番号参照あり (L42)", report_text)
        self.assertIn("- Claude Code: success", report_text)
        self.assertIn("ファイル参照あり (tests/test_service.py); 行番号参照あり (line 18)", report_text)


if __name__ == "__main__":
    unittest.main()
