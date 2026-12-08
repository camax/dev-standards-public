"""scripts/agy_edit.py の動作と安全検証をテストする。

実装が満たすインタフェース
==========================

    main(argv: list[str], deps) -> int

- argv はプログラム名を含まない引数リスト。戻り値は終了コード(成功は 0)。
- deps は次の属性を持つオブジェクト(テストは types.SimpleNamespace を渡す)。
  実装は main の中で、下記の差し込み口以外の手段で外部コマンド・時刻・
  home・一時置き場・出力先に触れないこと。環境変数は読まない。
  CLI 起動時(__main__)は実装側が本物の値を持つ deps を組み立てる。

    deps.run(cmd: list[str]) -> result
        外部コマンド実行(シェルなし)。result は .returncode: int、
        .stdout: str、.stderr: str を持つ。位置引数1個だけで呼ぶ。
        quota-ctl / agy / agy-run はすべてこれを通す。
    deps.now() -> datetime.datetime
        現在時刻(naive なローカル時刻)。作業単位 id、発行開始時刻、
        state.json の日時に使う。
    deps.home: pathlib.Path
        state.json は home/.local/share/agy-edit/state.json。
    deps.transcript_root: pathlib.Path
        この下の **/transcript.jsonl を探す(本番では
        home/.gemini/antigravity-cli/brain)。
        「発行開始時刻より後に更新」は、ファイルの st_mtime と、
        agy-run を呼ぶ直前の deps.now().timestamp() を比べる。
    deps.tmpdir: pathlib.Path
        結合した本文の一時ファイルを作るディレクトリ。
    deps.mkdtemp() -> str
        selftest の作業ディレクトリ(空)を作って絶対パスを返す。
    deps.out / deps.err: テキストストリーム
        標準出力・標準エラーの代わり(write できるもの)。

- state.json のキーは "agy_version"(`agy --version` の stdout を strip した値)。
  日時のキー名は問わない。
- バージョン警告の文には "version" か "バージョン" を含める。警告しない通常発行の
  出力には、どちらの語も出さない。
- --dry-run の作業単位の予定には、--unit-id が無ければ deps.now() から作る id を
  表示する。
- 表示は deps.out / deps.err に書く(argparse の出力はテスト側で拾う)。
- 引数エラーは、非ゼロの return でも SystemExit(非ゼロ)でもよい。
- KeyboardInterrupt は、再送出でも非ゼロの return でもよい(close は必ず1回)。
- SIGTERM は実際には送らず、実装が登録したハンドラを直接呼んで検査する。
- transcript.jsonl の1行目の content には
  `<!-- WORK_UNIT_META: {"unit_id":"<unit>","exec_id":"e-<slug>"} -->` があり、
  unit_id と exec_id の両方が一致するファイルだけを対象にする。
"""

import contextlib
import importlib.util
import io
import json
import os
import signal
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/agy_edit.py"

PREAMBLE = (
    "シェルコマンドは一切実行しない。ファイルの読み取り・編集・作成は、"
    "組み込みのファイル操作だけで行う。作業が終わったら、編集・作成した"
    "ファイルの一覧を返す。"
)
GOOD_MODEL = "gemini-4-hydrogen-medium"
NOW = datetime(2026, 1, 2, 3, 4, 5)
SLUG = "sample-task"
UNIT = "agy-edit-sample-task-20260102030405"
SELFTEST_UNIT = "agy-edit-agy-edit-selftest-20260102030405"
VERSION = "9.8.7"
# 先頭10文字より後ろの印は、どの出力にも現れてはならない。
BODY = "これは本文の先頭部分です。BODY-SECRET-MARKER-XYZ を含む指示。\n"
MARKER = "BODY-SECRET-MARKER-XYZ"


def _result(returncode=0, stdout="", stderr=""):
    return SimpleNamespace(returncode=returncode, stdout=stdout, stderr=stderr)


