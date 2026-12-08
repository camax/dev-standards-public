#!/usr/bin/env python3
"""AG(Gemini 4 Hydrogen / Neon)を「編集のみ・コマンドなし」で発行する。

quota の確認、作業単位の開始と終了、agy-run の呼び出し、結果の検証を行う。
"""

import argparse
import json
import os
import re
import signal
import subprocess
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

PREAMBLE = (
    "シェルコマンドは一切実行しない。ファイルの読み取り・編集・作成は、"
    "組み込みのファイル操作だけで行う。作業が終わったら、編集・作成した"
    "ファイルの一覧を返す。"
)
EXPECTED_MODEL = "gemini-4-hydrogen-medium"
EXPECTED_MODELS = {
    "hydrogen": EXPECTED_MODEL,
    "neon": "gemini-4-neon-medium",
}
FORBIDDEN = ("--allow-cmd", "--mode", "--sandbox",
             "--dangerously-skip-permissions")
SELFTEST_SLUG = "agy-edit-selftest"
SELFTEST_BRIEF = (
    "sample.txt の末尾に、4行目として checked を追記する。\n"
    "result.txt に、追記後の sample.txt の行数を数字だけで書く。\n"
)
SELFTEST_SAMPLE = ["alpha", "beta", "gamma"]
META_RE = re.compile(r"<!--\s*WORK_UNIT_META:\s*(\{.*?\})\s*-->", re.DOTALL)
STOP_GRACE_SECONDS = 10
# SIGHUP も扱う: 子は別セッションなので、端末が閉じても届かない。
STOP_SIGNALS = (signal.SIGTERM, signal.SIGHUP)
# 停止を確認できていない子。例外は別の中断に置き換わりうるので、ここで持つ。
UNCONFIRMED = set()


class Failure(Exception):
    """理由を表示して非ゼロで終わる。"""


class Terminated(BaseException):
    """SIGTERM / SIGHUP を受けた。"""


class ProcessesRemain(BaseException):
    """中断したが、子のプロセスグループの終了を確認できない。"""


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise Failure(f"引数エラー: {message}")


def say(stream, text):
    stream.write(text + "\n")


def build_parser():
    parser = Parser(prog="agy_edit.py", allow_abbrev=False, add_help=False,
                    description="AG(既定 Hydrogen / --model neon で Neon)を"
                                "「編集のみ・コマンドなし」で発行する。")
    parser.add_argument("--workdir", help="作業ディレクトリ(絶対パス)")
    parser.add_argument("--slug", help="英数字・ハイフン・下線。日付で終わらない")
    parser.add_argument("--brief", help="指示書の本文ファイル")
    parser.add_argument("--unit-id", help="既存の作業単位 id(開始も終了もしない)")
    parser.add_argument("--model", choices=("hydrogen", "neon"),
                        default="hydrogen",
                        help="使うモデル(hydrogen / neon、既定: hydrogen)")
    parser.add_argument("--dry-run", action="store_true",
                        help="予定を表示するだけ")
    parser.add_argument("--selftest", action="store_true",
                        help="固定の指示書で動作確認する")
    parser.add_argument("-h", "--help", action="store_true", help="この説明")
    return parser


def reject_forbidden(argv):
    for token in argv:
        name = token.split("=", 1)[0]
        if len(name) > 2 and name.startswith("--") and any(
                flag.startswith(name) for flag in FORBIDDEN):
            raise Failure(
                f"{name} は受け付けません。このスクリプトは編集のみ・"
                "コマンドなしの固定設定で発行します。")


def check_arguments(args):
    if args.unit_id is not None and not args.unit_id.strip():
        raise Failure("--unit-id が空です。")
    given = (args.workdir, args.slug, args.brief)
    if args.selftest:
        if any(value is not None for value in given):
            raise Failure(
                "--selftest は --workdir/--slug/--brief と併用できません。")
        return
    if any(value is None for value in given):
        raise Failure("--workdir、--slug、--brief は必須です。")
    if not os.path.isabs(args.workdir) or not os.path.isdir(args.workdir):
        raise Failure("--workdir は存在するディレクトリの絶対パスにしてください。")
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]*", args.slug):
        raise Failure("--slug は英数字で始め、英数字・ハイフン・下線だけにしてください。")
    if re.search(r"(\d{8}|\d{4}-\d{2}-\d{2})$", args.slug):
        raise Failure("--slug の末尾を日付にしないでください。")


