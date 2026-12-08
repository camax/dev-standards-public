#!/usr/bin/env bash
# PreToolUse(Bash) フック: 破壊的コマンドを実行前に拒否する。
#
# stdin で受け取る JSON の tool_input.command を検査し、危険なパターンを
# 検知したら permissionDecision=deny を stdout に出力する。
# 安全と判定した場合は何も出力せず exit 0 とし、通常の権限確認フローに委ねる。
# "allow" は決して出力しない（既存の権限設定・ユーザー承認を迂回しない）。
# 判定不能（jq 不在・JSON 不正・スクリプトエラー）の場合はすべて拒否（fail-closed）する。
#
# 検知対象:
#   - rm の再帰+強制削除（-rf / -fr / -r -f / --recursive --force 等。対象を問わない）
#   - rm の再帰削除で、カレントディレクトリ外・全体を指す対象（/ ~ .. $VAR * .）
#   - git push の強制（--force / -f / --force-with-lease / +refspec）
#   - git reset --hard
#   - git push の削除・ミラー（--delete / -d / :branch / --mirror）
#   - git checkout / git restore の全体指定（. / :/ / pathspec マジック / ワイルドカード。
#     作業ツリー全体の破棄。restore --staged のみは許可）/ git checkout -f / --force
#   - git branch -D（-d と -f / --delete と --force の組み合わせを含む）/ git stash clear
#   - git clean -f / --force（未追跡ファイルの強制削除）
#   - git のフック・署名バイパス（--no-verify / --no-gpg-sign / commit の -n）
#   - git add の一括ステージング（. / -A / --all / -u / ワイルドカード）
#   - git commit -a / -am / --all
#   - core.hooksPath の設定・変更（git -c / --config-env / git config / GIT_CONFIG_* 環境変数。
#     git config の読み取り --get / --list は許可）
#
# 判定は文字列解析のみで、検査対象のコマンドを実行することはない。
# 引用符内も検査対象に含めるため誤検知は起こりうるが、
# 疑わしきは拒否する（安全側に倒す、fail-closed）設計とする。
# [2026-11-01 MOD] 例外として、git commit で始まる区間の -m / --message の本文は
# 検査から外す（条件は mask_commit_messages のコメントを参照）。

set -uo pipefail

PREFIX="[block-destructive]"
REASONS=""

deny() {
  if command -v jq >/dev/null 2>&1; then
    jq -n --arg r "$PREFIX $1" \
      '{hookSpecificOutput: {hookEventName: "PreToolUse", permissionDecision: "deny", permissionDecisionReason: $r}}'
  else
    printf '%s\n' '{"hookSpecificOutput":{"hookEventName":"PreToolUse","permissionDecision":"deny","permissionDecisionReason":"[block-destructive] jq が見つからないためコマンドを検査できず拒否"}}'
  fi
  exit 0
}

# 予期せぬ内部エラー発生時も fail-closed で拒否
trap 'deny "スクリプト内部エラーが発生したため安全のため拒否"' ERR

add_reason() {
  case "$REASONS" in
    *"$1"*) ;;
    *) REASONS="${REASONS:+$REASONS / }$1" ;;
  esac
}

