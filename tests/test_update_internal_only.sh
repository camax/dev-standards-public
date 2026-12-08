#!/usr/bin/env bash
# test_update_internal_only.sh — internal-only プロファイルに対する update.sh の動作検証
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
INIT_SCRIPT="$ROOT_DIR/project_template/init.sh"
UPDATE_SCRIPT="$ROOT_DIR/project_template/update.sh"

TMP_DIR="$(mktemp -d /tmp/test-update-internal-XXXXXX)"
trap 'rm -rf "$TMP_DIR"' EXIT
export HOME="$TMP_DIR"

PASS_COUNT=0
FAIL_COUNT=0

ok() {
  echo "[PASS] $*"
  PASS_COUNT=$((PASS_COUNT + 1))
}

fail() {
  echo "[FAIL] $*" >&2
  FAIL_COUNT=$((FAIL_COUNT + 1))
}

echo "=== 1. internal-only / stack=other の update.sh 同期検証 ==="
TARGET_OTHER="$TMP_DIR/target_other"
mkdir -p "$TARGET_OTHER"
(cd "$TARGET_OTHER" && git init -q && bash "$INIT_SCRIPT" --type=internal-only --stack=other >/dev/null 2>&1)

# init 直後は差分なし
OUT=$(cd "$TARGET_OTHER" && bash "$UPDATE_SCRIPT" --yes 2>&1) || fail "other: 初回 update.sh が失敗: $OUT"
if printf '%s\n' "$OUT" | grep -q '差分なし'; then
  ok "other: init 直後の update.sh は差分なし"
else
  fail "other: init 直後の update.sh で差分が検出された: $OUT"
fi

# 抜粋ファイルの内容一致確認
EXPECTED_GS="$(cd "$TMP_DIR" && bash "$INIT_SCRIPT" --print-rules --type=internal-only --stack=other | sed -n '/^===== .agent\/rules\/git_safety.md =====$/,$p' | sed '/^===== .agent\/rules\/antigravity_qc_checklist.md =====$/,$d' | tail -n +2)"
ACTUAL_GS="$(cat "$TARGET_OTHER/.agent/rules/git_safety.md")"
if [ "$EXPECTED_GS" = "$ACTUAL_GS" ]; then
  ok "other: git_safety.md が抜粋定義と完全一致"
else
  fail "other: git_safety.md が抜粋定義と不一致"
fi

# 非同期対象ディレクトリ・ファイルが存在しないこと
if [ ! -d "$TARGET_OTHER/.agent/templates" ] && [ ! -d "$TARGET_OTHER/.agent/hooks" ] && [ ! -d "$TARGET_OTHER/.agent/scripts" ]; then
  ok "other: templates/ hooks/ scripts/ は同期されない"
else
  fail "other: templates/ hooks/ scripts/ のいずれかが作成されている"
fi

if [ ! -e "$TARGET_OTHER/.agent/rules/coding_standards.md" ] && [ ! -e "$TARGET_OTHER/.agent/rules/language.md" ]; then
  ok "other: 不要なルール（coding_standards.md, language.md等）は同期されない"
else
  fail "other: 不要なルールが作成されている"
fi

if [ ! -e "$TARGET_OTHER/.git/hooks/pre-push" ]; then
  ok "other: pre-push フックは設置されない"
else
  fail "other: pre-push フックが設置されている"
fi


echo "=== 2. internal-only / stack=kintone-gas の update.sh 同期検証 ==="
TARGET_KG="$TMP_DIR/target_kg"
mkdir -p "$TARGET_KG"
(cd "$TARGET_KG" && git init -q && bash "$INIT_SCRIPT" --type=internal-only --stack=kintone-gas >/dev/null 2>&1)

OUT=$(cd "$TARGET_KG" && bash "$UPDATE_SCRIPT" --yes 2>&1) || fail "kintone-gas: 初回 update.sh が失敗: $OUT"
if printf '%s\n' "$OUT" | grep -q '差分なし'; then
  ok "kintone-gas: init 直後の update.sh は差分なし"
