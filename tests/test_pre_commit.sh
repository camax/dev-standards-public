#!/usr/bin/env bash
set -euo pipefail

HOOK="${1:-$(cd "$(dirname "$0")/.." && pwd)/hooks/pre-commit}"
CASE_ROOT=$(mktemp -d "${TMPDIR:-/tmp}/test-pre-commit.XXXXXX")
trap 'rm -r -- "$CASE_ROOT"' EXIT
mkdir -p "$CASE_ROOT/home"

check_case() {
  local label="$1" path="$2" expected="$3" extra="${4:-}" conf="${5-}" want="${6:-}" repo="$CASE_ROOT/$1" output status
  git init -q "$repo"
  mkdir -p "$(dirname "$repo/$path")"
  printf '/* generated fixture */\n' > "$repo/$path"
  git -C "$repo" add -- "$path"
  # 設定ファイルは追跡せず作業ツリーに置くだけ（5番目の引数が与えられたときのみ）
  if [ "$#" -ge 5 ]; then printf '%s' "$conf" > "$repo/.precommit-vendor-exclude"; fi

  status=0
  output=$(cd "$repo" && HOME="$CASE_ROOT/home" PRECOMMIT_VENDOR_EXTRA="$extra" bash "$HOOK" 2>&1) || status=$?
  printf '%s\n' "[$label]" "$output" "exit=$status"
  [ "$status" -eq "$expected" ] || exit 1
  # [2026-11-01 ADD] 6番目の引数があれば、その文字列が出力（標準エラー含む）に含まれることも確認する
  if [ -n "$want" ]; then
    case "$output" in *"$want"*) ;; *) echo "[$label] 出力に '$want' が無い" >&2; exit 1 ;; esac
  fi
}

# [2026-11-01 MOD] 固有パスは環境変数で追加した場合のみ除外される（既定では除外しない）
check_case local_rest_api .obsidian/plugins/obsidian-local-rest-api/main.js 0 '^\.obsidian/plugins/obsidian-local-rest-api/'
check_case local_rest_api_default .obsidian/plugins/obsidian-local-rest-api/main.js 1
check_case vendor_dir vendor/library/main.js 0
check_case normal_source src/main.js 1
check_case other_plugin .obsidian/plugins/my-plugin/main.js 1

# [2026-11-01 ADD] 設定ファイル .precommit-vendor-exclude（環境変数なしでも効く）
check_case conf_file plugins/x/main.js 0 '' '^plugins/x/'
check_case conf_absent plugins/x/main.js 1
check_case conf_comment_blank plugins/x/main.js 0 '' $'# コメント\n\n   \n^plugins/x/\n'
check_case conf_crlf plugins/x/main.js 0 '' $'^plugins/x/\r\n'
check_case conf_no_match plugins/x/main.js 1 '' '^plugins/y/'
check_case conf_empty_does_not_disable src/main.js 1 '' $'\n\n'
# 環境変数との併用（後方互換）: 設定ファイルが不一致でも環境変数が一致すれば除外される
check_case conf_and_env plugins/x/main.js 0 '^plugins/x/' '^plugins/y/'

# [2026-11-01 ADD] 空文字列・任意のパスに一致する行は警告して無視する（全ソースが除外されない）
check_case conf_match_all_ignored src/main.js 1 '' $'.*\na*\n' '空文字列に一致するため無視します'
check_case conf_dot_ignored src/main.js 1 '' $'.\n' '任意のパスに一致するため無視します'
check_case conf_invalid_ignored src/main.js 1 '' $'(\n' '正規表現として不正なため無視します'
check_case conf_whitespace_only src/main.js 1 '' $'   \n\t\n  '
# 無視された行があっても、正当な行は従来どおり効く
check_case conf_match_all_with_valid plugins/x/main.js 0 '' $'.*\n^plugins/x/\n' '空文字列に一致するため無視します'

# [2026-11-01 ADD] 環境変数 PRECOMMIT_VENDOR_EXTRA にも設定ファイルの各行と同じ検証を適用する
check_case env_match_all_ignored src/main.js 1 '.*' '' '環境変数 PRECOMMIT_VENDOR_EXTRA の値'
check_case env_empty_alt_ignored src/main.js 1 'x|' '' '空文字列に一致するため無視します'
check_case env_dot_ignored src/main.js 1 '.' '' '任意のパスに一致するため無視します'
check_case env_invalid_ignored src/main.js 1 '(' '' '正規表現として不正なため無視します'
# 正当な値は従来どおり有効
check_case env_valid plugins/x/main.js 0 '^plugins/x/'
check_case env_valid_unrelated_source src/main.js 1 '^plugins/x/'