# rm -r の対象がカレントディレクトリ外・全体を指すか
is_risky_rm_target() {
  case "$1" in
    /*|\~*|*..*|.|./|\$*|*\**) return 0 ;;
  esac
  return 1
}

check_rm() {
  local i=0 n=${#TOKENS[@]} t in_rm=0 rec=0 force=0 risky=0
  while [ $i -lt $n ]; do
    t="${TOKENS[$i]}"
    i=$((i + 1))
    if [ $in_rm -eq 0 ]; then
      case "$t" in rm|*/rm) in_rm=1 ;; esac
      continue
    fi
    case "$t" in
      --recursive) rec=1 ;;
      --force) force=1 ;;
      --*) ;;
      -*)
        case "$t" in *[rR]*) rec=1 ;; esac
        case "$t" in *f*) force=1 ;; esac
        ;;
      *) is_risky_rm_target "$t" && risky=1 ;;
    esac
  done
  [ $in_rm -eq 1 ] || return 0
  if [ $rec -eq 1 ] && [ $force -eq 1 ]; then
    add_reason "rm -rf（再帰+強制削除）を検知: 広範・不可逆な削除のため拒否。必要ならユーザーが手動で実行すること"
  elif [ $rec -eq 1 ] && [ $risky -eq 1 ]; then
    add_reason "rm -r でカレントディレクトリ外・全体を指す対象（絶対パス / ~ / .. / 変数 / ワイルドカード / .）を検知: 広範な削除のため拒否"
  fi
}

# commit のショートオプション群（-am / -nm 等）に指定の文字（a / n）が含まれるか。
# -m / -F / -c / -C / -t 以降の文字はその引数なので見ない。
commit_short_has() {
  local s="${1#-}" c
  while [ -n "$s" ]; do
    c="${s%"${s#?}"}"
    s="${s#?}"
    case "$c" in
      "$2") return 0 ;;
      m|F|c|C|t) return 1 ;;
    esac
  done
  return 1
}

# clean のショートオプション群（-fd 等）に -f が含まれるか。
clean_short_has_f() {
  local s="${1#-}" c
  while [ -n "$s" ]; do
    c="${s%"${s#?}"}"
    s="${s#?}"
    case "$c" in
      f) return 0 ;;
    esac
  done
  return 1
}

# [2026-11-01 ADD] checkout のショートオプション群（-qf 等）に -f が含まれるか。
# -b / -B 以降の文字はブランチ名の引数（-bfix 等）なので見ない。
checkout_short_has_f() {
  local s="${1#-}" c
  while [ -n "$s" ]; do
    c="${s%"${s#?}"}"
    s="${s#?}"
    case "$c" in
      f) return 0 ;;
      b|B) return 1 ;;
    esac
  done
  return 1
}

# [2026-11-01 ADD] 設定キー（または キー=値）が core.hooksPath か（キーは大文字小文字を区別しない）
is_hookspath_key() {
  case "$1" in
    [Cc][Oo][Rr][Ee].[Hh][Oo][Oo][Kk][Ss][Pp][Aa][Tt][Hh]|[Cc][Oo][Rr][Ee].[Hh][Oo][Oo][Kk][Ss][Pp][Aa][Tt][Hh]=*) return 0 ;;
  esac
  return 1
}

HOOKSPATH_REASON="core.hooksPath の設定・変更（git -c / --config-env / git config）を検知: フックを無効化・差し替えて安全検査を迂回するため拒否"