else
  fail "kintone-gas: init 直後の update.sh で差分が検出された: $OUT"
fi

if grep -q 'GASの場合' "$TARGET_KG/.agent/rules/git_safety.md"; then
  ok "kintone-gas: git_safety.md に stack=kintone-gas 固有記述が含まれる"
else
  fail "kintone-gas: git_safety.md に GAS 記述がない"
fi

if [ ! -d "$TARGET_KG/.agent/templates" ] && [ ! -d "$TARGET_KG/.agent/hooks" ] && [ ! -d "$TARGET_KG/.agent/scripts" ]; then
  ok "kintone-gas: templates/ hooks/ scripts/ は同期されない"
else
  fail "kintone-gas: templates/ hooks/ scripts/ のいずれかが作成されている"
fi


echo "=== 3. 差分更新の反映検証（古い抜粋からの update.sh） ==="
# 意図的に 2.10 節を削った古い git_safety.md を配置
sed '/### 2\.10 /,$d' "$TARGET_OTHER/.agent/rules/git_safety.md" > "$TARGET_OTHER/.agent/rules/git_safety.md.old"
mv "$TARGET_OTHER/.agent/rules/git_safety.md.old" "$TARGET_OTHER/.agent/rules/git_safety.md"

if grep -q '### 2\.10 ' "$TARGET_OTHER/.agent/rules/git_safety.md"; then
  fail "準備失敗: 2.10 が削られていない"
fi

OUT=$(cd "$TARGET_OTHER" && bash "$UPDATE_SCRIPT" --yes 2>&1) || fail "差分更新 update.sh が失敗: $OUT"
if grep -q '### 2\.10 ' "$TARGET_OTHER/.agent/rules/git_safety.md"; then
  ok "差分更新: update.sh により 2.10 節が正しく最新化された"
else
  fail "差分更新: update.sh 後も 2.10 節が反映されていない"
fi

if printf '%s\n' "$OUT" | grep -q 'OK: .agent/ の rules（internal-only 抜粋）を同期しました。'; then
  ok "差分更新: 完了メッセージが internal-only 向けである"
else
  fail "差分更新: 完了メッセージが想定と異なる: $OUT"
fi

# 更新後の2回目は差分なし
OUT2=$(cd "$TARGET_OTHER" && bash "$UPDATE_SCRIPT" --yes 2>&1) || fail "2回目 update.sh が失敗: $OUT2"
if printf '%s\n' "$OUT2" | grep -q '差分なし'; then
  ok "差分更新後: 2回目の update.sh は差分なし"
else
  fail "差分更新後: 2回目に差分が検出された: $OUT2"
fi

# プロジェクト固有ファイルが保護されること
echo "custom content" > "$TARGET_OTHER/.agent/rules/my_project_rule.md"
(cd "$TARGET_OTHER" && bash "$UPDATE_SCRIPT" --yes >/dev/null 2>&1)
if [ -f "$TARGET_OTHER/.agent/rules/my_project_rule.md" ]; then
  ok "プロジェクト固有ファイル (.agent/rules/my_project_rule.md) は削除されずに保持される"
else
  fail "プロジェクト固有ファイルが削除された"
fi


echo "=== 4. TYPE 不正値のガード検証 ==="
TARGET_BAD="$TMP_DIR/target_bad"
mkdir -p "$TARGET_BAD/.agent/rules"
cat > "$TARGET_BAD/.agent/project_type.conf" <<EOF
TYPE=unsupported_type
STACK=other
EOF
echo "before" > "$TARGET_BAD/.agent/rules/git_safety.md"

if (cd "$TARGET_BAD" && bash "$UPDATE_SCRIPT" --yes 2>&1); then
  fail "TYPE=unsupported_type なのに update.sh が exit 0 で終了した"
else
  ok "TYPE=unsupported_type で update.sh が正常に失敗 (non-zero exit)"
fi

if [ "$(cat "$TARGET_BAD/.agent/rules/git_safety.md")" = "before" ]; then
  ok "不正 TYPE で中断時、既存ファイルは変更されない"
