# lib/profile.sh — プロジェクトプロファイル（TYPE/STACK）に応じたルール抜粋・加工関数群
#
# 前提変数（呼出元スクリプトで定義）:
#   SRC   : dev-standards リポジトリのルートディレクトリ
#   TYPE  : client-delivery | internal-only
#   STACK : kintone-gas | other

# stack=other のとき、<!-- stack:kintone-gas:start/end --> で囲まれたブロックを削除する。
# stack=kintone-gas のときは、マーカー行だけを取り除いて中身を残す。
strip_stack() {
  if [ "${STACK:-}" = "other" ]; then
    sed '/<!-- stack:kintone-gas:start -->/,/<!-- stack:kintone-gas:end -->/d'
  else
    sed -e '/<!-- stack:kintone-gas:start -->/d' -e '/<!-- stack:kintone-gas:end -->/d'
  fi
}

# 指定した見出し行（正規表現）から、次の "## " または "### " 見出し行の手前までを抜き出す。
extract_section() {
  local file="$1" pattern="$2"
  awk -v pat="$pattern" '
    $0 ~ pat { on=1 }
    on && ($0 ~ /^## / || $0 ~ /^### /) && $0 !~ pat { exit }
    on { print }
  ' "$file"
}

build_git_safety() {
  if [ "${TYPE:-client-delivery}" = "client-delivery" ]; then
    strip_stack < "$SRC/rules/git_safety.md"
  else
    {
      echo "# 🛡️ Git Safety（internal-only プロファイル抜粋）"
      echo
      echo "このプロジェクトは internal-only プロファイルのため、dev-standards の"
      echo "rules/git_safety.md から一部の項目のみを抜粋しています。全文は"
      echo "dev-standards リポジトリの rules/git_safety.md を参照してください。"
      echo
      echo "---"
      echo
      extract_section "$SRC/rules/git_safety.md" '^### 2\.5 '
      echo
      echo "---"
      echo
      extract_section "$SRC/rules/git_safety.md" '^### 2\.9 '
      echo
      echo "---"
      echo
      extract_section "$SRC/rules/git_safety.md" '^### 2\.10 '
      echo
      echo "---"
      echo
      extract_section "$SRC/rules/git_safety.md" '^### 3\.1 '
    } | strip_stack
  fi
}

build_qc_checklist() {
  if [ "${TYPE:-client-delivery}" = "client-delivery" ]; then
    cat "$SRC/rules/antigravity_qc_checklist.md"
  else
    echo "# 🔍 Antigravity QCチェックリスト（internal-only プロファイル抜粋）"
    echo
    echo "internal-only プロファイルのため、観点C（単純化QC）のみを抜粋しています。"
    echo
    extract_section "$SRC/rules/antigravity_qc_checklist.md" '^## 観点C'
    echo
    extract_section "$SRC/rules/antigravity_qc_checklist.md" '^## 出力形式'
  fi
}