def read_brief(path):
    try:
        return Path(path).read_bytes().decode("utf-8")
    except (OSError, UnicodeDecodeError):
        raise Failure("--brief を UTF-8 のファイルとして読めません。") from None


def agy_command(unit, workdir, slug, brief_path, model="hydrogen"):
    cmd = ["agy-run", "--sandbox", "--mode", "accept-edits",
           "--unit-id", unit, "--workdir", workdir]
    if model == "neon":
        cmd.extend(["--model", "neon"])
    cmd.extend([slug, brief_path])
    return cmd


def new_unit_id(slug, deps):
    return f"agy-edit-{slug}-{deps.now():%Y%m%d%H%M%S}"


def show_sizes(body, combined, deps):
    say(deps.out, f"本文: {len(body.encode('utf-8'))} バイト / "
                  f"結合後: {len(combined.encode('utf-8'))} バイト")


def dry_run(args, deps):
    if args.selftest:
        slug, body = SELFTEST_SLUG, SELFTEST_BRIEF
        workdir = "<selftest の作業ディレクトリ>"
    else:
        slug, body = args.slug, read_brief(args.brief)
        workdir = args.workdir
    unit = args.unit_id or new_unit_id(slug, deps)
    say(deps.out, "dry-run: 何も実行せず、何も書きません。")
    say(deps.out, f"モデル: {args.model}")
    say(deps.out, f"前置き: {PREAMBLE}")
    show_sizes(body, PREAMBLE + "\n\n" + body, deps)
    say(deps.out, f"本文の先頭: {body[:10]!r}")
    say(deps.out, "agy-run の引数: " + json.dumps(
        agy_command(unit, workdir, slug, "<一時ファイル>", model=args.model),
        ensure_ascii=False))
    if args.unit_id:
        say(deps.out, f"作業単位: {unit} を使う(開始も終了もしない)")
    else:
        say(deps.out, f"作業単位: {unit} を開始し、終了時に閉じる予定")
    return 0


def check_quota(deps):
    result = deps.run(["quota-ctl", "status"])
    lines = [line for line in result.stdout.splitlines()
             if line.startswith("[AG]")]
    # 全ての [AG] 行が「判定=」を1つだけ持ち、同じ通過値であること。
    values = [re.findall(r"判定=(\S*)", line) for line in lines]
    allowed = any(values == [[value]] * len(lines)
                  for value in ("ALLOW", "ALLOW_GENERAL_WARN"))
    if result.returncode != 0 or not lines or not allowed:
        shown = "\n".join(lines) or "([AG] の行がありません)"
        raise Failure(
            f"quota の確認で発行を中止しました(終了コード "
            f"{result.returncode})。\n{shown}")
    if values[0] == ["ALLOW_GENERAL_WARN"]:
        notes = [line for line in result.stdout.splitlines()
                 if "一般作業は保留" in line]
        for line in lines + notes:
            say(deps.err, line)


def check_no_active_unit(deps):
    result = deps.run(["quota-ctl", "work-unit", "status"])
    try:
        active = json.loads(result.stdout)["active_units"]
    except (ValueError, KeyError, TypeError):
        active = None
    if result.returncode != 0 or not isinstance(active, list):
        raise Failure("quota-ctl work-unit status を読めません。")
    if active:
        listed = "\n".join(
            "  " + (u if isinstance(u, str)
                    else json.dumps(u, ensure_ascii=False))
            for u in active)
        raise Failure(
            "active な作業単位があるため、触らずに中止します。使う場合は "
            f"--unit-id で指定してください。\n{listed}")


def close_unit(unit, deps):
    try:
        result = deps.run(
            ["quota-ctl", "work-unit", "close", "--unit-id", unit])
        if result.returncode == 0:
            return True
    except Exception:
        pass
    say(deps.err, f"警告: 作業単位 {unit} の close に失敗しました。")
    return False


