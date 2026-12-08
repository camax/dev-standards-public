#!/usr/bin/env python3
"""
multi_perspective_review.py

Codex CLI (OpenAI), Claude Code CLI (Anthropic) を並行呼び出しし、
Antigravity (Google Gemini) の共有キュー運用とあわせて同一のレビュー依頼文に対する生回答を収集・記録するツール。

[2026-10-19 ADD] 他プロジェクトからの呼び出し例（Python 3.9以上、標準ライブラリのみ）:
    python3 /path/to/dev-standards/scripts/multi_perspective_review.py \
        -p "この変更をレビューしてください" -t ./src -o ./review.md
    python3 /path/to/dev-standards/scripts/multi_perspective_review.py \
        -f ./review-request.txt --timeout 120 --dry-run

[2026-11-17 MOD] 旧 agy / hydrogen の外部自動呼び出しは廃止。
実行先は呼び出し元の作業ディレクトリ。codex / claude の導入・認証が必要。
Gemini (Antigravity) レビューは共有キュー（gemini-brief / gemini-next / gemini-done）でユーザーが手動実行する。
--dry-run はCLIを呼び出さず、コマンド構成を確認する。stdinからの依頼文入力にも対応。

【原則】
- 各社の回答は生のまま個別に記録する。要約・統合・多数決判定は一切行わない。
- 統合判断は常に人間/アーキテクトが行う。
注: gemini-brief / gemini-next / gemini-done は作者の手元の補助コマンドで、このリポジトリには含まれない。
"""

import argparse
import concurrent.futures
from datetime import datetime
import os
from pathlib import Path
import re
import subprocess
import sys
import time
from typing import Dict, Any, Optional, Tuple


def check_evidence(text: str) -> Dict[str, Any]:
    """
    回答テキスト内に具体的な根拠（ファイル名・拡張子・行番号等）が含まれているかを機械的に検出する。
    ※ 多数決や自動判定・合否判定ではなく、客観的な言及有無の検出のみを行う。
    """
    if not text:
        return {"has_file_ref": False, "has_line_ref": False, "sample_files": [], "sample_lines": []}

    # ファイル参照パターン (例: script.py, path/to/file.ts, L10:20 等)
    file_pattern = re.compile(
        r'\b(?:[\w\-./]+\.(?:py|ts|js|jsx|tsx|go|rs|rb|java|c|cpp|h|md|json|toml|yaml|yml|sh|env|sql))\b',
        re.IGNORECASE
    )
    # 行番号パターン (例: L10, L10-20, line 42, 15行目, 15行 など)
    line_pattern = re.compile(
        r'(?:L\d+(?:-L?\d+)?|line\s*\d+(?:-\d+)?|\b\d+\s*行(?:目)?|\b\d+:\d+\b)',
        re.IGNORECASE
    )

    found_files = list(dict.fromkeys(file_pattern.findall(text)))[:5]
    found_lines = list(dict.fromkeys(line_pattern.findall(text)))[:5]

    return {
        "has_file_ref": len(found_files) > 0,
        "has_line_ref": len(found_lines) > 0,
        "sample_files": found_files,
        "sample_lines": found_lines,
    }


# [2026-11-17 ADD] 廃止された外部自動呼び出しCLIの実行ブロック定義
FORBIDDEN_CLI_NAMES = frozenset({"agy", "hydrogen"})


# [2026-11-17 ADD] 共有キュー手動運用に伴う Antigravity (Gemini) 未取得状態の明示レコード生成
def build_manual_antigravity_result(deprecated_model: Optional[str] = None) -> Dict[str, Any]:
    """
    Antigravity (Gemini) の外部CLI自動呼び出し廃止に伴い、共有キューでの手動実行待ち（未取得）状態を返す。
    未取得の回答を成功（success）・全回答収集完了・レビュー合格として扱わない。
    """
    notes = [
        "[未取得: Antigravity (Gemini) の外部CLI自動呼び出しは廃止されました]",
        "Geminiレビューは共有キュー運用（gemini-brief で指示書を作成し、ユーザーが手動で Antigravity 窓にて gemini-next / gemini-done を実行）で別途取得してください。",
        "※ 現時点で Gemini 回答は未提出のため、全回答収集完了・レビュー合格ではありません。",
    ]
    if deprecated_model is not None:
        notes.append(
            f"※ 指定された廃止オプション --gemini-model ({deprecated_model}) は外部自動呼び出し廃止のため無視されました。"
        )
    return {
        "name": "Antigravity",
        "cmd": "",
        "returncode": -1,
        "stdout": "",
        "stderr": "",
        "output": "\n".join(notes),
        "duration_sec": 0.0,
        "status": "manual_queue_pending (未取得: 共有キュー手動実行待ち)",
        "error": None,
        "evidence_check": check_evidence(""),
    }


