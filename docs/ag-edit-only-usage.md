# AG を「編集のみ・コマンドなし」で使う

> 注: これは作者の手元の運用で使っている AG(Antigravity)向けラッパー `scripts/agy_edit.py` の運用規則を、参考として公開したものです。`quota-ctl`・`agy-run`・`gemini-brief`・`gemini-next`・`gemini-done` などの補助コマンドは作者の手元の道具で、このリポジトリには含まれません。そのまま動かすことは想定していません。

## AG(Antigravity・Gemini)の使い方

**使う**
- ファイルの編集・作成を AG に任せる: `agy-edit --workdir <worktreeの絶対パス> --slug <slug> --brief <本文ファイル>`(slug の末尾に日付を付けない)。
- `agy-edit` 経由では、AG は編集のみ・コマンドなし。目的・仕様・読むファイル・編集してよいファイル(絶対パス)は本文に直接書く。実行・テスト・git・差分と編集範囲の確認は依頼者が行う。
- 実装(ファイルの編集・作成)は、小さな変更を除き、AG に任せる。AG が使えない場合(selftest の不合格、作業単位の拒否、quota の拒否)、または1件の発行で2回続けて異常終了した場合だけ、ディレクターや implementer が実装し、その理由を報告に書く。
- 新しい環境・agy の更新後は `agy-edit --selftest`。
- ユーザーが「AG の窓で対話して進める」と指定した場合に限り、手動の窓を使う: 先に `quota-ctl work-unit reserve` で予約し(取れなければ発行しない)、`gemini-brief <slug> <本文ファイル>` で登録して(`wc -c` と登録後のバイト数の一致を確認)、ユーザーが窓に渡す(手動の窓では、AG の窓が `gemini-next`／`gemini-done` を実行し、作業してよい範囲は指示書に書く)。agy-edit が使えない時の代わりにはしない。

**やらない**
- `agy`・`hydrogen`・`agy-run` を直接実行しない(`agy-run` は agy-edit の内部でだけ使う)。
- 許可コマンドの追加(`--allow-cmd`)、sandbox を外した発行、`hydrogen`/`neon` 以外の model 指定、権限の確認を飛ばす指定をしない。
- AG の認証情報を公式ランタイム外で使わない。ランタイムの改変・迂回・プロキシ化、利用権の共有をしない。
- quota や作業単位の拒否を回避しない。秘密情報・座標を本文に書かない。

**失敗したら**
- `denied_actions` が空でない: 本文を「編集のみ」に直す。
- 1件の発行は最大4回。1件の発行で2回続けて異常終了した場合は、ディレクターや implementer に切り替え、理由を報告に書く。
- 「作業単位 <id> は閉じていません」: AG の停止を確認でき、かつ自分が開始した作業単位だけを `quota-ctl work-unit close --unit-id <id>` で閉じる(他者が開始した単位は閉じずに報告する)。
- quota・作業単位の拒否: 発行せず、理由を報告する。
- selftest の不合格: 再実行せず、出力を報告する。

## 根拠
- 許可リストなしの `agy-run --sandbox --mode accept-edits` は安定して完走した。一方、`--allow-cmd` を付けた発行は、許可外のコマンドで返答なしに終了したことがある。
- Antigravity CLI の headless 利用と、別のハーネスからの呼び出しは、利用規約の該当条項を読んだうえで可能と判断している(利用する場合は各自で規約を確認すること)。

## 事実
- headless の AG は、許可リストにないコマンドを実行しようとした時点でセッションが終わる。
- `agy-run --sandbox --mode accept-edits`(許可リストなし)、「コマンドを実行しない・編集だけ」の指示書、作業単位の開始の3つがそろうと完走する。
- `agy-edit` の既定は Hydrogen で、`agy-run` には `--model` を渡さず、実行後に transcript の model が `gemini-4-hydrogen-medium` であることを確認する。`--model neon` を付けたときだけ `agy-run` に `--model neon` を渡し、transcript の model が `gemini-4-neon-medium` であることを確認する(いずれも不一致・不明なら失敗にする)。

## 使い方
```
agy-edit --workdir <worktreeの絶対パス> --slug <slug> --brief <本文ファイル> [--unit-id <id>] [--model hydrogen|neon]
agy-edit --dry-run --workdir <...> --slug <...> --brief <...> [--model hydrogen|neon]
agy-edit --selftest [--model hydrogen|neon]
```
- 既定のモデルは Hydrogen。`--model neon` は難しい調査などで明示したときだけ使う。
- slug の末尾に日付を付けない。
- 本文には、目的・仕様・読むファイル・編集してよいファイル(絶対パス)・期待する出力を直接書く。「コマンドを実行しない」の前置きは自動で付く。
- `--unit-id` を省くと、active な作業単位がないときだけ自動で作り、終了時に閉じる。active があれば何もせず失敗する。
- 実行・テスト・git・差分の確認は、依頼者が行う。編集範囲外の変更がないかも依頼者が確認する。

## 回数
- 1件の発行は最大4回。収束しなければ、その件を止めて報告する。
- 1件の発行で2回続けて異常終了した場合は、その件はディレクターや implementer に切り替える(理由を報告に書く)。

## 失敗したとき
- `denied_actions` が空でない: AG がコマンドを実行しようとした。指示書を「編集のみ」に直す。
- model が不明・違う、status が SUCCESS でない: 出力を結果として採用しない。変更が残っていないか確認する。

## 中断したとき
- 停止を確認できた場合だけ、自分が開始した作業単位を閉じる。
- 確認できない場合は閉じずに終了する(kill はしない)。AG が動いていないことを確認してから、表示された `quota-ctl work-unit close --unit-id <id>` を実行する。

## selftest
- 一時ディレクトリで小さな編集を1回だけ行う(AG の利用枠を少し消費する)。
- 合格すると(Hydrogen の selftest のみ。`--model neon` の selftest は記録しない)、`agy --version` と日時を `~/.local/share/agy-edit/state.json` に記録する。通常の発行でバージョンが違うと警告が出る。
- 新しい環境の初回と、agy の更新後に実行する。不合格なら再実行せず、出力を確認する。