def agy_version(deps):
    try:
        result = deps.run(["agy", "--version"])
    except OSError:
        return None
    if result.returncode != 0:
        return None
    return result.stdout.strip() or None


def state_path(deps):
    return deps.home / ".local" / "share" / "agy-edit" / "state.json"


def warn_version(current, deps):
    try:
        recorded = json.loads(
            state_path(deps).read_text(encoding="utf-8"))["agy_version"]
    except (OSError, ValueError, KeyError, TypeError):
        recorded = None
    if current is None or recorded != current:
        say(deps.err,
            f"警告: agy のバージョン(現在: {current or '取得不可'}、"
            f"selftest 成功時: {recorded or '記録なし'})が未確認です。"
            "--selftest を実行してください。")


def record_state(version, deps):
    path = state_path(deps)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(path.parent, 0o700)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".state-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            os.fchmod(f.fileno(), 0o600)
            json.dump({"agy_version": version,
                       "recorded_at": deps.now().isoformat()}, f)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def find_models(unit, slug, since, deps):
    """今回の発行の transcript に現れる model の値を集める。"""
    models = set()
    for path in deps.transcript_root.rglob("transcript.jsonl"):
        try:
            if path.stat().st_mtime < since:
                continue
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        rows = []
        for line in text.split("\n"):
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if isinstance(row, dict):
                rows.append(row)
        # META は1行目だけを見る(後続行の引用を拾わない)。
        content = rows[0].get("content") if rows else None
        match = META_RE.search(content) if isinstance(content, str) else None
        if not match:
            continue
        try:
            meta = json.loads(match.group(1))
        except ValueError:
            continue
        if (meta.get("unit_id") != unit
                or meta.get("exec_id") != f"e-{slug}"):
            continue
        models.update(str(row["model"]) for row in rows if row.get("model"))
    return sorted(models)


def read_report(stdout):
    """レポートの "## response" より前の行を返す。"""
    paths = set(re.findall(r"(?m)^report: (/.*?)\s*$", stdout))
    if len(paths) != 1:
        return None
    try:
        text = Path(paths.pop()).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None
    head = []
    for line in text.split("\n"):
        if line.rstrip() == "## response":
            break
        head.append(line.rstrip())
    return head


def report_field(head, key):
    """1回だけ現れる "- key: value" の値。それ以外は None。"""
    prefix = f"- {key}:"
    values = [line[len(prefix):].strip()
              for line in head if line.startswith(prefix)]
    return values[0] if len(values) == 1 else None


def verify(result, unit, slug, since, deps, model="hydrogen"):
    problems = []
    if result.returncode != 0:
        problems.append(f"agy-run が終了コード {result.returncode} で失敗しました。")

    expected_model = EXPECTED_MODELS[model]
    models = find_models(unit, slug, since, deps)
    if not models:
        problems.append("model が不明です(該当する transcript がありません)。")
    elif models != [expected_model]:
        problems.append(f"{expected_model} 以外の model が使われました。")

    head = read_report(result.stdout)
    if head is None:
        problems.append("report がないか、読めません。")
        head = []
    status = report_field(head, "status")
    denied = report_field(head, "denied_actions")
    if status != "SUCCESS":
        problems.append("status が SUCCESS ではありません。")

    if denied is None:
        problems.append("denied_actions の行がないか、解釈できません。")
    elif denied:
        try:
            value = json.loads(denied)
        except ValueError:
            problems.append("denied_actions を解釈できません。")
        else:
            if value is not None and value != []:
                problems.append(
                    "AG がコマンド実行を試みて拒否された。"
                    "指示書を『編集のみ』に直すこと")

    say(deps.out, f"model: {', '.join(models) or '不明'}")
    say(deps.out, f"status: {status}")
    say(deps.out, f"finished_reason: {report_field(head, 'finished_reason')}")
    say(deps.out, f"denied_actions: {denied}")
    say(deps.out,
        f"所要時間(秒): {report_field(head, 'duration_seconds')}")
    for problem in problems:
        say(deps.err, f"失敗: {problem}")
    return 1 if problems else 0