def run_command(
    name: str,
    cmd: list[str],
    timeout: int,
    env: Optional[Dict[str, str]] = None
) -> Dict[str, Any]:
    """
    単一のCLIコマンドを実行し、生出力・実行時間・終了コード・成否を記録する。
    """
    start_time = time.time()
    result = {
        "name": name,
        "cmd": " ".join(f'"{c}"' if " " in c else c for c in cmd),
        "returncode": -1,
        "stdout": "",
        "stderr": "",
        "output": "",
        "duration_sec": 0.0,
        "status": "pending",
        "error": None,
    }

    # [2026-11-17 ADD] 廃止CLI（agy / hydrogen）の外部自動呼び出しを機械的に拒否
    exe_name = Path(cmd[0]).name.lower() if cmd else ""
    if exe_name in FORBIDDEN_CLI_NAMES:
        result["status"] = f"blocked (retired CLI: {exe_name})"
        result["error"] = "ForbiddenCLIError"
        result["output"] = (
            f"[BLOCKED] '{exe_name}' の外部自動呼び出しは廃止されました。"
            "Geminiレビューは共有キュー（gemini-brief / gemini-next / gemini-done）経由で手動実行してください。"
        )
        result["evidence_check"] = check_evidence("")
        return result

    try:
        proc = subprocess.run(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=timeout,
            env=env or os.environ.copy()
        )
        duration = time.time() - start_time
        result["duration_sec"] = round(duration, 2)
        result["returncode"] = proc.returncode
        result["stdout"] = proc.stdout or ""
        result["stderr"] = proc.stderr or ""
        # 生出力として stdout と stderr を両方残す
        combined = proc.stdout or ""
        if proc.stderr:
            if combined:
                combined += "\n\n[STDERR]\n" + proc.stderr
            else:
                combined = proc.stderr
        result["output"] = combined.strip()
        result["status"] = "success" if proc.returncode == 0 else f"failed (code {proc.returncode})"

    except subprocess.TimeoutExpired as e:
        duration = time.time() - start_time
        result["duration_sec"] = round(duration, 2)
        result["status"] = f"timeout (exceeded {timeout}s)"
        stdout_part = e.stdout.decode('utf-8', errors='replace') if isinstance(e.stdout, bytes) else (e.stdout or "")
        stderr_part = e.stderr.decode('utf-8', errors='replace') if isinstance(e.stderr, bytes) else (e.stderr or "")
        result["output"] = f"[TIMEOUT after {timeout}s]\nPartial stdout:\n{stdout_part}\nPartial stderr:\n{stderr_part}".strip()
        result["error"] = "TimeoutExpired"

    except Exception as e:
        duration = time.time() - start_time
        result["duration_sec"] = round(duration, 2)
        result["status"] = f"error: {type(e).__name__}"
        result["output"] = f"[ERROR]\n{str(e)}"
        result["error"] = str(e)

    # 根拠チェック
    result["evidence_check"] = check_evidence(result["output"])
    return result