class FakeRunner:
    """quota-ctl / agy / agy-run の偽物。未知のコマンドは失敗させる。"""

    def __init__(self, base):
        self.base = Path(base)
        self.transcripts = self.base / "brain"
        self.calls = []

        self.quota = _result(stdout="[AG] 残量=80% 判定=ALLOW\n")
        self.active_units = []
        self.status_stdout = None
        self.start_stdout = json.dumps({"started": True})
        self.close_rc = 0
        self.version = _result(stdout=VERSION + "\n")

        self.agy_rc = 0
        self.agy_raises = None
        self.agy_sigterm = False
        self.start_raises = None
        self.transcript_slug = None  # None なら今回の slug
        self.status = "SUCCESS"
        self.denied = "null"
        self.models = [GOOD_MODEL]
        self.transcript_unit = None  # None なら今回の unit_id
        self.report_mode = "ok"  # ok / no_line / missing
        self.report_head_extra = []
        self.report_response = "done"
        self.selftest_sample = "alpha\nbeta\ngamma\nchecked\n"
        self.selftest_result = "4\n"

        self.brief_path = None
        self.brief_text = None
        self.brief_mode = None

    def __call__(self, cmd):
        assert isinstance(cmd, list), "コマンドは引数リストで渡す"
        assert all(isinstance(a, str) for a in cmd), "引数はすべて str"
        self.calls.append(list(cmd))
        if cmd == ["quota-ctl", "status"]:
            return self.quota
        if cmd == ["quota-ctl", "work-unit", "status"]:
            stdout = self.status_stdout
            if stdout is None:
                stdout = json.dumps({
                    "active_units": self.active_units,
                    "total_units": len(self.active_units),
                })
            return _result(stdout=stdout)
        if cmd[:3] == ["quota-ctl", "work-unit", "start"]:
            if self.start_raises is not None:
                raise self.start_raises
            return _result(stdout=self.start_stdout)
        if cmd[:3] == ["quota-ctl", "work-unit", "close"]:
            return _result(returncode=self.close_rc, stdout="{}")
        if cmd == ["agy", "--version"]:
            return self.version
        if cmd and cmd[0] == "agy-run":
            return self._agy_run(cmd)
        raise AssertionError(f"想定外のコマンド: {cmd}")

    def _agy_run(self, cmd):
        unit = cmd[cmd.index("--unit-id") + 1]
        workdir = Path(cmd[cmd.index("--workdir") + 1])
        slug = cmd[-2]
        self.brief_path = Path(cmd[-1])
        self.brief_text = self.brief_path.read_text(encoding="utf-8")
        self.brief_mode = stat.S_IMODE(self.brief_path.stat().st_mode)
        if self.agy_raises is not None:
            raise self.agy_raises
        if self.agy_sigterm:
            handler = signal.getsignal(signal.SIGTERM)
            assert callable(handler), "SIGTERM のハンドラが登録されていない"
            handler(signal.SIGTERM, None)
            raise AssertionError("SIGTERM のハンドラが中断しなかった")

        if slug == "agy-edit-selftest":
            if self.selftest_sample is not None:
                (workdir / "sample.txt").write_text(
                    self.selftest_sample, encoding="utf-8")
            if self.selftest_result is not None:
                (workdir / "result.txt").write_text(
                    self.selftest_result, encoding="utf-8")

        if self.models is not None:
            self.write_transcript(
                "current", self.transcript_unit or unit,
                self.transcript_slug or slug,
                self.models, NOW.timestamp() + 5)

        report = self.base / "report.md"
        if self.report_mode != "missing":
            lines = ["# report", "", f"- status: {self.status}",
                     "- finished_reason: None", "- duration_seconds: 44.5"]
            if self.denied is not None:
                lines.append(f"- denied_actions: {self.denied}")
            lines += self.report_head_extra
            lines += ["", "## response", "", self.report_response, ""]
            report.write_text("\n".join(lines), encoding="utf-8")
        stdout = "" if self.report_mode == "no_line" else f"report: {report}\n"
        return _result(returncode=self.agy_rc, stdout=stdout)

    def write_transcript(self, name, unit, slug, models, mtime):
        path = self.transcripts / name / "logs" / "transcript.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        meta = json.dumps({"unit_id": unit, "exec_id": f"e-{slug}"})

        def row(index, content, **extra):
            return {
                "content": content, "created_at": NOW.isoformat(),
                "source": "MODEL", "status": "DONE", "step_index": index,
                "type": "PLANNER_RESPONSE", **extra,
            }

        rows = [row(0, f"<!-- WORK_UNIT_META: {meta} -->\n本文")]
        rows += [row(i, "ok", model=m) for i, m in enumerate(models, 1)]
        path.write_text(
            "".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
        os.utime(path, (mtime, mtime))

    def named(self, *prefix):
        return [c for c in self.calls if c[:len(prefix)] == list(prefix)]

    @property
    def agy_runs(self):
        return self.named("agy-run")

    @property
    def starts(self):
        return self.named("quota-ctl", "work-unit", "start")

    @property
    def closes(self):
        return self.named("quota-ctl", "work-unit", "close")


class AgyEditTestCase(unittest.TestCase):
    def setUp(self):
        self._forbid_real_world()
        self.mod = self._load_module()

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.home = self.base / "home"
        self.tmp = self.base / "tmp"
        self.workdir = self.base / "work"
        self.fake_dir = self.base / "fake"
        for d in (self.home, self.tmp, self.workdir, self.fake_dir):
            d.mkdir()
        self.brief = self.base / "brief.md"
        self.brief.write_text(BODY, encoding="utf-8")
        self.runner = FakeRunner(self.fake_dir)
        self.selftest_dirs = []
        self.out = io.StringIO()
        self.err = io.StringIO()

    def _forbid_real_world(self):
        """差し込み口を迂回した実装は、ここで失敗させる。"""
        boom = AssertionError("deps を経由せず本物の環境に触れた")
        targets = [
            (subprocess, "run"), (subprocess, "Popen"),
            (subprocess, "call"), (subprocess, "check_call"),
            (subprocess, "check_output"), (os, "system"), (os, "popen"),
            (os, "execv"), (os, "execvp"), (os, "posix_spawn"),
            (os.path, "expanduser"), (Path, "home"), (Path, "expanduser"),
        ]
        for obj, name in targets:
            if not hasattr(obj, name):
                continue
            patcher = patch.object(obj, name, side_effect=boom)
            patcher.start()
            self.addCleanup(patcher.stop)

    def _load_module(self):
        try:
            spec = importlib.util.spec_from_file_location("agy_edit", SCRIPT)
            module = importlib.util.module_from_spec(spec)
            sys.modules["agy_edit"] = module
            self.addCleanup(sys.modules.pop, "agy_edit", None)
            with patch.object(sys, "dont_write_bytecode", True):
                spec.loader.exec_module(module)
        except Exception as e:
            self.fail(f"scripts/agy_edit.py を読み込めない: {e!r}")
        return module

    def _mkdtemp(self):
        path = self.base / f"selftest-{len(self.selftest_dirs)}"
        path.mkdir()
        self.selftest_dirs.append(path)
        return str(path)

    def call(self, argv):
        deps = SimpleNamespace(
            run=self.runner,
            now=lambda: NOW,
            home=self.home,
            transcript_root=self.runner.transcripts,
            tmpdir=self.tmp,
            mkdtemp=self._mkdtemp,
            out=self.out,
            err=self.err,
        )
        # argparse が sys.stdout/err に直接書いても拾えるようにする。
        with contextlib.redirect_stdout(self.out), \
                contextlib.redirect_stderr(self.err):
            try:
                return self.mod.main(list(argv), deps)
            except SystemExit as e:
                if e.code is None:
                    return 0
                return e.code if isinstance(e.code, int) else 1

    def args(self, *extra, slug=SLUG):
        return ["--workdir", str(self.workdir), "--slug", slug,
                "--brief", str(self.brief), *extra]

    def output(self):
        return self.out.getvalue() + self.err.getvalue()

    @property
    def state_path(self):
        return self.home / ".local/share/agy-edit/state.json"

    def write_state(self, text):
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        self.state_path.write_text(text, encoding="utf-8")

    def assert_closed_once(self, unit=UNIT):
        self.assertEqual(
            self.runner.closes,
            [["quota-ctl", "work-unit", "close", "--unit-id", unit]])


def left_open_message(unit):
    return (
        f"作業単位 {unit} は閉じていません。AG が動いている可能性があります。"
        "停止を確認してから "
        f"`quota-ctl work-unit close --unit-id {unit}` を実行してください")


def raised_by(func):
    """送出された例外を返す。KeyboardInterrupt で全テストが止まるのを防ぐ。"""
    try:
        func()
    except BaseException as e:
        return e
    return None


class FakeGroup:
    """偽のプロセスグループ。本物の os.killpg は呼ばせない。"""

    PID = 424242

    def __init__(self, alive=True, stops_on_term=True):
        self.alive = alive
        self.stops_on_term = stops_on_term
        self.signals = []
        self.term_raises = None

    def killpg(self, pgid, signum):
        assert pgid == self.PID, f"想定外のグループ: {pgid}"
        self.signals.append(signum)
        if not self.alive:
            raise ProcessLookupError()
        if signum == signal.SIGTERM:
            if self.term_raises is not None:
                error, self.term_raises = self.term_raises, None
                raise error
            if self.stops_on_term:
                self.alive = False
        elif signum == signal.SIGKILL:
            self.alive = False

    @property
    def sent(self):
        """生存確認(0)を除く、実際に送ったシグナル。"""
        return [s for s in self.signals if s != 0]

    def process(self, communicate_error=None, exit_code=0):
        """exit_code が None なら、終了コードが最後まで取れない子。"""
        proc = MagicMock()
        proc.pid = self.PID
        proc.returncode = exit_code
        proc.poll.return_value = exit_code
        if communicate_error is None:
            proc.communicate.return_value = ("out", "err")
        else:
            proc.communicate.side_effect = communicate_error
        return proc


class InterruptSafetyTests(AgyEditTestCase):
    def assert_left_open(self, unit):
        self.assertEqual(self.runner.closes, [])
        self.assertIn(left_open_message(unit), self.output())

    @contextlib.contextmanager
    def fake_processes(self, group, **popen):
        with patch.object(subprocess, "Popen", **popen) as mock, \
                patch.object(os, "killpg", side_effect=group.killpg), \
                patch.object(self.mod, "STOP_GRACE_SECONDS", 0.05):
            yield mock

    def use_real_runner_for_agy_run(self):
        """agy-run だけ本番の run_command(Popen は偽物)を通す。"""
        fake = self.runner

        def run(cmd):
            if cmd[0] == "agy-run":
                fake.calls.append(list(cmd))
                return self.mod.run_command(cmd)
            return fake(cmd)

        run.transcripts = fake.transcripts
        self.runner = run
        return fake

    def issue_with(self, group, *extra, active=(), **popen):
        """発行して (終了コード, FakeRunner) を返す。"""
        self.out, self.err = io.StringIO(), io.StringIO()
        self.runner = FakeRunner(self.fake_dir)
        self.runner.active_units = list(active)
        fake = self.use_real_runner_for_agy_run()
        with self.fake_processes(group, **popen):
            code = self.call(self.args(*extra))
        self.runner = fake
        self.assertEqual(len(fake.agy_runs), 1, self.output())
        return code, fake

    def interrupts(self):
        return (KeyboardInterrupt(), self.mod.Terminated(),
                RuntimeError("boom"))

    # h
    def test_stop_grace_seconds_is_ten(self):
        self.assertEqual(self.mod.STOP_GRACE_SECONDS, 10)

    # 子の終了コードが取れない間は、停止済みとしない
    def test_missing_exit_code_after_interrupt_raises_processes_remain(self):
        group = FakeGroup()
        proc = group.process(KeyboardInterrupt(), exit_code=None)
        with self.fake_processes(group, return_value=proc):
            got = raised_by(lambda: self.mod.run_command(["dummy"]))
        self.assertIsInstance(got, self.mod.ProcessesRemain)
        self.assertNotIn(signal.SIGKILL, group.signals)

    def test_missing_exit_code_after_interrupt_leaves_unit_open(self):
        group = FakeGroup()
        code, _ = self.issue_with(
            group, return_value=group.process(
                KeyboardInterrupt(), exit_code=None))
        self.assertNotEqual(code, 0)
        self.assert_left_open(UNIT)

    def test_missing_exit_code_after_normal_exit_raises_processes_remain(self):
        group = FakeGroup(alive=False)
        proc = group.process(exit_code=None)
        with self.fake_processes(group, return_value=proc):
            got = raised_by(lambda: self.mod.run_command(["dummy"]))
        self.assertIsInstance(got, self.mod.ProcessesRemain)
        self.assertEqual(group.sent, [])

    def test_missing_exit_code_after_normal_exit_leaves_unit_open(self):
        group = FakeGroup(alive=False)
        code, _ = self.issue_with(
            group, return_value=group.process(exit_code=None))
        self.assertNotEqual(code, 0)
        self.assert_left_open(UNIT)

    def test_exit_code_obtained_within_grace_closes_once(self):
        group = FakeGroup()
        proc = group.process(KeyboardInterrupt(), exit_code=None)
        polls = []

        def poll():
            polls.append(True)
            if len(polls) < 3:
                return None
            proc.returncode = -signal.SIGTERM
            return proc.returncode

        proc.poll.side_effect = poll
        self.runner = FakeRunner(self.fake_dir)
        fake = self.use_real_runner_for_agy_run()
        with self.fake_processes(group, return_value=proc), \
                patch.object(self.mod, "STOP_GRACE_SECONDS", 2.0):
            code = self.call(self.args())
        self.runner = fake
        self.assertNotEqual(code, 0)
        self.assertGreaterEqual(len(polls), 3)
        self.assert_closed_once()
        self.assertNotIn("閉じていません", self.output())

    # 停止未確認の例外が、2回目の中断に置き換わる場合
    def assert_stays_open_despite(self, second, group, *extra,
                                  unit=UNIT, **popen):
        """second の patch で2回目の中断を起こしても、close しないこと。"""
        self.out, self.err = io.StringIO(), io.StringIO()
        self.runner = FakeRunner(self.fake_dir)
        fake = self.use_real_runner_for_agy_run()
        codes = []
        with self.fake_processes(group, **popen), second as fired:
            got = raised_by(
                lambda: codes.append(self.call(self.args(*extra))))
        self.runner = fake
        self.assertTrue(fired, "2回目の中断が起きていない")
        if got is None:
            self.assertNotEqual(codes, [0])
        else:
            self.assertIsInstance(
                got, (KeyboardInterrupt, self.mod.Terminated,
                      self.mod.ProcessesRemain))
        self.assertEqual(len(fake.agy_runs), 1, self.output())
        self.assert_left_open(unit)

    @contextlib.contextmanager
    def interrupt_on_brief_unlink(self, error):
        """一時指示書の削除の直後に、1回だけ中断する。"""
        real, fired = os.unlink, []

        def unlink(path, *args, **kwargs):
            real(path, *args, **kwargs)
            if not fired and Path(path).parent == self.tmp:
                fired.append(True)
                raise error

        with patch.object(os, "unlink", side_effect=unlink):
            yield fired

    @contextlib.contextmanager
    def interrupt_on_restore(self, group, nth):
        """停止の通知より後の、nth 回目の restore_signals で中断する。"""
        real, fired, count = self.mod.restore_signals, [], []

        def restore(previous):
            real(previous)
            if signal.SIGTERM in group.signals:
                count.append(True)
                if len(count) == nth:
                    fired.append(True)
                    raise KeyboardInterrupt()

        with patch.object(self.mod, "restore_signals", side_effect=restore):
            yield fired

    def test_interrupt_in_unlink_after_unconfirmed_stop(self):
        for error in (KeyboardInterrupt(), self.mod.Terminated()):
            with self.subTest(error=type(error).__name__):
                group = FakeGroup(stops_on_term=False)
                self.assert_stays_open_despite(
                    self.interrupt_on_brief_unlink(error), group,
                    return_value=group.process(KeyboardInterrupt()))

    def test_interrupt_in_unlink_with_given_unit_still_warns(self):
        group = FakeGroup(stops_on_term=False)
        self.assert_stays_open_despite(
            self.interrupt_on_brief_unlink(KeyboardInterrupt()), group,
            "--unit-id", "given-unit", unit="given-unit",
            return_value=group.process(KeyboardInterrupt()))

    def test_interrupt_in_restore_signals_after_unconfirmed_stop(self):
        group = FakeGroup(stops_on_term=False)
        self.assert_stays_open_despite(
            self.interrupt_on_restore(group, 1), group,
            return_value=group.process(KeyboardInterrupt()))

    def test_interrupt_in_outer_restore_signals_still_warns(self):
        # 停止の通知後の2回目の restore_signals は、main の後始末。
        group = FakeGroup(stops_on_term=False)
        self.assert_stays_open_despite(
            self.interrupt_on_restore(group, 2), group,
            return_value=group.process(KeyboardInterrupt()))

    def test_interrupt_in_unlink_after_interrupted_popen(self):
        self.assert_stays_open_despite(
            self.interrupt_on_brief_unlink(KeyboardInterrupt()), FakeGroup(),
            side_effect=KeyboardInterrupt())

    # a
    def test_interrupt_inside_popen_raises_processes_remain(self):
        for error in self.interrupts():
            with self.subTest(error=type(error).__name__):
                group = FakeGroup()
                with self.fake_processes(group, side_effect=error):
                    got = raised_by(
                        lambda: self.mod.run_command(["dummy"]))
                self.assertIsInstance(got, self.mod.ProcessesRemain)

    def test_interrupt_inside_popen_leaves_unit_open(self):
        for error in self.interrupts():
            with self.subTest(error=type(error).__name__):
                code, _ = self.issue_with(FakeGroup(), side_effect=error)
                self.assertNotEqual(code, 0)
                self.assert_left_open(UNIT)

    def test_popen_oserror_closes_unit(self):
        code, _ = self.issue_with(
            FakeGroup(), side_effect=OSError("not found"))
        self.assertNotEqual(code, 0)
        self.assert_closed_once()

    # b
    def test_confirmed_stop_after_interrupt_closes_once(self):
        def sigterm(*args, **kwargs):
            signal.getsignal(signal.SIGTERM)(signal.SIGTERM, None)

        for name, error in (("keyboard", KeyboardInterrupt()),
                            ("runtime", RuntimeError("boom")),
                            ("sigterm", sigterm)):
            with self.subTest(name):
                group = FakeGroup()
                code, _ = self.issue_with(
                    group, return_value=group.process(error))
                self.assertNotEqual(code, 0)
                self.assert_closed_once()
                self.assertEqual(group.sent, [signal.SIGTERM])
                self.assertNotIn("閉じていません", self.output())

    # c, d
    def test_unconfirmed_stop_leaves_unit_open_without_kill(self):
        group = FakeGroup(stops_on_term=False)
        code, _ = self.issue_with(
            group, return_value=group.process(KeyboardInterrupt()))
        self.assertNotEqual(code, 0)
        self.assert_left_open(UNIT)
        self.assertEqual(group.sent, [signal.SIGTERM])
        self.assertNotIn(signal.SIGKILL, group.signals)

    def test_unconfirmed_stop_with_given_unit_shows_same_message(self):
        group = FakeGroup(stops_on_term=False)
        code, _ = self.issue_with(
            group, "--unit-id", "given-unit",
            return_value=group.process(KeyboardInterrupt()))
        self.assertNotEqual(code, 0)
        self.assert_left_open("given-unit")

    # e
    def test_second_interrupt_while_stopping_raises_processes_remain(self):
        group = FakeGroup()
        group.term_raises = KeyboardInterrupt()
        proc = group.process(KeyboardInterrupt())
        with self.fake_processes(group, return_value=proc):
            got = raised_by(lambda: self.mod.run_command(["dummy"]))
        self.assertIsInstance(got, self.mod.ProcessesRemain)
        self.assertNotIn(signal.SIGKILL, group.signals)

    def test_second_interrupt_while_stopping_leaves_unit_open(self):
        group = FakeGroup()
        group.term_raises = KeyboardInterrupt()
        code, _ = self.issue_with(
            group, return_value=group.process(KeyboardInterrupt()))
        self.assertNotEqual(code, 0)
        self.assert_left_open(UNIT)

    # f
    def test_remaining_group_after_normal_exit_raises_without_signal(self):
        group = FakeGroup(alive=True)
        with self.fake_processes(group, return_value=group.process()):
            got = raised_by(lambda: self.mod.run_command(["dummy"]))
        self.assertIsInstance(got, self.mod.ProcessesRemain)
        self.assertEqual(group.sent, [])

    def test_empty_group_after_normal_exit_returns_result(self):
        group = FakeGroup(alive=False)
        with self.fake_processes(group, return_value=group.process()):
            result = self.mod.run_command(["dummy"])
        self.assertIsInstance(result, subprocess.CompletedProcess)
        self.assertEqual(
            (result.returncode, result.stdout, result.stderr),
            (0, "out", "err"))
        self.assertEqual(group.sent, [])

    def test_remaining_group_after_normal_exit_leaves_unit_open(self):
        group = FakeGroup(alive=True)
        code, _ = self.issue_with(group, return_value=group.process())
        self.assertNotEqual(code, 0)
        self.assert_left_open(UNIT)
        self.assertEqual(group.sent, [])

    # g
    def test_interrupt_never_closes_given_unit_or_others(self):
        for stops in (True, False):
            with self.subTest(stops=stops):
                group = FakeGroup(stops_on_term=stops)
                code, fake = self.issue_with(
                    group, "--unit-id", "given-unit",
                    active=["other-unit", "given-unit"],
                    return_value=group.process(KeyboardInterrupt()))
                self.assertNotEqual(code, 0)
                self.assertEqual(fake.starts, [])
                self.assertEqual(fake.closes, [])

    def test_interrupted_close_is_not_repeated(self):
        fake = self.runner

        def run(cmd):
            result = fake(cmd)
            if cmd[:3] == ["quota-ctl", "work-unit", "close"]:
                raise KeyboardInterrupt()
            return result

        run.transcripts = fake.transcripts
        self.runner = run
        got = raised_by(lambda: self.assertNotEqual(
            self.call(self.args()), 0))
        self.runner = fake
        self.assertNotIsInstance(got, AssertionError)
        self.assert_closed_once()

    def test_unit_is_not_closed_when_processes_may_remain(self):
        self.runner.agy_raises = self.mod.ProcessesRemain()
        self.assertNotEqual(self.call(self.args()), 0)
        self.assert_left_open(UNIT)
        self.assertFalse(self.runner.brief_path.exists())

    def test_warns_for_given_unit_when_processes_may_remain(self):
        self.runner.agy_raises = self.mod.ProcessesRemain()
        self.assertNotEqual(
            self.call(self.args("--unit-id", "given-unit")), 0)
        self.assert_left_open("given-unit")

    def test_start_with_remaining_processes_is_not_closed(self):
        self.runner.start_raises = self.mod.ProcessesRemain()
        self.assertNotEqual(self.call(self.args()), 0)
        self.assert_left_open(UNIT)

    def test_close_ignores_interrupt_signals(self):
        seen = []

        def run(cmd):
            if cmd[:3] == ["quota-ctl", "work-unit", "close"]:
                seen.extend(signal.getsignal(s)
                            for s in (signal.SIGINT, signal.SIGTERM))
            return fake(cmd)

        fake, self.runner = self.runner, run
        run.transcripts = fake.transcripts
        self.assertEqual(self.call(self.args()), 0, self.output())
        self.assertEqual(seen, [signal.SIG_IGN, signal.SIG_IGN])

    def test_unconfirmed_stop_raises_processes_remain(self):
        group = FakeGroup()
        proc = group.process(KeyboardInterrupt())
        with self.fake_processes(group, return_value=proc) as popen, \
                patch.object(self.mod, "stop_group", return_value=False):
            got = raised_by(lambda: self.mod.run_command(["dummy"]))
        self.assertIsInstance(got, self.mod.ProcessesRemain)
        self.assertIs(popen.call_args.kwargs["start_new_session"], True)

    def test_production_deps_and_dry_run_do_not_probe_tmpdir(self):
        boom = AssertionError("一時置き場を早く決めている")
        with patch.object(Path, "home", return_value=self.home), \
                patch.object(tempfile, "gettempdir", side_effect=boom):
            deps = self.mod.production_deps()
            deps.out, deps.err = self.out, self.err
            deps.now = lambda: NOW
            code = self.mod.main(self.args("--dry-run"), deps)
        self.assertEqual(code, 0, self.output())


class ProcessGroupTests(unittest.TestCase):
    """本物の python の子と孫で、グループへの終了通知を確認する。"""

    CHILD = (
        "import subprocess, sys, time\n"
        "subprocess.Popen([sys.executable, '-I', '-c', sys.argv[1],"
        " sys.argv[2]])\n"
        "time.sleep(60)\n"
    )
    GRANDCHILD = (
        "import os, signal, sys, time\n"
        "{setup}"
        "tmp = sys.argv[1] + '.tmp'\n"
        "with open(tmp, 'w') as f:\n"
        "    f.write(str(os.getpid()))\n"
        "os.replace(tmp, sys.argv[1])\n"
        "time.sleep(60)\n"
    )

    def setUp(self):
        self.mod = AgyEditTestCase._load_module(self)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.pid_file = Path(tmp.name) / "grandchild.pid"

    def alive(self, pid):
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        return True

    def kill_grandchild(self):
        """テストの後始末。孫が残っていれば、テスト側で確実に殺す。"""
        if not self.pid_file.exists():
            return
        with contextlib.suppress(ProcessLookupError):
            os.kill(int(self.pid_file.read_text()), signal.SIGKILL)

    def interrupt(self, setup):
        """孫の起動後に中断し、(送出された例外, 孫の pid) を返す。"""
        # 一時ディレクトリの削除より先に実行される(後入れ先出し)。
        self.addCleanup(self.kill_grandchild)

        def on_alarm(signum, frame):
            if self.pid_file.exists():
                signal.setitimer(signal.ITIMER_REAL, 0)
                raise KeyboardInterrupt()

        previous = signal.signal(signal.SIGALRM, on_alarm)
        self.addCleanup(signal.signal, signal.SIGALRM, previous)
        self.addCleanup(signal.setitimer, signal.ITIMER_REAL, 0)
        signal.setitimer(signal.ITIMER_REAL, 0.1, 0.1)
        with patch.object(self.mod, "STOP_GRACE_SECONDS", 1.0):
            got = raised_by(lambda: self.mod.run_command([
                sys.executable, "-I", "-c", self.CHILD,
                self.GRANDCHILD.format(setup=setup), str(self.pid_file)]))
        return got, int(self.pid_file.read_text())

    def test_grandchild_is_stopped(self):
        got, pid = self.interrupt("")
        self.assertIsInstance(got, KeyboardInterrupt)
        deadline = time.monotonic() + 5
        while self.alive(pid) and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertFalse(self.alive(pid), "孫プロセスが残っている")

    def test_grandchild_ignoring_sigterm_survives_and_is_not_killed(self):
        with patch.object(os, "killpg", wraps=os.killpg) as killpg:
            got, pid = self.interrupt(
                "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n")
        self.assertIsInstance(got, self.mod.ProcessesRemain)
        self.assertTrue(self.alive(pid), "孫プロセスが kill された")
        sent = [c.args[1] for c in killpg.call_args_list]
        self.assertIn(signal.SIGTERM, sent)
        self.assertNotIn(signal.SIGKILL, sent)


class ArgumentTests(AgyEditTestCase):
    def test_forbidden_arguments_are_rejected(self):
        cases = [
            ["--allow-cmd"], ["--allow-cmd", "ls"], ["--allow-cmd=ls"],
            ["--allow"], ["--allow=ls"],
            ["--mode", "plan"], ["--mode=plan"], ["--mod=plan"],
            ["--sandbox"], ["--sandbox=false"], ["--sand"],
            ["--model", "x"], ["--model=x"], ["--mode"],
            ["--dangerously-skip-permissions"],
            ["--dangerously-skip-permissions=true"], ["--dangerously"],
        ]
        for extra in cases:
            with self.subTest(extra=extra):
                self.out, self.err = io.StringIO(), io.StringIO()
                self.assertNotEqual(self.call(self.args(*extra)), 0)
                self.assertTrue(self.output().strip(), "理由を表示する")
                self.assertEqual(self.runner.calls, [])

    def test_abbreviated_options_are_not_accepted(self):
        argv = self.args()
        argv[0] = "--work"
        self.assertNotEqual(self.call(argv), 0)
        self.assertEqual(self.runner.calls, [])

    def test_required_arguments(self):
        for option in ("--workdir", "--slug", "--brief"):
            with self.subTest(missing=option):
                argv = self.args()
                i = argv.index(option)
                del argv[i:i + 2]
                self.assertNotEqual(self.call(argv), 0)
                self.assertEqual(self.runner.calls, [])

    def test_workdir_must_be_existing_absolute_path(self):
        for workdir in (".", str(self.base / "nothing")):
            with self.subTest(workdir=workdir):
                argv = self.args()
                argv[1] = workdir
                self.assertNotEqual(self.call(argv), 0)
                self.assertEqual(self.runner.calls, [])

    def test_invalid_slug_is_rejected(self):
        for slug in ("task-20260102", "task-2026-01-02", "_task", "-task",
                     "a b", "a/b", "a.b", "日本語", ""):
            with self.subTest(slug=slug):
                self.assertNotEqual(self.call(self.args(slug=slug)), 0)
                self.assertEqual(self.runner.calls, [])

    def test_help(self):
        self.assertEqual(self.call(["--help"]), 0)
        self.assertEqual(self.runner.calls, [])


class IssueTests(AgyEditTestCase):
    def test_success_agy_run_arguments_and_brief(self):
        self.assertEqual(self.call(self.args()), 0, self.output())

        self.assertEqual(len(self.runner.agy_runs), 1)
        cmd = self.runner.agy_runs[0]
        self.assertEqual(cmd[:-1], [
            "agy-run", "--sandbox", "--mode", "accept-edits",
            "--unit-id", UNIT, "--workdir", str(self.workdir), SLUG,
        ])
        self.assertNotIn("--allow-cmd", cmd)

        self.assertTrue(self.runner.brief_text.startswith(PREAMBLE))
        self.assertTrue(self.runner.brief_text.endswith(BODY))
        self.assertEqual(self.runner.brief_mode, 0o600)
        self.assertEqual(self.runner.brief_path.parent, self.tmp)
        self.assertFalse(self.runner.brief_path.exists())
        self.assertEqual(list(self.tmp.iterdir()), [])
        self.assertTrue(self.brief.exists())

        output = self.output()
        self.assertNotIn(MARKER, output)
        self.assertIn(str(len(BODY.encode("utf-8"))), output)
        self.assertIn(
            str(len(self.runner.brief_text.encode("utf-8"))), output)
        for text in (GOOD_MODEL, "SUCCESS", "None", "null", "44.5"):
            self.assertIn(text, output)

    def test_only_allowed_agy_command_is_version(self):
        self.assertEqual(self.call(self.args()), 0, self.output())
        self.assertEqual(self.runner.named("agy"), [["agy", "--version"]])
        calls = self.runner.calls
        self.assertLess(calls.index(["agy", "--version"]),
                        calls.index(self.runner.agy_runs[0]))

    def test_temp_brief_is_removed_on_failure(self):
        self.runner.agy_rc = 1
        self.assertNotEqual(self.call(self.args()), 0)
        self.assertIsNotNone(self.runner.brief_path)
        self.assertFalse(self.runner.brief_path.exists())


class DryRunTests(AgyEditTestCase):
    def assert_nothing_happened(self):
        self.assertEqual(self.runner.calls, [])
        self.assertEqual(list(self.home.rglob("*")), [])
        self.assertEqual(list(self.tmp.rglob("*")), [])
        self.assertEqual(list(self.workdir.rglob("*")), [])
        self.assertEqual(self.selftest_dirs, [])

    def test_dry_run_runs_and_writes_nothing(self):
        self.assertEqual(
            self.call(self.args("--dry-run")), 0, self.output())
        self.assert_nothing_happened()
        output = self.output()
        self.assertIn(PREAMBLE, output)
        self.assertNotIn(MARKER, output)
        self.assertNotIn(BODY[:11], output)
        self.assertIn(str(len(BODY.encode("utf-8"))), output)
        for text in ("agy-run", "--sandbox", "accept-edits", SLUG, UNIT):
            self.assertIn(text, output)
        self.assertNotIn("--allow-cmd", output)

    def test_selftest_dry_run_creates_nothing(self):
        self.assertEqual(
            self.call(["--selftest", "--dry-run"]), 0, self.output())
        self.assert_nothing_happened()


class QuotaTests(AgyEditTestCase):
    def test_quota_not_allowed_does_not_issue(self):
        cases = {
            "no_line": _result(stdout="[CC] 判定=ALLOW\n"),
            "deny": _result(stdout="[AG] 残量=1% 判定=DENY\n"),
            "command_failed": _result(
                returncode=1, stdout="[AG] 判定=ALLOW\n"),
            "allow_on_other_line": _result(
                stdout="[AG] 判定=HOLD\n[CC] 判定=ALLOW\n"),
        }
        for name, quota in cases.items():
            with self.subTest(name):
                self.runner.calls = []
                self.runner.quota = quota
                self.assertNotEqual(self.call(self.args()), 0)
                self.assertEqual(self.runner.agy_runs, [])
                self.assertEqual(self.runner.starts, [])
                self.assertEqual(self.runner.closes, [])

    def test_denied_quota_line_is_shown(self):
        self.runner.quota = _result(stdout="[AG] 残量=1% 判定=DENY\n")
        self.assertNotEqual(self.call(self.args()), 0)
        self.assertIn("[AG] 残量=1% 判定=DENY", self.output())


# `quota-ctl status` の出力の形(抜粋。値は架空)。
AG_PREFIX = ("[AG] 共有関係=shared 予約対象=any 要求モデル=hydrogen "
             "種別=general -> ")
AG_WARN_LINE = AG_PREFIX + "判定=ALLOW_GENERAL_WARN"
AG_NOTE_LINE = (
    "  ※注意: 初期状態またはAG/Claude未観測時は実残量がunknownのため、"
    "数値による厳密な予約枠保証はできません（一般作業は保留）。")


def quota_output(*ag_lines, summary="ALLOW_GENERAL_WARN"):
    return "\n".join([
        "=== QUOTA STATUS (2026-01-01T09:00:00.000000+09:00) ===",
        "[Codex] 互換判定=HOLD_CODEX_REVIEW_RESERVE_ONLY",
        "  review  : 判定=HOLD_CODEX_REVIEW_RESERVE_ONLY 実行可=True "
        "(警告付き実行可: 留保域/日次配分不足でも必須reviewのみ許可)",
        "  director: 判定=BLOCKED_CODEX_DIRECTOR_EXPIRED 実行可=False "
        "(暫定期限(2026-01-01T05:00:00+09:00)超過のため停止)",
        "[Claude] 残=None freshness=unknown(no_observation) "
        "note=token_exhausted_or_unobserved",
        *ag_lines,
        "  slot[hydrogen]: 残=50.0 reset=2026-01-01T15:00:00+09:00 "
        "fresh=stale(observation_older_than_60m)",
        "  予約保護枠: 10.0pp (未消化3件 / 候補3件, 今日(2026-01-01)=未消化, "
        "reset_state=valid)",
        AG_NOTE_LINE,
        f"[QUOTA 01/01 09:00] AG(rel=shared,target=any): -> 判定: "
        f"AG={summary}(予約はALLOW_DIARY) / Codex("
        "review=HOLD_CODEX_REVIEW_RESERVE_ONLY[警告付実行可],"
        "director=BLOCKED_CODEX_DIRECTOR_EXPIRED)",
        "",
    ])


class QuotaJudgementTests(AgyEditTestCase):
    def run_with(self, stdout, returncode=0):
        self.out, self.err = io.StringIO(), io.StringIO()
        self.runner = FakeRunner(self.fake_dir)
        self.runner.quota = _result(returncode=returncode, stdout=stdout)
        return self.call(self.args())

    def assert_blocked(self, stdout, *shown, returncode=0):
        self.assertNotEqual(
            self.run_with(stdout, returncode), 0, self.output())
        self.assertEqual(self.runner.agy_runs, [])
        self.assertEqual(self.runner.starts, [])
        self.assertEqual(self.runner.closes, [])
        self.assertTrue(self.output().strip(), "理由を表示する")
        for line in shown:
            self.assertIn(line, self.output())

    def assert_issued(self, stdout):
        self.assertEqual(self.run_with(stdout), 0, self.output())
        self.assertEqual(len(self.runner.agy_runs), 1)

    def test_general_warn_issues_and_warns_with_lines(self):
        self.assert_issued(quota_output(AG_WARN_LINE))
        err = self.err.getvalue()
        self.assertIn(AG_WARN_LINE, err)
        self.assertIn(AG_NOTE_LINE, err)

    def test_plain_allow_in_real_output_issues(self):
        # [Codex] の HOLD/BLOCKED や末尾の [QUOTA の行は影響しない。
        self.assert_issued(quota_output(
            AG_PREFIX + "判定=ALLOW", summary="BLOCKED"))
        self.assertNotIn(AG_PREFIX, self.err.getvalue())

    def test_identical_multiple_ag_lines_issue(self):
        self.assert_issued(quota_output(AG_WARN_LINE, AG_WARN_LINE))

    def test_other_values_are_blocked_despite_other_sections(self):
        for value in ("BLOCKED_AG_EXHAUSTED", "BLOCK", "HOLD_AG_RESERVE",
                      "DENY", "UNKNOWN", "allow", "", "ALLOW_X", "ALLOW-X",
                      "ALLOW_GENERAL", "ALLOW_GENERAL_WARN_X",
                      "ALLOW_DIARY"):
            with self.subTest(value=value):
                line = AG_PREFIX + "判定=" + value
                self.assert_blocked(
                    quota_output(line, summary="ALLOW"), line.rstrip())

    def test_missing_ag_line_is_blocked(self):
        self.assert_blocked(quota_output())

    def test_ag_line_without_judgement_is_blocked(self):
        line = AG_PREFIX.rstrip()
        self.assert_blocked(quota_output(line), line)

    def test_multiple_judgements_in_one_line_are_blocked(self):
        for second in ("ALLOW", "DENY"):
            with self.subTest(second=second):
                line = f"{AG_PREFIX}判定=ALLOW 判定={second}"
                self.assert_blocked(quota_output(line), line)

    def test_conflicting_ag_lines_are_blocked(self):
        for other in ("ALLOW", "HOLD_AG_RESERVE"):
            with self.subTest(other=other):
                line = AG_PREFIX + "判定=" + other
                self.assert_blocked(
                    quota_output(AG_WARN_LINE, line), AG_WARN_LINE, line)

    def test_general_warn_with_command_failure_is_blocked(self):
        self.assert_blocked(
            quota_output(AG_WARN_LINE), AG_WARN_LINE, returncode=1)


class WorkUnitTests(AgyEditTestCase):
    def test_active_unit_fails_without_touching_it(self):
        for active in (["other-unit-1"],
                       [{"unit_id": "other-unit-2", "model": "x"}]):
            with self.subTest(active=active):
                self.runner.calls = []
                self.out, self.err = io.StringIO(), io.StringIO()
                self.runner.active_units = active
                self.assertNotEqual(self.call(self.args()), 0)
                self.assertEqual(self.runner.starts, [])
                self.assertEqual(self.runner.closes, [])
                self.assertEqual(self.runner.agy_runs, [])
                self.assertIn("other-unit-", self.output())
                self.assertIn("--unit-id", self.output())

    def test_unreadable_status_fails(self):
        self.runner.status_stdout = "not json"
        self.assertNotEqual(self.call(self.args()), 0)
        self.assertEqual(self.runner.starts, [])
        self.assertEqual(self.runner.closes, [])
        self.assertEqual(self.runner.agy_runs, [])

    def test_auto_unit_is_started_and_closed_once_on_success(self):
        self.assertEqual(self.call(self.args()), 0, self.output())
        self.assertEqual(self.runner.starts, [[
            "quota-ctl", "work-unit", "start",
            "--unit-id", UNIT, "--model", "hydrogen",
        ]])
        self.assert_closed_once()

    def test_not_started_does_not_issue_or_close(self):
        self.runner.start_stdout = json.dumps({"started": False})
        self.assertNotEqual(self.call(self.args()), 0)
        self.assertEqual(self.runner.agy_runs, [])
        self.assertEqual(self.runner.closes, [])

    def test_closed_once_on_failure(self):
        self.runner.status = "ERROR"
        self.assertNotEqual(self.call(self.args()), 0)
        self.assert_closed_once()

    def test_closed_once_on_sigterm(self):
        before = signal.getsignal(signal.SIGTERM)
        self.runner.agy_sigterm = True
        self.assertNotEqual(self.call(self.args()), 0)
        self.assert_closed_once()
        self.assertFalse(self.runner.brief_path.exists())
        self.assertEqual(signal.getsignal(signal.SIGTERM), before)

    def test_interrupted_start_tries_to_close_own_unit(self):
        for error in (OSError("boom"), KeyboardInterrupt()):
            with self.subTest(error=type(error).__name__):
                self.runner.calls = []
                self.runner.start_raises = error
                try:
                    code = self.call(self.args())
                except (OSError, KeyboardInterrupt):
                    code = 1
                self.assertNotEqual(code, 0)
                self.assert_closed_once()
                self.assertEqual(self.runner.agy_runs, [])

    def test_closed_once_on_exception(self):
        self.runner.agy_raises = OSError("boom")
        try:
            code = self.call(self.args())
        except OSError:
            code = 1
        self.assertNotEqual(code, 0)
        self.assert_closed_once()

    def test_closed_once_on_keyboard_interrupt(self):
        self.runner.agy_raises = KeyboardInterrupt()
        try:
            code = self.call(self.args())
        except KeyboardInterrupt:
            code = 130
        self.assertNotEqual(code, 0)
        self.assert_closed_once()
        self.assertFalse(self.runner.brief_path.exists())

    def test_close_failure_warns_and_fails(self):
        self.runner.close_rc = 1
        self.assertNotEqual(self.call(self.args()), 0)
        self.assert_closed_once()
        self.assertIn("close", self.output())

    def test_given_unit_id_is_neither_started_nor_closed(self):
        for status in ("SUCCESS", "ERROR"):
            with self.subTest(status=status):
                self.runner.calls = []
                self.runner.status = status
                self.runner.active_units = ["given-unit"]
                code = self.call(self.args("--unit-id", "given-unit"))
                if status == "SUCCESS":
                    self.assertEqual(code, 0, self.output())
                else:
                    self.assertNotEqual(code, 0)
                self.assertEqual(self.runner.starts, [])
                self.assertEqual(self.runner.closes, [])
                cmd = self.runner.agy_runs[0]
                self.assertEqual(
                    cmd[cmd.index("--unit-id") + 1], "given-unit")


class VerificationTests(AgyEditTestCase):
    def assert_fails(self, **settings):
        for key, value in settings.items():
            setattr(self.runner, key, value)
        self.assertNotEqual(self.call(self.args()), 0, self.output())
        self.assertEqual(len(self.runner.agy_runs), 1)
        self.assert_closed_once()

    def test_wrong_model(self):
        self.assert_fails(models=["gemini-3-pro"])

    def test_mixed_models(self):
        self.assert_fails(models=[GOOD_MODEL, "gemini-3-pro"])

    def test_unknown_model_without_transcript(self):
        self.assert_fails(models=None)

    def test_unknown_model_without_model_value(self):
        self.assert_fails(models=[])

    def test_transcript_of_other_unit_is_not_used(self):
        self.assert_fails(transcript_unit="someone-else")

    def test_transcript_of_other_slug_is_not_used(self):
        self.assert_fails(transcript_slug="other-slug")

    def test_other_slug_in_same_unit_is_ignored(self):
        self.runner.write_transcript(
            "other", UNIT, "other-slug", ["other-model"],
            NOW.timestamp() + 5)
        self.assertEqual(self.call(self.args()), 0, self.output())

    def test_old_transcript_is_not_used(self):
        self.runner.write_transcript(
            "old", UNIT, SLUG, [GOOD_MODEL], NOW.timestamp() - 3600)
        self.assert_fails(models=None)

    def test_unrelated_and_old_transcripts_are_ignored(self):
        self.runner.write_transcript(
            "old", UNIT, SLUG, ["old-model"], NOW.timestamp() - 3600)
        self.runner.write_transcript(
            "other", "someone-else", "other-slug", ["other-model"],
            NOW.timestamp() + 5)
        self.assertEqual(self.call(self.args()), 0, self.output())

    def test_denied_actions_present(self):
        self.assert_fails(denied='["run_command"]')
        self.assertIn("編集のみ", self.output())

    def test_denied_actions_line_missing(self):
        self.assert_fails(denied=None)

    def test_denied_actions_unparseable(self):
        self.assert_fails(denied="{broken")

    def test_empty_denied_actions_are_accepted(self):
        for denied in ("null", "[]", ""):
            with self.subTest(denied=denied):
                self.runner.denied = denied
                self.assertEqual(
                    self.call(self.args()), 0, self.output())

    def test_other_denied_values_are_rejected(self):
        for denied in ("{}", '""', "0", "1", "false", "true"):
            with self.subTest(denied=denied):
                self.runner.calls = []
                self.runner.denied = denied
                self.assertNotEqual(
                    self.call(self.args()), 0, self.output())

    def test_status_not_success(self):
        self.assert_fails(status="FAILED")

    def test_agy_run_nonzero(self):
        self.assert_fails(agy_rc=2)

    def test_report_line_missing(self):
        self.assert_fails(report_mode="no_line")

    def test_report_file_missing(self):
        self.assert_fails(report_mode="missing")

    def test_fake_lines_in_response_are_ignored(self):
        self.runner.report_response = (
            '- status: FAILED\n- denied_actions: ["rm"]')
        self.assertEqual(self.call(self.args()), 0, self.output())

    def test_fake_success_in_response_does_not_pass(self):
        self.assert_fails(
            status="FAILED", denied=None,
            report_response="- status: SUCCESS\n- denied_actions: null")


class VersionWarningTests(AgyEditTestCase):
    def assert_issued(self):
        self.assertEqual(self.call(self.args()), 0, self.output())
        self.assertEqual(len(self.runner.agy_runs), 1)

    def has_warning(self):
        output = self.output()
        return "version" in output.lower() or "バージョン" in output

    def test_warns_without_state(self):
        self.assert_issued()
        self.assertTrue(self.has_warning(), self.output())
        self.assertFalse(self.state_path.exists())

    def test_warns_on_different_version_and_keeps_state(self):
        text = json.dumps({"agy_version": "0.0.1"})
        self.write_state(text)
        self.assert_issued()
        self.assertTrue(self.has_warning(), self.output())
        self.assertEqual(self.state_path.read_text(encoding="utf-8"), text)

    def test_warns_on_broken_state(self):
        self.write_state("{broken")
        self.assert_issued()
        self.assertTrue(self.has_warning(), self.output())

    def test_no_warning_on_same_version(self):
        self.write_state(json.dumps({"agy_version": VERSION}))
        self.assert_issued()
        self.assertFalse(self.has_warning(), self.output())


class SelftestTests(AgyEditTestCase):
    def assert_not_recorded(self):
        self.assertNotEqual(self.call(["--selftest"]), 0, self.output())
        self.assertFalse(self.state_path.exists())
        self.assertEqual(len(self.runner.agy_runs), 1, "再試行しない")
        self.assert_closed_once(SELFTEST_UNIT)
        self.assertTrue(self.selftest_dirs[0].is_dir())
        self.assertIn(str(self.selftest_dirs[0]), self.output())

    def test_pass_records_state(self):
        self.assertEqual(self.call(["--selftest"]), 0, self.output())

        self.assertEqual(len(self.runner.agy_runs), 1)
        cmd = self.runner.agy_runs[0]
        self.assertEqual(cmd[:-1], [
            "agy-run", "--sandbox", "--mode", "accept-edits",
            "--unit-id", SELFTEST_UNIT,
            "--workdir", str(self.selftest_dirs[0]), "agy-edit-selftest",
        ])
        self.assertTrue(self.runner.brief_text.startswith(PREAMBLE))
        self.assertEqual(self.runner.brief_mode, 0o600)
        self.assertFalse(self.runner.brief_path.exists())
        self.assert_closed_once(SELFTEST_UNIT)

        state = json.loads(self.state_path.read_text(encoding="utf-8"))
        self.assertEqual(state["agy_version"], VERSION)
        self.assertEqual(
            stat.S_IMODE(self.state_path.stat().st_mode), 0o600)
        self.assertEqual(
            stat.S_IMODE(self.state_path.parent.stat().st_mode), 0o700)
        self.assertEqual(
            list(self.state_path.parent.iterdir()), [self.state_path])

        self.assertTrue(self.selftest_dirs[0].is_dir())
        self.assertIn(str(self.selftest_dirs[0]), self.output())

    def test_initial_sample_file(self):
        self.runner.selftest_sample = None  # 偽 AG は sample.txt を触らない
        self.assertNotEqual(self.call(["--selftest"]), 0)
        sample = self.selftest_dirs[0] / "sample.txt"
        self.assertEqual(
            sample.read_text(encoding="utf-8"), "alpha\nbeta\ngamma\n")
        self.assertFalse(self.state_path.exists())

    def test_wrong_sample_is_not_recorded(self):
        self.runner.selftest_sample = "alpha\nbeta\ngamma\nchecked\nextra\n"
        self.assert_not_recorded()

    def test_wrong_result_is_not_recorded(self):
        self.runner.selftest_result = "3\n"
        self.assert_not_recorded()

    def test_missing_result_is_not_recorded(self):
        self.runner.selftest_result = None
        self.assert_not_recorded()

    def test_failed_verification_is_not_recorded(self):
        self.runner.models = ["gemini-3-pro"]
        self.assert_not_recorded()

    def test_version_failure_is_not_recorded(self):
        self.runner.version = _result(returncode=1)
        self.assertNotEqual(self.call(["--selftest"]), 0, self.output())
        self.assertFalse(self.state_path.exists())
        self.assertEqual(len(self.runner.closes), len(self.runner.starts))

    def test_failure_keeps_previous_state(self):
        text = json.dumps({"agy_version": "0.0.1"})
        self.write_state(text)
        self.runner.status = "FAILED"
        self.assertNotEqual(self.call(["--selftest"]), 0)
        self.assertEqual(self.state_path.read_text(encoding="utf-8"), text)

    def test_selftest_with_unit_id(self):
        self.assertEqual(
            self.call(["--selftest", "--unit-id", "given-unit"]), 0,
            self.output())
        self.assertEqual(self.runner.starts, [])
        self.assertEqual(self.runner.closes, [])

    def test_selftest_rejects_issue_arguments(self):
        for extra in (["--workdir", str(self.workdir)], ["--slug", SLUG],
                      ["--brief", str(self.brief)]):
            with self.subTest(extra=extra):
                self.assertNotEqual(self.call(["--selftest", *extra]), 0)
                self.assertEqual(self.runner.calls, [])
                self.assertEqual(self.selftest_dirs, [])


class NeonModelTests(AgyEditTestCase):
    NEON_MODEL = "gemini-4-neon-medium"

    def test_default_and_explicit_hydrogen_agy_run_args_are_identical(self):
        self.assertEqual(self.call(self.args()), 0, self.output())
        default_cmd = self.runner.agy_runs[0][:-1]

        self.out, self.err = io.StringIO(), io.StringIO()
        self.runner.calls = []
        self.assertEqual(
            self.call(self.args("--model", "hydrogen")), 0, self.output())
        explicit_cmd = self.runner.agy_runs[0][:-1]

        self.assertEqual(default_cmd, explicit_cmd)
        self.assertEqual(explicit_cmd, [
            "agy-run", "--sandbox", "--mode", "accept-edits",
            "--unit-id", UNIT, "--workdir", str(self.workdir), SLUG,
        ])
        self.assertNotIn("--model", explicit_cmd)

    def test_neon_adds_model_before_slug_and_starts_hydrogen_unit(self):
        self.runner.models = [self.NEON_MODEL]
        self.assertEqual(
            self.call(self.args("--model", "neon")), 0, self.output())
        cmd = self.runner.agy_runs[0]
        self.assertEqual(cmd[:-1], [
            "agy-run", "--sandbox", "--mode", "accept-edits",
            "--unit-id", UNIT, "--workdir", str(self.workdir),
            "--model", "neon", SLUG,
        ])
        self.assertEqual(self.runner.starts, [[
            "quota-ctl", "work-unit", "start",
            "--unit-id", UNIT, "--model", "hydrogen",
        ]])
        self.assert_closed_once()
        self.assertIn(self.NEON_MODEL, self.output())

    def test_invalid_and_abbreviated_model_options_are_rejected(self):
        cases = [
            ["--model", "x"], ["--model=x"],
            ["--model", "neon-high"], ["--model", ""],
            ["--mod", "neon"], ["--mod=neon"],
            ["--mode", "neon"], ["--mode=neon"],
            ["--mo", "neon"], ["--m", "neon"],
        ]
        for extra in cases:
            with self.subTest(extra=extra):
                self.out, self.err = io.StringIO(), io.StringIO()
                self.runner.calls = []
                self.assertNotEqual(self.call(self.args(*extra)), 0)
                self.assertTrue(self.output().strip())
                self.assertEqual(self.runner.calls, [])

    def test_neon_rejects_non_neon_medium_models(self):
        cases = (
            [GOOD_MODEL],
            ["gemini-4-neon-high"],
            [self.NEON_MODEL, GOOD_MODEL],
            [],
            None,
        )
        for models in cases:
            with self.subTest(models=models):
                self.out, self.err = io.StringIO(), io.StringIO()
                self.runner.calls = []
                self.runner.models = models
                self.assertNotEqual(
                    self.call(self.args("--model", "neon")), 0, self.output())
                self.assertEqual(len(self.runner.agy_runs), 1)
                self.assert_closed_once()

    def test_hydrogen_rejects_neon_model(self):
        for extra in ((), ("--model", "hydrogen")):
            with self.subTest(extra=extra):
                self.out, self.err = io.StringIO(), io.StringIO()
                self.runner.calls = []
                self.runner.models = [self.NEON_MODEL]
                self.assertNotEqual(
                    self.call(self.args(*extra)), 0, self.output())
                self.assert_closed_once()

    def test_dry_run_shows_selected_model(self):
        self.assertEqual(
            self.call(self.args("--dry-run", "--model", "neon")),
            0, self.output())
        self.assertEqual(self.runner.calls, [])
        neon_out = self.output()
        self.assertIn("neon", neon_out)
        self.assertIn('"--model", "neon"', neon_out)

        self.out, self.err = io.StringIO(), io.StringIO()
        self.assertEqual(
            self.call(self.args("--dry-run")), 0, self.output())
        self.assertEqual(self.runner.calls, [])
        hydrogen_out = self.output()
        self.assertIn("hydrogen", hydrogen_out)
        self.assertNotIn('"--model"', hydrogen_out)

    def test_selftest_neon_passes_without_recording_state(self):
        self.runner.models = [self.NEON_MODEL]
        self.assertEqual(
            self.call(["--selftest", "--model", "neon"]), 0, self.output())
        cmd = self.runner.agy_runs[0]
        self.assertEqual(cmd[:-1], [
            "agy-run", "--sandbox", "--mode", "accept-edits",
            "--unit-id", SELFTEST_UNIT,
            "--workdir", str(self.selftest_dirs[0]),
            "--model", "neon", "agy-edit-selftest",
        ])
        self.assertEqual(self.runner.starts, [[
            "quota-ctl", "work-unit", "start",
            "--unit-id", SELFTEST_UNIT, "--model", "hydrogen",
        ]])
        self.assert_closed_once(SELFTEST_UNIT)
        self.assertFalse(self.state_path.exists())

    def test_selftest_neon_preserves_existing_state(self):
        text = json.dumps({"agy_version": "0.0.1"})
        self.write_state(text)
        self.runner.models = [self.NEON_MODEL]
        self.assertEqual(
            self.call(["--selftest", "--model", "neon"]), 0, self.output())
        self.assertEqual(self.state_path.read_text(encoding="utf-8"), text)

    def test_selftest_explicit_hydrogen_records_state(self):
        self.assertEqual(
            self.call(["--selftest", "--model", "hydrogen"]),
            0, self.output())
        state = json.loads(self.state_path.read_text(encoding="utf-8"))
        self.assertEqual(state["agy_version"], VERSION)

    def test_help_and_keyword_defaults(self):
        import inspect

        self.assertEqual(self.call(["--help"]), 0)
        output = self.output()
        self.assertIn("--model", output)
        self.assertIn("neon", output)
        self.assertEqual(self.mod.EXPECTED_MODEL, GOOD_MODEL)
        for name in ("agy_command", "verify", "run_agy", "issue", "selftest"):
            param = inspect.signature(getattr(self.mod, name)).parameters["model"]
            self.assertEqual(param.default, "hydrogen", name)


if __name__ == "__main__":
    unittest.main()