def run_agy(unit, workdir, slug, body, deps, model="hydrogen"):
    combined = PREAMBLE + "\n\n" + body
    fd, brief = tempfile.mkstemp(
        dir=deps.tmpdir, prefix="agy-edit-", suffix=".md")
    try:
        with os.fdopen(fd, "wb") as f:
            os.fchmod(f.fileno(), 0o600)
            f.write(combined.encode("utf-8"))
        show_sizes(body, combined, deps)
        since = deps.now().timestamp()
        result = deps.run(
            agy_command(unit, workdir, slug, brief, model=model))
        deps.out.write(result.stdout)
        deps.err.write(result.stderr)
        return verify(result, unit, slug, since, deps, model=model)
    finally:
        os.unlink(brief)


def remain_warning(unit):
    return (f"作業単位 {unit} は閉じていません。AG が動いている可能性があります。"
            "停止を確認してから "
            f"`quota-ctl work-unit close --unit-id {unit}` を実行してください")


def ignore_interrupts():
    return {s: signal.signal(s, signal.SIG_IGN)
            for s in (signal.SIGINT, *STOP_SIGNALS)}


def restore_signals(previous):
    for signum, handler in previous.items():
        signal.signal(signum, handler)


def issue(unit_id, workdir, slug, body, deps, model="hydrogen"):
    """quota 確認から作業単位の終了まで。(終了コード, agy の版) を返す。"""
    UNCONFIRMED.clear()
    check_quota(deps)
    if unit_id is None:
        check_no_active_unit(deps)
    version = agy_version(deps)
    warn_version(version, deps)

    unit = unit_id if unit_id is not None else new_unit_id(slug, deps)
    # start の途中の例外・中断は成否不明なので、先に close 対象にする。
    owned = unit_id is None
    closed_ok = True
    code = 1
    try:
        if owned:
            started = deps.run(["quota-ctl", "work-unit", "start",
                                "--unit-id", unit, "--model", "hydrogen"])
            try:
                ok = json.loads(started.stdout)["started"] is True
            except (ValueError, KeyError, TypeError):
                ok = False
            if not ok:
                owned = False
                raise Failure(f"作業単位 {unit} を開始できませんでした。")
        code = run_agy(unit, workdir, slug, body, deps, model=model)
    except ProcessesRemain:
        UNCONFIRMED.add(object())  # 差し込まれた run が送出した場合も含める。
    finally:
        if UNCONFIRMED:
            # 動き続けている可能性があるので、close しない。
            say(deps.err, remain_warning(unit))
        elif owned:
            # close の実行中は、追加の中断を受け付けない。
            previous = ignore_interrupts()
            try:
                closed_ok = close_unit(unit, deps)
            finally:
                restore_signals(previous)
    return (code if closed_ok else 1), version


def selftest(unit_id, deps, model="hydrogen"):
    workdir = deps.mkdtemp()
    say(deps.out, f"selftest の作業ディレクトリ(削除しません): {workdir}")
    sample = Path(workdir) / "sample.txt"
    sample.write_text(
        "".join(line + "\n" for line in SELFTEST_SAMPLE), encoding="utf-8")
    code, version = issue(
        unit_id, workdir, SELFTEST_SLUG, SELFTEST_BRIEF, deps, model=model)
    if code != 0:
        raise Failure("selftest 不合格: 発行または検証に失敗しました。")
    try:
        lines = sample.read_text(encoding="utf-8").splitlines()
        count = (Path(workdir) / "result.txt").read_text(
            encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError):
        raise Failure("selftest 不合格: 結果のファイルを読めません。") from None
    if lines != SELFTEST_SAMPLE + ["checked"]:
        raise Failure("selftest 不合格: sample.txt が期待の4行ではありません。")
    if not count or count[0].strip() != "4":
        raise Failure("selftest 不合格: result.txt の1行目が 4 ではありません。")
    if version is None:
        raise Failure("selftest 不合格: agy --version を取得できません。")
    if model == "hydrogen":
        record_state(version, deps)
    say(deps.out, "selftest 合格。")
    return 0