else
  fail "中断されたにもかかわらずファイルが書き換えられた"
fi

echo "=== 5. TYPE 空欄のガード検証 ==="
TARGET_EMPTY="$TMP_DIR/target_empty"
mkdir -p "$TARGET_EMPTY/.agent/rules"
cat > "$TARGET_EMPTY/.agent/project_type.conf" <<EOF
TYPE=
STACK=other
EOF
echo "before_empty" > "$TARGET_EMPTY/.agent/rules/git_safety.md"

OUT_EMPTY=""
if OUT_EMPTY="$(cd "$TARGET_EMPTY" && bash "$UPDATE_SCRIPT" --yes 2>&1)"; then
  fail "TYPE=（空欄）なのに update.sh が exit 0 で終了した: $OUT_EMPTY"
else
  ok "TYPE=（空欄）で update.sh が正常に失敗 (non-zero exit)"
fi

if printf '%s\n' "$OUT_EMPTY" | grep -q "ERROR: .* の TYPE が不正です"; then
  ok "TYPE=（空欄）で適切な ERROR メッセージが出力された"
else
  fail "TYPE=（空欄）で想定の ERROR メッセージが出力されていない: $OUT_EMPTY"
fi

if [ "$(cat "$TARGET_EMPTY/.agent/rules/git_safety.md")" = "before_empty" ]; then
  ok "TYPE 空欄で中断時、既存ファイルは変更されない"
else
  fail "中断されたにもかかわらずファイルが書き換えられた"
fi

if [ ! -d "$TARGET_EMPTY/.agent/templates" ] && [ ! -d "$TARGET_EMPTY/.agent/hooks" ] && [ ! -d "$TARGET_EMPTY/.agent/scripts" ]; then
  ok "TYPE 空欄で中断時、templates/ hooks/ scripts/ は同期されない"
else
  fail "TYPE 空欄中断時に不要なディレクトリが作成された"
fi

echo "=== 6. TYPE 未記載（STACK のみ）の client-delivery 既定フォールバック検証 ==="
TARGET_NO_TYPE="$TMP_DIR/target_no_type"
mkdir -p "$TARGET_NO_TYPE/.agent/rules"
cat > "$TARGET_NO_TYPE/.agent/project_type.conf" <<EOF
STACK=other
EOF
echo "before_notype" > "$TARGET_NO_TYPE/.agent/rules/git_safety.md"

if (cd "$TARGET_NO_TYPE" && bash "$UPDATE_SCRIPT" --yes >/dev/null 2>&1); then
  ok "TYPE 未記載（STACK のみ）で update.sh が正常終了 (client-delivery 既定動作)"
else
  fail "TYPE 未記載（STACK のみ）で update.sh が失敗した"
fi

if [ -d "$TARGET_NO_TYPE/.agent/templates" ]; then
  ok "TYPE 未記載時は client-delivery 既定として templates/ 等が同期される"
else
  fail "TYPE 未記載時に client-delivery 動作になっていない"
fi

echo "=== 7. TYPE 表記揺れ（スペース、export、小文字等）のガード検証 ==="
MALFORMED_PATTERNS=(
  " TYPE=internal-only"
  "TYPE = internal-only"
  "export TYPE=internal-only"
  "type=internal-only"
  "TYPE=\"internal-only\""
  "TYPE=internal-only # memo"
)

idx=0
for pat in "${MALFORMED_PATTERNS[@]}"; do
  idx=$((idx + 1))
  target_malformed="$TMP_DIR/target_malformed_$idx"
  mkdir -p "$target_malformed/.agent/rules"
  cat > "$target_malformed/.agent/project_type.conf" <<EOF