# TOKENS[$1] が git であるとき、そのサブコマンドと引数を検査する
check_git_at() {
  local i=$(($1 + 1)) n=${#TOKENS[@]} t sub="" rst_dot=0 rst_staged=0 rst_wt=0 br_del=0 br_force=0
  local cfg_key=0 cfg_read=0 cfg_verb="" add_end_opts=0 git_c_dir=""
  while [ $i -lt $n ]; do
    t="${TOKENS[$i]}"
    case "$t" in
      # [2026-11-01 ADD] git -c core.hooksPath=... / --config-env core.hooksPath=... はフック迂回
      -c|--config-env)
        if [ $((i + 1)) -lt $n ] && is_hookspath_key "${TOKENS[$((i + 1))]}"; then
          add_reason "$HOOKSPATH_REASON"
        fi
        i=$((i + 2)); continue ;;
      # [2026-11-24 ADD] -cVALUE 直結形式（例: -ccore.hooksPath=/dev/null）も検査
      -c?*)
        if is_hookspath_key "${t#-c}"; then
          add_reason "$HOOKSPATH_REASON"
        fi
        i=$((i + 1)); continue ;;
      --config-env=*)
        is_hookspath_key "${t#--config-env=}" && add_reason "$HOOKSPATH_REASON"
        i=$((i + 1)); continue ;;
      -C)
        if [ $((i + 1)) -lt $n ]; then
          git_c_dir="${TOKENS[$((i + 1))]}"
        fi
        i=$((i + 2)); continue ;;
      --git-dir|--work-tree|--namespace) i=$((i + 2)); continue ;;
      -*) i=$((i + 1)); continue ;;
    esac
    sub="$t"
    i=$((i + 1))
    break
  done

  while [ $i -lt $n ]; do
    t="${TOKENS[$i]}"
    i=$((i + 1))

    # 全 git サブコマンド共通のバイパス防止チェック
    case "$t" in
      --no-verify)
        add_reason "git の --no-verify（フックバイパス）を検知: 安全検査を迂回するため拒否"
        ;;
      --no-gpg-sign)
        add_reason "git の --no-gpg-sign（署名バイパス）を検知: 署名ポリシーを迂回するため拒否"
        ;;
    esac

    case "$sub" in
      push)
        case "$t" in
          --force|--force=*|--force-with-lease|--force-with-lease=*|--force-if-includes|+*)
            add_reason "git push の強制オプション（--force / -f / --force-with-lease / +refspec）を検知: リモート履歴を破壊するため拒否" ;;
          # [2026-11-01 ADD] リモートブランチの削除・ミラー（:branch は空のソースで削除する refspec）
          --delete|--mirror|:?*)
            add_reason "git push の削除・ミラー（--delete / -d / :branch / --mirror）を検知: リモートのブランチ・履歴を破壊するため拒否" ;;
          --*) ;;
          -*)
            case "$t" in *f*)
              add_reason "git push の強制オプション（--force / -f / --force-with-lease / +refspec）を検知: リモート履歴を破壊するため拒否" ;;
            esac
            case "$t" in *d*)
              add_reason "git push の削除・ミラー（--delete / -d / :branch / --mirror）を検知: リモートのブランチ・履歴を破壊するため拒否" ;;
            esac
            ;;
        esac
        ;;
      reset)
        case "$t" in --hard)
          add_reason "git reset --hard を検知: 未コミットの変更を不可逆に破棄するため拒否" ;;
        esac
        ;;
      clean)
        case "$t" in
          --force)
            add_reason "git clean -f / --force（未追跡ファイルの強制削除）を検知: 不可逆なファイル消失のため拒否" ;;
          --*) ;;
          -*)
            if clean_short_has_f "$t"; then
              add_reason "git clean -f / --force（未追跡ファイルの強制削除）を検知: 不可逆なファイル消失のため拒否"
            fi
            ;;
        esac
        ;;
      add)
        if [ $add_end_opts -eq 0 ]; then
          case "$t" in
            --)
              add_end_opts=1
              continue
              ;;
            -A|--all|-u|--update|--no-ignore-removal)
              add_reason "git add の一括ステージング（. / -A / --all / -u / ワイルドカード / ディレクトリ / pathspec）を検知: 個別パス指定ルール（rules/git_safety.md 2.7）違反のため拒否"
              continue
              ;;
            --pathspec-from-file|--pathspec-from-file=*)
              add_reason "git add の --pathspec-from-file（外部ファイル経由の一括ステージング）を検知: 個別パス指定ルール（rules/git_safety.md 2.7）違反のため拒否"
              continue
              ;;
            --*)
              continue
              ;;
            -*)
              case "$t" in *[Au]*)
                add_reason "git add の一括ステージング（. / -A / --all / -u / ワイルドカード / ディレクトリ / pathspec）を検知: 個別パス指定ルール（rules/git_safety.md 2.7）違反のため拒否" ;;
              esac
              continue
              ;;
          esac
        fi
        case "$t" in
          .|./|..|../|:*|*\**|*\?*|*\[*|*/)
            add_reason "git add の一括ステージング・範囲指定（. / ディレクトリ / pathspec マジック / ワイルドカード）を検知: 個別パス指定ルール（rules/git_safety.md 2.7）違反のため拒否" ;;
          *)
            if [ -d "$t" ] || { [ -n "$git_c_dir" ] && [ -d "$git_c_dir/$t" ]; }; then
              add_reason "git add のディレクトリ指定（${t}）を検知: 個別ファイルパス指定ルール（rules/git_safety.md 2.7）違反のため拒否"
            fi
            ;;
        esac
        ;;
      commit)
        case "$t" in
          --all)
            add_reason "git commit -a / -am / --all を検知: 個別パス指定ルール（rules/git_safety.md 2.7）違反のため拒否" ;;
          --*) ;;
          -*)
            if commit_short_has "$t" a; then
              add_reason "git commit -a / -am / --all を検知: 個別パス指定ルール（rules/git_safety.md 2.7）違反のため拒否"
            fi
            # [2026-11-01 ADD] -n は --no-verify の短縮形（フックバイパス）
            if commit_short_has "$t" n; then
              add_reason "git commit の -n（--no-verify の短縮形）を検知: 安全検査を迂回するため拒否"
            fi
            ;;
        esac
        ;;
      # [2026-11-01 ADD] 作業ツリー全体の破棄・ブランチ強制削除・stash 全消去
      checkout)
        case "$t" in
          # [2026-11-01 MOD] restore と同じ全体指定（:/ 等の pathspec マジック・ワイルドカード）を追加
          .|./|:*|*\**|*\?*|*\[*)
            add_reason "git checkout の全体指定（. / :/ / pathspec マジック / ワイルドカード）を検知: 未コミットの変更を不可逆に破棄するため拒否" ;;
          # [2026-11-01 ADD] -f / --force は未コミットの変更を破棄して切り替える
          --force)
            add_reason "git checkout -f / --force を検知: 未コミットの変更を不可逆に破棄するため拒否" ;;
          --*) ;;
          -*)
            if checkout_short_has_f "$t"; then
              add_reason "git checkout -f / --force を検知: 未コミットの変更を不可逆に破棄するため拒否"
            fi
            ;;
        esac
        ;;
      restore)
        case "$t" in
          # [2026-11-01 MOD] 全体指定に :/ 等の pathspec マジック（: で始まる。':(top)**' は
          # 正規化で括弧が区切られ : だけが残る）とワイルドカードを追加
          # [2026-11-01 MOD] ワイルドカードに ? と [ ]（'?' / '[ab]' / '[[:alpha:]]'）を追加
          .|./|:*|*\**|*\?*|*\[*) rst_dot=1 ;;
          --staged) rst_staged=1 ;;
          --worktree) rst_wt=1 ;;
          --*) ;;
          -*)
            # ショートオプション群（-SW 等）。-s 以降はソースの引数なので見ない
            case "${t%%s*}" in *S*) rst_staged=1 ;; esac
            case "${t%%s*}" in *W*) rst_wt=1 ;; esac
            ;;
        esac
        ;;
      branch)
        case "$t" in
          # [2026-11-01 ADD] -d と -f の組み合わせは -D と同じ強制削除
          --delete) br_del=1 ;;
          --force) br_force=1 ;;
          --*) ;;
          -*)
            case "$t" in *D*)
              add_reason "git branch -D（強制削除）を検知: 未マージのコミットを失うため拒否" ;;
            esac
            case "$t" in *d*) br_del=1 ;; esac
            case "$t" in *f*) br_force=1 ;; esac
            ;;
        esac
        ;;
      stash)
        case "$t" in clear)
          add_reason "git stash clear を検知: 退避した変更を全て失うため拒否" ;;
        esac
        ;;
      # [2026-11-01 ADD] git config で core.hooksPath を設定・変更するもの。
      # 読み取り（--get 系 / -l / --list / git config get・list）のみ通す。
      # 読み取りの明示が無いもの（git config core.hooksPath のみ等）は fail-closed で拒否する
      config)
        if is_hookspath_key "$t"; then
          cfg_key=1
        else
          case "$t" in
            --get|--get-all|--get-regexp|--get-urlmatch|--list|-l) cfg_read=1 ;;
            -*) ;;
            *) [ -n "$cfg_verb" ] || cfg_verb="$t" ;;
          esac
        fi
        ;;
      *) ;;
    esac
  done

  if [ "$sub" = "config" ] && [ $cfg_key -eq 1 ]; then
    case "$cfg_verb" in get|list) cfg_read=1 ;; esac
    [ $cfg_read -eq 1 ] || add_reason "$HOOKSPATH_REASON"
  fi

  # restore は --staged のみ（インデックスから外すだけ）なら作業ツリーを変えないので許可する
  if [ "$sub" = "restore" ] && [ $rst_dot -eq 1 ] && { [ $rst_staged -eq 0 ] || [ $rst_wt -eq 1 ]; }; then
    add_reason "git restore の全体指定（. / :/ / pathspec マジック / ワイルドカード）を検知: 未コミットの変更を不可逆に破棄するため拒否"
  fi
  if [ "$sub" = "branch" ] && [ $br_del -eq 1 ] && [ $br_force -eq 1 ]; then
    add_reason "git branch の削除+強制（-d -f / --delete --force / -df）を検知: -D と同じく未マージのコミットを失うため拒否"
  fi
}

