#!/usr/bin/env bash
# .claude/hooks/block-destructive.sh のテスト。
# フックには PreToolUse の JSON（文字列）を渡すだけで、検査対象のコマンドは
# 一切実行しない（rm 等を実際に走らせて検証することはしない）。
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
HOOK="$SCRIPT_DIR/../.claude/hooks/block-destructive.sh"
SETTINGS="$SCRIPT_DIR/../.claude/settings.json"

[ -x "$HOOK" ] || { echo "Error: $HOOK が無いか実行権限がない" >&2; exit 1; }

PASS=0
FAIL=0

ok() { PASS=$((PASS + 1)); echo "[PASS] $*"; }
ng() { FAIL=$((FAIL + 1)); echo "[FAIL] $*"; }

# フックに生の stdin を渡し、OUT と RC を設定する
run_raw() {
  RC=0
  OUT="$(printf '%s' "$1" | "$HOOK")" || RC=$?
}

run_cmd() {
  run_raw "$(jq -n --arg c "$1" '{tool_name: "Bash", tool_input: {command: $c}}')"
}

is_deny_output() {
  printf '%s' "$OUT" | jq -e '
    .hookSpecificOutput.hookEventName == "PreToolUse"
    and .hookSpecificOutput.permissionDecision == "deny"
    and (.hookSpecificOutput.permissionDecisionReason | type == "string" and length > 0)
  ' >/dev/null 2>&1
}

expect_deny() {
  run_cmd "$1"
  if [ "$RC" -eq 0 ] && is_deny_output; then
    ok "DENY  | $1"
    echo "        $(printf '%s' "$OUT" | jq -c .)"
  else
    ng "DENY 期待だが拒否されなかった | $1 | rc=$RC out=$OUT"
  fi
}

expect_allow() {
  run_cmd "$1"
  if [ "$RC" -eq 0 ] && [ -z "$OUT" ]; then
    ok "ALLOW | $1 | (出力なし, exit 0)"
  else
    ng "ALLOW 期待だが出力あり | $1 | rc=$RC out=$OUT"
  fi
}

echo "=== rm -rf / 広範な rm -r ==="
expect_deny 'rm -rf /'
expect_deny 'rm -rf ./build'
expect_deny 'rm -fr ~/Desktop'
expect_deny 'rm -r -f ../other'
expect_deny 'rm -Rf node_modules'
expect_deny 'rm --recursive --force dist'
expect_deny 'sudo rm -rf /var/tmp/x'
expect_deny '/bin/rm -rf build'
expect_deny '\rm -rf build'
expect_deny 'ls && rm -rf build'
expect_deny 'find . -name "*.tmp" | xargs rm -rf'
expect_deny "bash -c 'rm -rf build'"
expect_deny 'rm -r /tmp/foo'
expect_deny 'rm -r ../sibling'
expect_deny 'rm -r ~'
expect_deny 'rm -r "$HOME/x"'
expect_deny 'rm -r *'

echo "=== git push --force / -f ==="
expect_deny 'git push --force'
expect_deny 'git push -f origin main'
expect_deny 'git push origin main --force'
expect_deny 'git push -uf origin main'
expect_deny 'git push --force-with-lease origin main'
expect_deny 'git push origin +main'
expect_deny 'git -C ../repo push -f'
# [2026-11-01 ADD] 実行ファイル名（git の部分）は大文字小文字を区別しない
expect_deny 'GIT push -f'
expect_deny 'Git push --force'
expect_deny '/usr/bin/GIT reset --hard'
expect_deny 'GIT commit -n -m x'

echo "=== git reset --hard ==="
expect_deny 'git reset --hard'
expect_deny 'git reset --hard HEAD~1'
expect_deny 'git status; git reset --hard origin/main'

echo "=== git clean -f ==="
expect_deny 'git clean -f'
expect_deny 'git clean -fd'
expect_deny 'git clean -fx'
expect_deny 'git clean -fxd'
expect_deny 'git clean --force'
expect_deny 'git -C sub clean -f'