def raise_terminated(signum, frame):
    # 2回目以降のシグナルで後始末が中断されないようにする。
    for s in STOP_SIGNALS:
        signal.signal(s, signal.SIG_IGN)
    raise Terminated()


def main(argv, deps):
    try:
        reject_forbidden(argv)
        parser = build_parser()
        args = parser.parse_args(argv)
        if args.help:
            deps.out.write(parser.format_help())
            return 0
        check_arguments(args)
        if args.dry_run:
            return dry_run(args, deps)

        # nohup などで無視されている SIGHUP は、そのままにする。
        previous = {
            s: signal.signal(s, raise_terminated) for s in STOP_SIGNALS
            if s == signal.SIGTERM or signal.getsignal(s) != signal.SIG_IGN}
        try:
            if args.selftest:
                return selftest(args.unit_id, deps, model=args.model)
            body = read_brief(args.brief)
            code, _ = issue(
                args.unit_id, args.workdir, args.slug, body, deps,
                model=args.model)
            return code
        finally:
            restore_signals(previous)
    except ProcessesRemain:
        say(deps.err, "警告: 中断しましたが、プロセスが残っている可能性があります。")
        return 1
    except Failure as e:
        say(deps.err, str(e))
        return 1
    except KeyboardInterrupt:
        say(deps.err, "中断しました。")
        return 130
    except Terminated:
        say(deps.err, "終了シグナルを受けて中断しました。")
        return 143
    except Exception as e:
        say(deps.err, f"エラー: {type(e).__name__}")
        return 1


def group_gone(proc):
    # poll は先頭プロセスの回収も兼ねる(回収しないとグループが残って見える)。
    if proc.poll() is None:
        return False  # 終了コードが取れない間は、停止済みとしない。
    try:
        os.killpg(proc.pid, 0)
    except ProcessLookupError:
        return True
    except PermissionError:
        return False
    return False


def stop_group(proc):
    """グループに終了を通知する(kill はしない)。消えたと確認できたら True。"""
    try:
        os.killpg(proc.pid, signal.SIGTERM)
    except (ProcessLookupError, PermissionError):
        pass  # 成否は下の確認で判定する。
    deadline = time.monotonic() + STOP_GRACE_SECONDS
    while True:
        if group_gone(proc):
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.05)


def run_command(cmd):
    """別のプロセスグループで実行する。

    中断や正常終了の後に停止を確認できなければ ProcessesRemain にする。
    """
    proc = None
    token = object()
    UNCONFIRMED.add(token)
    try:
        proc = subprocess.Popen(
            cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            encoding="utf-8", errors="replace", start_new_session=True)
        stdout, stderr = proc.communicate()
    except BaseException as error:
        if proc is None:
            if isinstance(error, OSError):
                UNCONFIRMED.discard(token)
                raise  # 起動できなかった。
            raise ProcessesRemain() from None  # 生成されたか不明。
        try:
            previous = ignore_interrupts()
            try:
                stopped = stop_group(proc)
            finally:
                restore_signals(previous)
            for pipe in (proc.stdout, proc.stderr):
                pipe.close()
        except BaseException:
            raise ProcessesRemain() from None
        if not stopped:
            raise ProcessesRemain() from None
        UNCONFIRMED.discard(token)
        raise
    try:
        gone = group_gone(proc)
    except BaseException:
        raise ProcessesRemain() from None
    if not gone:
        raise ProcessesRemain()
    UNCONFIRMED.discard(token)
    return subprocess.CompletedProcess(cmd, proc.returncode, stdout, stderr)


def production_deps():
    home = Path.home()
    return SimpleNamespace(
        run=run_command,
        now=datetime.now,
        home=home,
        transcript_root=home / ".gemini" / "antigravity-cli" / "brain",
        # None なら mkstemp の時点で決まる(決定の処理がファイルを作るため)。
        tmpdir=None,
        mkdtemp=lambda: tempfile.mkdtemp(prefix="agy-edit-selftest-"),
        out=sys.stdout,
        err=sys.stderr,
    )


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:], production_deps()))