# [2026-11-24 ADD] シェルの行継続（引用符外および二重引用符内の \<LF> / \<CRLF>）を
# 改行区切り化より先に連結する。単一引用符内のバックスラッシュはリテラルとして保持し、
# エスケープ済みバックスラッシュ（\\ の直後の改行）は行継続とみなさない。
join_line_continuations() {
  local rest="$1" out="" pre c q="" nc
  JOIN_OUT=""
  case "$rest" in
    *'\'$'\n'*|*'\'$'\r'*) ;;
    *) JOIN_OUT="$rest"; return 0 ;;
  esac
  while [ -n "$rest" ]; do
    if [ "$q" = "'" ]; then
      pre=${rest%%\'*}
      if [ "$pre" = "$rest" ]; then
        out="$out$rest"
        break
      fi
      out="$out$pre'"
      rest=${rest:$((${#pre} + 1))}
      q=""
      continue
    elif [ "$q" = '"' ]; then
      pre=${rest%%[\"\\]*}
    else
      pre=${rest%%[\'\"\\]*}
    fi
    if [ "$pre" = "$rest" ]; then
      out="$out$rest"
      break
    fi
    out="$out$pre"
    c=${rest:${#pre}:1}
    rest=${rest:$((${#pre} + 1))}
    case "$c" in
      "'")
        q="'"
        out="$out'"
        ;;
      '"')
        if [ "$q" = '"' ]; then q=""; else q='"'; fi
        out="$out\""
        ;;
      '\')
        if [ -z "$rest" ]; then
          out="$out\\"
          break
        fi
        nc=${rest:0:1}
        if [ "$nc" = $'\n' ]; then
          rest=${rest:1}
        elif [ "$nc" = $'\r' ] && [ "${rest:1:1}" = $'\n' ]; then
          rest=${rest:2}
        else
          out="$out\\$nc"
          rest=${rest:1}
        fi
        ;;
    esac
  done
  JOIN_OUT="$out"
  return 0
}

# [2026-11-01 ADD] commit メッセージ本文の保護（本文中の -n / --no-verify 等の誤検知防止）
# コマンドを引用符の外の ; & | ( ) 改行で区間に分け、「git commit」で始まる区間の
# -m / -m"本文" / --message 本文 / --message=本文 の本文だけを MSG に置き換えて出力する。
# 次の場合は置換せず元の文字列を返し、従来どおり全体を検査する（fail-closed）:
#   - コマンド全体に $( / バッククォート / ${ / <( / >( がある（本文が実行されうる）
#   - 引用符が閉じていない、末尾がバックスラッシュ
#   - 引用符の外に語の先頭の #（コメント開始）がある
# 本文の引用符外に $ * ? [ { } がある語（分割・展開されうる）は置換しない。
# 二重引用符内の $USER のような単純な変数展開は本文として扱う。
MASK_WORDS=()
MASK_SAFE=()

mask_flush_segment() {
  local nw=${#MASK_WORDS[@]} j=2 k w ch rest
  if [ "$nw" -ge 2 ] && [ "${MASK_WORDS[0]}" = "git" ] && [ "${MASK_WORDS[1]}" = "commit" ]; then
    while [ $j -lt "$nw" ]; do
      w="${MASK_WORDS[$j]}"
      case "$w" in
        --) break ;;
        --message=*)
          [ "${MASK_SAFE[$j]}" -eq 1 ] && MASK_WORDS[$j]="--message=MSG"
          ;;
        --message)
          if [ $((j + 1)) -lt "$nw" ] && [ "${MASK_SAFE[$((j + 1))]}" -eq 1 ]; then
            MASK_WORDS[$((j + 1))]="MSG"
          fi
          j=$((j + 1))
          ;;
        --*) ;;
        -?*)
          # ショートオプション群: m の後ろ（または次の語）が本文。F c C t の後ろはその引数
          k=1
          while [ $k -lt ${#w} ]; do
            ch="${w:$k:1}"
            rest="${w:$((k + 1))}"
            case "$ch" in
              m)
                if [ -n "$rest" ]; then
                  [ "${MASK_SAFE[$j]}" -eq 1 ] && MASK_WORDS[$j]="${w:0:$((k + 1))} MSG"
                elif [ $((j + 1)) -lt "$nw" ]; then
                  [ "${MASK_SAFE[$((j + 1))]}" -eq 1 ] && MASK_WORDS[$((j + 1))]="MSG"
                  j=$((j + 1))
                fi
                break
                ;;
              F|c|C|t)
                [ -n "$rest" ] || j=$((j + 1))
                break
                ;;
              [A-Za-z]) ;;
              *) break ;;
            esac
            k=$((k + 1))
          done
          ;;
      esac
      j=$((j + 1))
    done
  fi
  if [ "$nw" -gt 0 ]; then
    MASK_OUT="$MASK_OUT${MASK_WORDS[*]}"
  fi
  MASK_WORDS=()
  MASK_SAFE=()
  return 0
}

# 引数のコマンド文字列を走査し、MASK_OUT に結果を入れる
mask_commit_messages() {
  local s="$1" n i=0 c q="" word="" has_word=0 wsafe=1
  MASK_OUT=""
  case "$s" in
    *'$('*|*'`'*|*'${'*|*'<('*|*'>('*) MASK_OUT="$s"; return 0 ;;
  esac
  n=${#s}
  while [ $i -lt "$n" ]; do
    c="${s:$i:1}"
    i=$((i + 1))
    if [ "$q" = "'" ]; then
      word="$word$c"
      [ "$c" = "'" ] && q=""
      continue
    fi
    if [ "$q" = '"' ]; then
      word="$word$c"
      if [ "$c" = '\' ]; then
        [ $i -lt "$n" ] || { MASK_OUT="$s"; return 0; }
        word="$word${s:$i:1}"
        i=$((i + 1))
      elif [ "$c" = '"' ]; then
        q=""
      fi
      continue
    fi
    case "$c" in
      "'"|'"')
        q="$c"; word="$word$c"; has_word=1 ;;
      '\')
        [ $i -lt "$n" ] || { MASK_OUT="$s"; return 0; }
        word="$word$c${s:$i:1}"; has_word=1
        i=$((i + 1)) ;;
      ' '|$'\t'|';'|'&'|'|'|'('|')'|$'\n'|$'\r')
        if [ $has_word -eq 1 ]; then
          MASK_WORDS+=("$word")
          MASK_SAFE+=("$wsafe")
        fi
        word=""; has_word=0; wsafe=1
        case "$c" in
          ' '|$'\t') ;;
          *) mask_flush_segment; MASK_OUT="$MASK_OUT$c" ;;
        esac
        ;;
      # [2026-11-01 ADD] 引用符外の語の先頭の # はコメント開始。コメントは改行で終わり、
      # 後続行がコマンドとして実行されうるため、本文の置換を一切しない（fail-closed）
      '#')
        if [ $has_word -eq 0 ]; then
          MASK_OUT="$s"
          return 0
        fi
        word="$word$c" ;;
      '$'|'*'|'?'|'['|'{'|'}')
        word="$word$c"; has_word=1; wsafe=0 ;;
      *)
        word="$word$c"; has_word=1 ;;
    esac
  done
  if [ -n "$q" ]; then
    MASK_OUT="$s"
    return 0
  fi
  if [ $has_word -eq 1 ]; then
    MASK_WORDS+=("$word")
    MASK_SAFE+=("$wsafe")
  fi
  mask_flush_segment
  return 0
}