echo "=== フック・署名バイパス (--no-verify / --no-gpg-sign) ==="
expect_deny 'git commit --no-verify -m "test"'
expect_deny 'git push --no-verify'
expect_deny 'git merge --no-verify feature/x'
expect_deny 'git commit --no-gpg-sign -m "test"'
expect_deny 'git tag --no-gpg-sign v1.0.0'
# [2026-11-01 ADD] commit の -n（--no-verify の短縮形。-m 以降はメッセージなので束ねた群も見る）
expect_deny 'git commit -n -m "test"'
expect_deny 'git commit -nm "test"'
expect_deny 'git commit -anm "test"'
expect_deny 'git commit -m "test" -n'
expect_deny 'git -C sub commit -n -m "test"'

# [2026-11-01 ADD] core.hooksPath の設定・変更によるフック迂回（キーの大文字小文字は無視）
echo "=== core.hooksPath の設定・変更 ==="
expect_deny 'git -c core.hooksPath=/dev/null commit -m x'
expect_deny 'git -ccore.hooksPath=/dev/null commit -m x'
expect_deny 'git -cCORE.HOOKSPATH=/dev/null push origin main'
expect_deny 'git -c"core.hooksPath=/dev/null" commit -m x'
expect_deny 'git -c core.hookspath=/tmp/h commit -m x'
expect_deny 'git -c CORE.HOOKSPATH=/dev/null push origin main'
expect_deny 'git -c "core.hooksPath=/dev/null" commit -m x'
expect_deny 'git --config-env=core.hooksPath=H commit -m x'
expect_deny 'git --config-env core.hooksPath=H commit -m x'
expect_deny 'git config core.hooksPath /dev/null'
expect_deny 'git config --global core.hooksPath /dev/null'
expect_deny 'git config --local core.hooksPath x'
expect_deny 'git config --unset core.hooksPath'
expect_deny 'git config set core.hooksPath x'
expect_deny 'git -C sub config core.hooksPath x'
expect_deny 'GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=core.hooksPath GIT_CONFIG_VALUE_0=/dev/null git commit -m x'
expect_deny "GIT_CONFIG_PARAMETERS=\"'core.hooksPath'='/dev/null'\" git commit -m x"
expect_allow 'git config user.name'
expect_allow 'git config --get core.hooksPath'
expect_allow 'git config --local --get core.hooksPath'
expect_allow 'git config get core.hooksPath'
expect_allow 'git config --list'
expect_allow 'git config --list --show-origin'
expect_allow 'git -c color.ui=always status'
expect_allow 'git -ccolor.ui=always status'
expect_allow 'git config user.email someone@example.com'

echo "=== commit メッセージ本文の保護範囲（git commit の区間・置換なしの fail-closed） ==="
# [2026-11-01 ADD] 本文の置換は git commit で始まる区間に限る（別コマンドの -m 引数は検査する）
expect_deny 'git commit -m "a"; bash -c -m "git push -f"'
expect_deny "git commit -m 'a' && bash -c -m 'git push -f'"
expect_deny 'git commit -m "a" && git push -f'
expect_deny 'git commit -m "a" | git push -f'
expect_deny 'git commit -n -m x'
expect_deny 'git commit -nm"x"'
expect_deny 'git commit -m x -n'
# $( / バッククォート / ${ を含むコマンドは本文を置換せず全体を検査する
expect_deny "bash -c \"git commit -m '\$(git push -f)'\""
expect_deny 'git commit -m "`git push -f`"'
expect_deny 'git commit -m "fix -n" && echo ${HOME}'
# 引用符外の $ や glob を含む本文、閉じていない引用符は置換しない
expect_deny "git commit -m \$'fix -n'"
expect_deny 'git commit -m fix* -n'
expect_deny 'git commit -m "unterminated -n'
expect_deny "bash -c 'git commit -m \"x\"; git push -f'"
# [2026-11-01 ADD] 引用符外の語の先頭の #（コメント開始）があれば本文を置換しない
# （コメントは改行で終わり、引用符に見える部分の中の行がコマンドとして実行される）
expect_deny $'git commit -m #"\ngit push -f\n#"'
expect_deny $'git commit -m #\'\ngit push -f\n#\''
expect_deny $'git commit -m ok # -m "\ngit push -f\n#"'
expect_deny $'git commit -m ok # --message=\'\ngit reset --hard\n#\''
expect_deny $'git commit -m #"\nrm -rf build\n#"'
expect_deny $'git status;# "\ngit push -f\n#"'