${pat}
STACK=other
EOF
  echo "before_malformed_$idx" > "$target_malformed/.agent/rules/git_safety.md"

  out_malformed=""
  if out_malformed="$(cd "$target_malformed" && bash "$UPDATE_SCRIPT" --yes 2>&1)"; then
    fail "表記揺れパターン '$pat' なのに update.sh が exit 0 で終了した: $out_malformed"
  else
    ok "表記揺れ '$pat' で update.sh が正常に失敗 (non-zero exit)"
  fi

  if printf '%s\n' "$out_malformed" | grep -q "ERROR: .* の TYPE が不正です"; then
    ok "表記揺れ '$pat' で適切な ERROR メッセージが出力された"
  else
    fail "表記揺れ '$pat' で想定の ERROR メッセージが出力されていない: $out_malformed"
  fi

  if [ "$(cat "$target_malformed/.agent/rules/git_safety.md")" = "before_malformed_$idx" ]; then
    ok "表記揺れ '$pat' で中断時、既存ファイルは変更されない"
  else
    fail "表記揺れ '$pat' で中断されたにもかかわらずファイルが書き換えられた"
  fi

  if [ ! -d "$target_malformed/.agent/templates" ] && [ ! -d "$target_malformed/.agent/hooks" ] && [ ! -d "$target_malformed/.agent/scripts" ]; then
    ok "表記揺れ '$pat' で中断時、templates/ hooks/ scripts/ は同期されない"
  else
    fail "表記揺れ '$pat' で中断時に不要なディレクトリが作成された"
  fi
done

echo "=== 8. TYPE 行重複（malformed→valid、valid→malformed等）のガード検証 ==="
DUPLICATE_CASES=(
  "malformed_then_valid| TYPE=internal-only
TYPE=client-delivery"
  "valid_then_malformed|TYPE=client-delivery
 TYPE=internal-only"
  "valid_then_valid_diff|TYPE=client-delivery
TYPE=internal-only"
  "valid_then_valid_same|TYPE=internal-only
TYPE=internal-only"
  "malformed_then_malformed| TYPE=internal-only
type=client-delivery"
)

idx=0
for case_entry in "${DUPLICATE_CASES[@]}"; do
  idx=$((idx + 1))
  case_name="${case_entry%%|*}"
  pat="${case_entry#*|}"
  target_dup="$TMP_DIR/target_dup_$idx"
  mkdir -p "$target_dup/.agent/rules"
  cat > "$target_dup/.agent/project_type.conf" <<EOF
${pat}
STACK=other
EOF
  echo "before_dup_$idx" > "$target_dup/.agent/rules/git_safety.md"

  out_dup=""
  if out_dup="$(cd "$target_dup" && bash "$UPDATE_SCRIPT" --yes 2>&1)"; then
    fail "TYPE重複 '$case_name' なのに update.sh が exit 0 で終了した: $out_dup"
  else
    ok "TYPE重複 '$case_name' で update.sh が正常に失敗 (non-zero exit)"
  fi

  if printf '%s\n' "$out_dup" | grep -q "ERROR: .* の TYPE が不正です"; then
    ok "TYPE重複 '$case_name' で適切な ERROR メッセージが出力された"
  else
    fail "TYPE重複 '$case_name' で想定の ERROR メッセージが出力されていない: $out_dup"
  fi

  if [ "$(cat "$target_dup/.agent/rules/git_safety.md")" = "before_dup_$idx" ]; then
    ok "TYPE重複 '$case_name' で中断時、既存ファイルは変更されない"
  else
    fail "TYPE重複 '$case_name' で中断されたにもかかわらずファイルが書き換えられた"
  fi

  if [ ! -d "$target_dup/.agent/templates" ] && [ ! -d "$target_dup/.agent/hooks" ] && [ ! -d "$target_dup/.agent/scripts" ]; then
    ok "TYPE重複 '$case_name' で中断時、templates/ hooks/ scripts/ は同期されない"
  else
    fail "TYPE重複 '$case_name' で中断時に不要なディレクトリが作成された"
  fi
done

echo
echo "========================================="
echo "Suite: test_update_internal_only.sh"
echo "Tests total: $((PASS_COUNT + FAIL_COUNT)), PASS: $PASS_COUNT, FAIL: $FAIL_COUNT"
echo "========================================="

if [ "$FAIL_COUNT" -gt 0 ]; then
  exit 1
fi
exit 0