# [2026-11-01 ADD] コマンド置換・プロセス置換の置換（区切り処理が ) で区切るため、
# git push $(echo origin) -f の -f のように置換の後ろの引数が git から切り離される穴の対策）
# $(...) / `...` / <(...) / >(...) を __SUBST__ に置き換えた文字列を SUBST_OUT に入れる。
# 置換が無い場合と、判断できない場合（括弧・バッククォート・置換内の引用符が閉じていない、
# 入れ子が SUBST_MAX_DEPTH を超える、バッククォート内に \ や置換内にバッククォートがある）は
# 空にする（呼び出し側は元の文字列だけを従来どおり検査する。fail-closed）。
# 置換の中身は実行されるため、呼び出し側は元の文字列の検査も必ず併せて行う。
SUBST_MAX_DEPTH=3

mask_substitutions() {
  local rest="$1" out="" pre body inner r c depth q found=0
  SUBST_OUT=""
  case "$rest" in
    *'$('*|*'`'*|*'<('*|*'>('*) ;;
    *) return 0 ;;
  esac
  # 1 文字ずつではなく、次の特殊文字までをパターン除去で読み飛ばす（長いコマンドでの速度対策）
  while [ -n "$rest" ]; do
    pre=${rest%%[\$\`\<\>]*}
    out="$out$pre"
    rest=${rest:${#pre}}
    case "$rest" in
      '') ;;
      '`'*)
        body=${rest:1}
        inner=${body%%\`*}
        if [ "$inner" = "$body" ]; then return 0; fi
        case "$inner" in *\\*) return 0 ;; esac
        out="${out}__SUBST__"; found=1
        rest=${body:$((${#inner} + 1))}
        ;;
      '$('*|'<('*|'>('*)
        r=${rest:2}; depth=1; q=""
        while [ $depth -gt 0 ]; do
          if [ "$q" = "'" ]; then
            pre=${r%%\'*}
          elif [ "$q" = '"' ]; then
            pre=${r%%[\"\\\`]*}
          else
            pre=${r%%[\(\)\'\"\\\`]*}
          fi
          if [ "$pre" = "$r" ]; then return 0; fi
          c=${r:${#pre}:1}
          r=${r:$((${#pre} + 1))}
          case "$c" in
            "'") if [ -z "$q" ]; then q="'"; else q=""; fi ;;
            '"') if [ -z "$q" ]; then q='"'; else q=""; fi ;;
            '\') r=${r:1} ;;
            '`') return 0 ;;
            '(')
              depth=$((depth + 1))
              if [ $depth -gt $SUBST_MAX_DEPTH ]; then return 0; fi
              ;;
            ')') depth=$((depth - 1)) ;;
          esac
        done
        out="${out}__SUBST__"; found=1
        rest=$r
        ;;
      *) out="$out${rest:0:1}"; rest=${rest:1} ;;
    esac
  done
  if [ $found -eq 1 ]; then SUBST_OUT="$out"; fi
  return 0
}