echo "=== git add . / git commit -am ==="
expect_deny 'git add .'
expect_deny 'git add ./'
expect_deny 'git add -A'
expect_deny 'git add --all'
expect_deny 'git add -u'
expect_deny 'git add *.md'
expect_deny 'git commit -am "fix: x"'
expect_deny 'git commit -a -m "fix: x"'
expect_deny 'git commit --all -m "fix: x"'
expect_deny "git commit -a -F - <<'EOF'
fix: x
EOF"
expect_deny 'cd /tmp/repo && git add . && git commit -m "x"'

echo "=== 行末バックスラッシュ（行継続） ==="
expect_deny $'git reset \\\n--hard'
expect_deny $'git commit \\\n-am x'
expect_deny $'git add \\\n.'
expect_deny $'git add \\\n-A'

echo "=== git add の範囲指定（ディレクトリ・ワイルドカード・pathspec・外部ファイル） ==="
expect_deny 'git add src/'
expect_deny 'git add lib/app/'
expect_deny 'git add hooks'
expect_deny "git add '*.dart'"
expect_deny "git add '?'"
expect_deny "git add '[ab]'"
expect_deny "git add ':(glob)**'"
expect_deny 'git add --pathspec-from-file=files.txt'
expect_deny 'git add --pathspec-from-file files.txt'

echo "=== push 削除系 / 作業ツリー破棄 / branch -D / stash clear ==="
# [2026-11-01 ADD]
expect_deny 'git push --delete origin feature/x'
expect_deny 'git push origin --delete feature/x'
expect_deny 'git push -d origin feature/x'
expect_deny 'git push origin :feature/x'
expect_deny 'git push --mirror'
expect_deny 'git checkout -- .'
expect_deny 'git checkout .'
expect_deny 'git restore .'
expect_deny 'git restore --worktree --staged .'
# [2026-11-01 ADD] pathspec マジック・ワイルドカードによる全体指定、ショートオプション群の -W
expect_deny 'git restore :/'
expect_deny "git restore '*'"
expect_deny "git restore ':(top)**'"
expect_deny 'git restore -S -SW .'
expect_deny 'git restore -W .'
expect_deny 'git restore --source=HEAD~1 :/'
# [2026-11-01 ADD] ? と [ ] のワイルドカードも全体指定として扱う
expect_deny "git restore '?'"
expect_deny "git restore '[ab]'"
expect_deny "git restore '[[:alpha:]]'"
expect_deny "git restore -- 'src/*.j?'"
# [2026-11-01 ADD] git checkout の全体破棄（restore と同じ基準）と -f / --force
expect_deny 'git checkout -- :/'
expect_deny "git checkout -- '*'"
expect_deny "git checkout -- '?'"
expect_deny "git checkout -- '[ab]'"
expect_deny "git checkout -- ':(top)**'"
expect_deny "git checkout HEAD~1 -- 'src/*.js'"
expect_deny 'git checkout -f main'
expect_deny 'git checkout --force main'
expect_deny 'git checkout -f'
expect_deny 'git checkout -qf main'
expect_deny 'git -C sub checkout -f main'
expect_deny 'git branch -D feature/x'
expect_deny 'git branch -Dr origin/feature/x'
# [2026-11-01 ADD] -d と -f の組み合わせ（-D と同じ強制削除）
expect_deny 'git branch -d -f x'
expect_deny 'git branch --delete --force x'
expect_deny 'git branch -df x'
expect_deny 'git branch -fd x'
expect_deny 'git branch -d --force x'
expect_deny 'git branch --delete -f x'
expect_deny 'git stash clear'
expect_deny 'git -C sub stash clear'

