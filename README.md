# dev-standards

全プロジェクト共通の開発ルール・スキル・レポートテンプレートを管理するリポジトリ。

## 目的

確立した開発ルールのうち汎用部分を抽出したもの。
新規プロジェクトを開始する際、Claude Code / Antigravity が同じルールセットで
動作する体制を提供する。

## 設計の考え方

- **汎用ルールが本体**: Git 安全運用、コミット前 QC、成功条件駆動、フックによる破壊的操作の防止、モデル選定など、技術スタックに依存しないルールが中心。
- **スタック別ルールは任意のアドオン**: 特定スタック向けの記述は `<!-- stack:<名前>:start/end -->` マーカーで囲み、`init.sh --stack=<名前>` を選んだときだけ配布する。同梱の `kintone-gas` は「スタック別アドオンの書き方の実例」であり、`--stack=other`（既定の選択肢）では一切含まれない。自分のスタック用に同じ仕組みで追加できる。
- **クライアント納品運用は任意**: `--type=client-delivery` を選んだときだけ、納品リポジトリ運用（git_safety.md 4・5章）が配布される。

## 構成

```
rules/                      常時適用する開発ルール
  language.md               言語ポリシー（日本語）
  coding_standards.md       コーディング規約
  git_safety.md             Git 安全運用ルール（納品リポジトリ運用の4章を含む）
  output_style.md           出力・レポートスタイル
  antigravity_qc_checklist.md  コミット前QC監査の観点（仕様/セキュリティ/単純化）
skills/
  csv_handling/SKILL.md     CSV を扱うタスク用スキル
templates/
  incident_report.md        障害報告テンプレート
  completion_report.md      完了報告テンプレート
  mr_template.md            クライアント納品リポジトリ向けMR説明文テンプレート
hooks/
  pre-push                  クライアント宛push停止ガード（.agent/delivery.conf 参照）
scripts/
  sync_to_delivery.sh       許可リスト方式の納品同期（.agent/delivery_allowlist.txt 参照）
project_template/
  CLAUDE.md                 新プロジェクト用 CLAUDE.md 雛形
  project.md                プロジェクト固有設定の雛形（.agent/project.md へ）
  delivery.conf             納品先設定の雛形（.agent/delivery.conf へ）
  delivery_allowlist.txt    納品許可リストの雛形（.agent/delivery_allowlist.txt へ）
  init.sh                   新プロジェクトへの導入スクリプト（--print-rules で抜粋のみ出力も可）
  update.sh                 既存プロジェクトの .agent/ 更新スクリプト
  lib/
    profile.sh              init.sh / update.sh 共通のルール加工・抜粋ロジック
docs/
  APPLYING_TO_EXISTING_PROJECT.md  dev-standards由来でない.agentと共存させる手順
```

`.claude/hooks/post-edit-lint.sh`（編集直後の静的検証）は `hooks/` の配備対象ではない。使うプロジェクトは自身の `.claude/settings.json` に PostToolUse(Edit|Write) として登録する前提とする。
なお `scripts/goal_loop.sh` は、この PostToolUse(Edit|Write) が未登録だと起動しない（`scripts/goal_loop.sh:90-91`）。

`.claude/hooks/block-destructive.sh`（PreToolUse(Bash)）は打ち間違い防止の安全網であり、悪意ある迂回の防止は目的としない。既知の限界として、長いオプションの省略形（`--del --force` 等）、`git restore --pathspec-from-file`、`--staged --no-staged` の併用、`)` 以降の引数が git から切り離される問題（例: `git commit -F <(echo x) --no-verify`）は検知対象外とする。
また、commit メッセージ本文の保護（本文中の `-n` 等を検査から外す）は `git commit` で始まる区間に限るため、`git -C sub commit -m "..."` や `LANG=C git commit -m "..."` のように `git -C` や環境変数の前置があると本文が保護されず、本文中の `-n` 等で拒否側に倒れる。
処理時間: コマンド置換・プロセス置換を含まない 18KB 程度の長いコマンドは、本文保護の 1 文字ずつの走査により 1.3 秒前後かかる（2026-11-01 計測。main 版も同じ）。

## 新プロジェクトへの導入手順

1. 新プロジェクトのルートディレクトリで以下を実行する:

   ```bash
   ~/dev-standards/project_template/init.sh [--type=client-delivery|internal-only] [--stack=kintone-gas|other]
   ```
   （引数を省略した場合は対話式で選択）

   - **client-delivery**（クライアント納品あり）:
     `rules/` `skills/` `templates/` `hooks/` `scripts/` が `.agent/` 配下にコピーされ、
     `CLAUDE.md` および納品管理用雛形が配置される。
   - **internal-only**（社内利用・受託納品なし）:
     `rules/git_safety.md`（2.5 エビデンス添付、2.9 成功条件駆動、2.10 ゲート判断、3.1 検証手順ファースト）と
     `rules/antigravity_qc_checklist.md`（観点C 単純化QC）の抜粋2ファイルのみが `.agent/rules/` に配置される
     （templates/・hooks/・scripts/・納品用ファイルは配布されない）。
   - **stack（kintone-gas / other）**:
     `other` の場合はルール内の Kintone/GAS 固有記述が自動的に除去される。

2. Claude Code でそのプロジェクトを開き、`/memory` で `@.agent/rules/*.md` が
   インポートされていることを確認する。

3. Antigravity で使う場合は、そのプロジェクトをワークスペースとして開けば
   `.agent/rules` が自動読込される。

## 運用ルール（シングルソース原則）

- **ルールの実体はこのリポジトリが唯一の正（Single Source of Truth）である。**
- 各プロジェクトの `.agent/` 配下はコピーではなく「参照・同期」として扱うこと。
  ルールを修正したい場合は必ずこのリポジトリで編集・コミットし、
  既存プロジェクトへは `project_template/update.sh` で同期する（新規導入は `init.sh`）。
- 各プロジェクト側で `.agent/` の rules/ templates/ hooks/ scripts/ を直接編集してはならない。
  プロジェクト固有の値は `.agent/project.md` / `.agent/delivery.conf` /
  `.agent/delivery_allowlist.txt` に書く（これらは update.sh で上書きされない）。

## CI

`.github/workflows/tests.yml` が main への push と pull_request で `tests/test_*.sh` と Python の unittest を実行する。
`tests/test_repo_checkup.sh` は既知の不具合（main でも FAIL=5）のため `continue-on-error` で実行しており、直ったら外す。