check_git() {
  local i=0 n=${#TOKENS[@]}
  while [ $i -lt $n ]; do
    # [2026-11-01 MOD] 実行ファイル名は大文字小文字を区別しない（大文字小文字を区別しない
    # ファイルシステムでは GIT でも git が起動する）。サブコマンドは従来どおり区別する
    case "${TOKENS[$i]}" in [Gg][Ii][Tt]|*/[Gg][Ii][Tt]) check_git_at "$i" ;; esac
    # [2026-11-01 ADD] 環境変数（GIT_CONFIG_KEY_n / GIT_CONFIG_PARAMETERS）での core.hooksPath 指定
    case "${TOKENS[$i]}" in
      GIT_CONFIG_*=*[Cc][Oo][Rr][Ee].[Hh][Oo][Oo][Kk][Ss][Pp][Aa][Tt][Hh]*) add_reason "$HOOKSPATH_REASON" ;;
    esac
    i=$((i + 1))
  done
}

command -v jq >/dev/null 2>&1 || deny "jq が見つからないためコマンドを検査できず拒否"

INPUT="$(cat)" || deny "フック入力を読み取れないため拒否"
printf '%s' "$INPUT" | jq -e 'type == "object"' >/dev/null 2>&1 \
  || deny "フック入力の JSON を解析できないため拒否"