# [2026-11-01 ADD] コマンド置換・プロセス置換の後ろの引数（) の区切りで切り離されていた）
echo "=== コマンド置換・プロセス置換の後ろの引数 ==="
expect_deny 'git push $(echo origin) -f'
expect_deny 'git commit -F <(echo x) --no-verify'
expect_deny 'git commit -F <(echo x) -n'
expect_deny 'git push `echo origin` -f'
expect_deny 'git push $(echo $(echo origin)) -f'
expect_deny 'echo $(git push -f)'
expect_deny '(cd x && git push -f)'
expect_allow 'git commit -m "fix: use $(date) in message"'
expect_allow 'git log $(git rev-parse HEAD~1)..HEAD'

echo "=== 安全なコマンド（何も出力せず exit 0） ==="
expect_allow 'git add rules/foo.md'
expect_allow 'git add rules/foo.md tests/test_foo.sh'
expect_allow 'git add -- rules/foo.md'
expect_allow 'git add -- hooks/pre-commit'
expect_allow $'git commit -m "line1 \\\nline2"'
expect_allow $'git commit -m \'keep \\backslash\''
expect_allow 'git commit -m "feat: add hook"'
expect_allow "git commit -F - <<'EOF'
docs: update readme

Co-Authored-By: someone
EOF"
# [2026-11-01 ADD] メッセージ本文中の -n 等は通す（-mn は本文が "n"）
expect_allow 'git commit -m "fix -n option"'
expect_allow "git commit -m 'note: -n flag'"
expect_allow 'git commit -mn'
# [2026-11-01 ADD] -m"本文"（直結）・--message・二重引用符内の単純な変数展開も本文として扱う
expect_allow 'git commit -m"fix -n option"'
expect_allow 'git commit -m "docs: $USER uses -n"'
expect_allow 'git commit -m "docs: mention --no-verify"'
expect_allow 'git commit --message="fix -n option"'
expect_allow 'git commit --message "fix -n option"'
expect_allow 'git commit -m "fix; -n && --no-verify"'
expect_allow 'git commit -m "subject" -m "body uses -n"'
expect_allow 'cd /tmp/repo && git commit -m "fix -n option"'
expect_allow "git commit -m '日本語の本文 -n を含む'"
# [2026-11-01 ADD] 引用符の中の区切り文字・改行・# は本文として扱う
expect_allow 'git commit -m "note ; git push -f"'
expect_allow $'git commit -m "note \ngit push -f"'
expect_allow 'git commit -m "fix # not a comment"'
expect_allow 'git commit -m "subject