def build_review_markdown(
    prompt: str,
    codex_res: Dict[str, Any],
    claude_res: Dict[str, Any],
    antigravity_res: Dict[str, Any],
    target_info: Optional[str] = None
) -> str:
    """
    指定されたフォーマットでMarkdownを生成する。
    ※ 統合・要約・多数決判定は行わず、生出力をそのまま並べる。
    """
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    # 根拠言及の要約文字列作成
    def format_evidence(ev: Dict[str, Any]) -> str:
        parts = []
        if ev.get("has_file_ref"):
            parts.append(f"ファイル参照あり ({', '.join(ev['sample_files'][:3])})")
        else:
            parts.append("ファイル参照なし")
        if ev.get("has_line_ref"):
            parts.append(f"行番号参照あり ({', '.join(ev['sample_lines'][:3])})")
        else:
            parts.append("行番号参照なし")
        return "; ".join(parts)

    lines = [
        "## レビュー依頼文",
        prompt.strip(),
        "",
    ]

    if target_info:
        lines.extend([
            "### 対象情報",
            target_info.strip(),
            "",
        ])

    # [2026-11-17 MOD] Gemini回答が未取得の場合は全回答収集完了ではない旨を明記
    ag_is_success = antigravity_res.get("status") == "success"
    note_line = (
        "> 統合・要約・多数決は一切行っていません。上記3社の生回答をもとに、人間/アーキテクトが統合判断を行ってください。"
        if ag_is_success
        else "> 統合・要約・多数決は一切行っていません。Antigravity（Gemini）回答は未取得（共有キュー gemini-brief / gemini-next / gemini-done による手動提出待ち）のため、全回答収集完了・レビュー合格ではありません。上記回答と手動収集したGemini回答をもとに、人間/アーキテクトが統合判断を行ってください。"
    )

    lines.extend([
        "## Codex（gpt-6.1-sol）の回答",
        codex_res["output"] if codex_res["output"] else "(出力なし)",
        "",
        "## Claude Code（Opus/Sonnet）の回答",
        claude_res["output"] if claude_res["output"] else "(出力なし)",
        "",
        "## Antigravity（Gemini）の回答",
        antigravity_res["output"] if antigravity_res["output"] else "(出力なし)",
        "",
        "## 実行メタデータ",
        f"- 実行日時: {now_str}",
        f"- Codex: {codex_res['status']} ({codex_res['duration_sec']}s) | 根拠言及: {format_evidence(codex_res.get('evidence_check', {}))}",
        f"- Claude Code: {claude_res['status']} ({claude_res['duration_sec']}s) | 根拠言及: {format_evidence(claude_res.get('evidence_check', {}))}",
        f"- Antigravity: {antigravity_res['status']} ({antigravity_res['duration_sec']}s) | 根拠言及: {format_evidence(antigravity_res.get('evidence_check', {}))}",
        "",
        "> [!NOTE]",
        note_line,
        ""
    ])

    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(
        description="Codex (OpenAI), Claude Code (Anthropic) を並行呼び出しし、Antigravity (Gemini・共有キュー手動運用) とあわせて同一依頼文に対する生回答を収集する。"
    )
    parser.add_argument(
        "prompt_pos",
        nargs="?",
        help="レビュー依頼文（位置引数）"
    )
    parser.add_argument(
        "-p", "--prompt",
        dest="prompt_opt",
        help="レビュー依頼文（オプション指定）"
    )
    parser.add_argument(
        "-f", "--prompt-file",
        help="レビュー依頼文が記載されたファイルのパス"
    )
    parser.add_argument(
        "-t", "--target",
        help="レビュー対象ファイルまたはディレクトリのパス"
    )
    parser.add_argument(
        "-o", "--output",
        help="結果を出力するMarkdownファイルのパス（未指定時は標準出力）"
    )
    parser.add_argument(
        "--timeout",
        type=int,
        default=300,
        help="各CLI呼び出しのタイムアウト秒数 (デフォルト: 300秒)"
    )
    parser.add_argument(
        "--reasoning-effort",
        default="medium",
        choices=["low", "medium", "high"],
        help="Codexのreasoning effort (デフォルト: medium)"
    )
    parser.add_argument(
        "--codex-provider",
        default="openai",
        help="Codexのmodel_provider設定 (デフォルト: openai)"
    )
    # [2026-11-17 MOD] 旧 agy 自動呼び出し廃止に伴い --gemini-model を廃止案内付き後方互換オプションへ変更
    parser.add_argument(
        "--gemini-model",
        default=None,
        help="[廃止] 旧agy外部自動呼び出し用のモデル指定オプション。指定時は標準エラーへ廃止案内を出力し、外部CLI呼び出しは行いません（Geminiレビューは共有キュー gemini-brief / gemini-next / gemini-done で手動実行）"
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="実行予定のコマンドを表示するのみで実行しない"
    )

    args = parser.parse_args()

    # プロンプトの解決
    raw_prompt = ""
    if args.prompt_file:
        raw_prompt = Path(args.prompt_file).expanduser().read_text(encoding="utf-8")
    elif args.prompt_opt:
        raw_prompt = args.prompt_opt
    elif args.prompt_pos:
        raw_prompt = args.prompt_pos
    else:
        # stdinからの読み込みを試みる
        if not sys.stdin.isatty():
            raw_prompt = sys.stdin.read()

    if not raw_prompt.strip():
        parser.error("レビュー依頼文が指定されていません。引数、-p、または -f で指定してください。")

    # [2026-11-17 ADD] 廃止オプション指定時は黙って無視せず明示的に案内する
    if args.gemini_model is not None:
        print(
            f"[WARNING] --gemini-model ('{args.gemini_model}') は廃止されました: "
            "旧 agy / hydrogen の外部自動呼び出しは廃止されたため実行されません。"
            "Geminiレビューは共有キュー（gemini-brief / gemini-next / gemini-done）経由で手動実行してください。",
            file=sys.stderr,
        )

    # 対象ファイルの読み込みと付加
    target_info = None
    full_prompt = raw_prompt.strip()
    if args.target:
        target_path = Path(args.target).expanduser().resolve()
        if target_path.is_file():
            content = target_path.read_text(encoding="utf-8", errors="replace")
            target_info = f"対象ファイル: `{target_path}`\n\n```\n{content}\n```"
            full_prompt = f"{full_prompt}\n\n対象ファイル: {target_path}\n```\n{content}\n```"
        elif target_path.is_dir():
            target_info = f"対象ディレクトリ: `{target_path}`"
            full_prompt = f"{full_prompt}\n\n対象ディレクトリ: {target_path}"
        else:
            target_info = f"対象パス（未検出または仮想）: `{target_path}`"
            full_prompt = f"{full_prompt}\n\n対象: {target_path}"

    # コマンド定義（Codex / Claude Code のみ外部CLI自動呼び出し）
    codex_cmd = [
        "codex", "exec",
        "--skip-git-repo-check",
        "-c", f"model_provider=\"{args.codex_provider}\"",
        "-c", f"model_reasoning_effort={args.reasoning_effort}",
        full_prompt
    ]

    claude_cmd = [
        "claude", "-p",
        full_prompt
    ]

    if args.dry_run:
        print("[DRY-RUN] 実行予定コマンド:")
        print("1. Codex:", " ".join(codex_cmd[:5]), f'"{full_prompt[:50]}..."')
        print("2. Claude Code:", " ".join(claude_cmd[:2]), f'"{full_prompt[:50]}..."')
        print("3. Antigravity: [手動キュー運用・CLI自動呼び出しなし] gemini-brief / gemini-next / gemini-done で手動実行")
        return

    print("=== 複数視点並行レビュー開始 ===")
    print(f"プロンプト長: {len(full_prompt)} 文字")
    print(f"タイムアウト: {args.timeout} 秒")
    print("CLI自動呼び出し対象: Codex (OpenAI), Claude Code (Anthropic)")
    print("Antigravity (Gemini): 外部CLI自動呼び出し廃止（共有キュー gemini-brief / gemini-next / gemini-done で手動実行待ち・未取得）")
    print("実行中... (完了までお待ちください)")

    results: Dict[str, Dict[str, Any]] = {
        "antigravity": build_manual_antigravity_result(args.gemini_model),
    }

    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as executor:
        future_to_agent = {
            executor.submit(run_command, "Codex", codex_cmd, args.timeout): "codex",
            executor.submit(run_command, "Claude Code", claude_cmd, args.timeout): "claude",
        }

        for future in concurrent.futures.as_completed(future_to_agent):
            agent_key = future_to_agent[future]
            try:
                res = future.result()
                results[agent_key] = res
                print(f"[{res['name']}] 完了: {res['status']} ({res['duration_sec']}s)")
            except Exception as exc:
                print(f"[{agent_key}] 予期せぬエラー: {exc}")
                results[agent_key] = {
                    "name": agent_key,
                    "status": f"exception: {exc}",
                    "output": f"[EXCEPTION]\n{exc}",
                    "duration_sec": 0.0,
                    "evidence_check": check_evidence(""),
                }

    print(f"[Antigravity] {results['antigravity']['status']}")
    print("=== CLI回答収集完了（Codex / Claude Code 収集済み・Antigravity は手動キュー未取得） ===")

    # Markdown生成
    md_content = build_review_markdown(
        prompt=raw_prompt,
        codex_res=results.get("codex", {"output": "", "status": "unknown", "duration_sec": 0}),
        claude_res=results.get("claude", {"output": "", "status": "unknown", "duration_sec": 0}),
        antigravity_res=results.get("antigravity", build_manual_antigravity_result(args.gemini_model)),
        target_info=target_info
    )

    if args.output:
        out_path = Path(args.output).expanduser().resolve()
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(md_content, encoding="utf-8")
        print(f"結果を出力しました: {out_path}")
    else:
        print("\n" + md_content)


if __name__ == "__main__":
    main()