CMD="$(printf '%s' "$INPUT" | jq -r '.tool_input.command // "" | if type == "string" then . else tostring end' 2>/dev/null)" \
  || deny "tool_input.command を取得できないため拒否"

[ -n "$CMD" ] || exit 0

# 正規化: 行継続を連結したうえで改行をコマンド区切りに揃え、引用符とバックスラッシュを除去し
# （bash -c '...' や \rm も検査できるようにする）、区切り文字で 1 行 1 コマンドに分割する
# [2026-11-01 MOD] commit メッセージ本文の置換は mask_commit_messages に限定する
# （git commit で始まる区間のみ。置換条件は関数のコメントを参照）。
# 走査はバイト単位で行う（区切り文字は ASCII のみのため、マルチバイト文字を壊さない）。
PRE="$(LC_ALL=C; join_line_continuations "$CMD" && mask_commit_messages "$JOIN_OUT" && printf '%s' "$MASK_OUT")" \
  || deny "コマンドの前処理に失敗したため安全のため拒否"
# [2026-11-01 ADD] 置換を __SUBST__ にした文字列も改行で連結して検査する（元の文字列の検査は残す）。
# 本文の置換の後に行う（置換があれば本文の置換はされないため、本文も検査され拒否側に倒れる）
SUB="$(LC_ALL=C; mask_substitutions "$PRE" && printf '%s' "$SUBST_OUT")" \
  || deny "コマンド置換の解析に失敗したため安全のため拒否"
if [ -n "$SUB" ]; then
  PRE="$PRE"$'\n'"$SUB"
fi
NORM="$(LC_ALL=C; printf '%s\n' "$PRE" \
  | tr '\r\n' ';;' \
  | sed -e "s/[\"'\\\\]//g" \
  | tr ';&|(){}`' '\n')" \
  || deny "コマンドの正規化に失敗したため安全のため拒否"

while IFS= read -r SEG || [ -n "$SEG" ]; do
  read -r -a TOKENS <<< "$SEG"
  [ ${#TOKENS[@]} -gt 0 ] || continue
  check_rm
  check_git
done <<< "$NORM"

[ -z "$REASONS" ] || deny "$REASONS"
exit 0