body mentions -n"'
expect_allow 'git push -n origin main'
expect_allow 'git clean -n'
expect_allow 'git add -f docs/audit/x.md'
expect_allow 'git push origin feature/x:feature/y'
expect_allow 'git checkout feature/x'
expect_allow 'git checkout -b feature/x'
expect_allow 'git checkout -- rules/foo.md'
# [2026-11-01 ADD] ブランチ作成・切り替えは通す（-b 以降はブランチ名なので f を含んでもよい）
expect_allow 'git checkout main'
expect_allow 'git checkout -b fix/hook-hardening-2 origin/main'
expect_allow 'git checkout -bfeature/x'
expect_allow 'git checkout -'
expect_allow 'git restore rules/foo.md'
expect_allow 'git restore --staged .'
expect_allow 'git restore -S .'
expect_allow "git restore --staged ':/'"
expect_allow "git restore --staged '?'"
expect_allow "git restore --staged '[ab]'"
expect_allow 'git restore -s HEAD~1 rules/foo.md'
expect_allow 'git branch -d merged-branch'
expect_allow 'git branch --delete merged-branch'
expect_allow 'git branch -f feature/x HEAD'
expect_allow 'git branch --list'
expect_allow 'git stash list'
expect_allow 'git stash push -m "wip"'
expect_allow 'git commit -m "docs: mention git push --delete and stash clear"'
expect_allow 'git diff --cached --stat'
expect_allow 'git log --oneline -1'
expect_allow 'git push origin main'
expect_allow 'git push -u origin feature/x'
# サブコマンドの大文字小文字は従来どおり区別する（git PUSH は git 側で不明なコマンドになる）
expect_allow 'git PUSH -f'
expect_allow 'GIT push origin main'
expect_allow 'git reset --soft HEAD~1'
expect_allow 'git reset HEAD rules/foo.md'
expect_allow 'rm build.log'
expect_allow 'rm -f build.log'
expect_allow 'rm -r ./build'
expect_allow 'ls -la'
expect_allow 'bash tests/test_init_sh.sh'

echo "=== 異常入力（判定不能は拒否） ==="
run_raw 'not json'
if [ "$RC" -eq 0 ] && is_deny_output; then
  ok "DENY  | 不正な JSON 入力"
  echo "        $(printf '%s' "$OUT" | jq -c .)"
else
  ng "不正な JSON 入力が拒否されなかった | rc=$RC out=$OUT"
fi
run_raw ''
if [ "$RC" -eq 0 ] && is_deny_output; then
  ok "DENY  | 空の入力"
else
  ng "空の入力が拒否されなかった | rc=$RC out=$OUT"
fi
run_raw '{"tool_name":"Bash","tool_input":{}}'
if [ "$RC" -eq 0 ] && [ -z "$OUT" ]; then
  ok "ALLOW | command 無し（検査対象なし, 出力なし, exit 0）"
else
  ng "command 無しの入力 | rc=$RC out=$OUT"
fi

echo "=== fail-closed（正規化パイプライン失敗時は拒否） ==="
FAKE_BIN="$(mktemp -d)"
cat > "$FAKE_BIN/sed" <<'FAKE_SED'
#!/usr/bin/env bash
exit 1
FAKE_SED
chmod +x "$FAKE_BIN/sed"
RC=0
OUT="$(PATH="$FAKE_BIN:$PATH" "$HOOK" <<< '{"tool_name":"Bash","tool_input":{"command":"ls -la"}}')" || RC=$?
rm -rf "$FAKE_BIN"
if [ "$RC" -eq 0 ] && is_deny_output; then
  ok "DENY  | 正規化パイプライン（sed）失敗時は fail-closed で拒否"
  echo "        $(printf '%s' "$OUT" | jq -c .)"
else
  ng "正規化パイプライン（sed）失敗時に拒否されなかった | rc=$RC out=$OUT"
fi

echo "=== 静的チェック ==="
# 権限フローを迂回する allow を出力しないこと
if grep -qE 'permissionDecision"?: *"allow"' "$HOOK"; then
  ng "フックが allow を出力しうる"
else
  ok "フックに allow を出力するコードが無い"
fi
# 検査対象のコマンドを評価・実行しないこと
if grep -qw 'eval' "$HOOK"; then
  ng "フックに eval が含まれる"
else
  ok "フックに eval が無い（コマンドを実行しない）"
fi
if jq -e '.hooks.PreToolUse[] | select(.matcher == "Bash") | .hooks[] | select(.command | test("block-destructive\\.sh"))' "$SETTINGS" >/dev/null; then
  ok "settings.json に PreToolUse(matcher: Bash) で登録済み"
else
  ng "settings.json に登録されていない"
fi

echo "=== 結果: PASS=$PASS FAIL=$FAIL ==="
[ "$FAIL" -eq 0 ]
