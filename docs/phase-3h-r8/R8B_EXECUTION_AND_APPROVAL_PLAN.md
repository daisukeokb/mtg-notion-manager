# Phase 3H-R8b Execution & Approval Plan

R8bは、R8aの部品を実環境で一度だけ使い、B-D1(G2)を解消できるかを確かめる作業。**本文書は計画で、R8bの実行承認ではない。** 各stepは、表の承認が記録されるまで実行しない。Notionには接続しない。本番の認証情報は使わない。既存の `.venv`・`.venv-py314-r5`・runtimeは変更しない。Production Cutoverは行わない。

## 1. 前提条件

- R8aのPR(R7 branchへのstacked PR)のheadが独立監査済みで、CIがPASSしていること。R8bで使うcommit(以下「承認済みcommit」)を人間が決める。
- R7 PR #52の扱い(merge・待機)を人間が決める。R8bの実行には、R7のmergeは必須ではない(承認済みcommitのclean cloneを使う)。
- 作業directoryは、同期フォルダとリポジトリの外に置く。場所を分ける: clean clone は `~/.local/share/mtg-notion-manager/r8b/<commit>/clone`、wheel・listing・report・manifestは `~/.local/share/mtg-notion-manager/r8b/<commit>/` の直下、本番venvは `~/.local/share/mtg-notion-manager/venvs/prod-<commit>`(cloneの中に置くと、リポジトリ内としてFAILになる)。
- 作業tree(同期フォルダ内の元のcheckout)は、承認済みcommitをcheckoutした状態にする(gate reportの `metadata.commit` は `source_commit` と一致しなければFAIL)。

## 2. 手順と承認

| Step | 内容 | 起動するもの | 書き込む場所 | 承認 |
|---|---|---|---|---|
| 0 | live Git state、R7・R8aのPR・CI、`.claude/settings.json` の保全を確認 | git、gh(読み取り) | なし | 不要(読み取り) |
| 1 | 承認済みcommitのclean clone(`git init` + `git fetch --depth=1` + checkout)を作業directoryに作り、`scripts/` の検証器3つのsha256を、`git show <commit>:scripts/<name>` のsha256と人が照合する | git | 作業directory | **A-R8b-1**: clone先と承認済みcommit |
| 2 | Cutover Safety Gateを最初から実行し、reportを書く: archiveを新しい空のdirectoryに取得し(`gh release download`)、**元の作業tree**(gate 5〜8が確認する `.venv-py314-r5`・`.venv` がある場所)で `/usr/bin/python3 -I -B scripts/verify_cutover_gate.py --archive <archive> --report <report>`。shellの `HOME` はaccountのhomeのまま(gate 5が記録するruntimeがmanifestの `runtime_root` と一致しなければFAIL)。gate scriptのsha256はclean cloneのものと一致すること(`check_gate_report` が確認) | system Python、gate 4のsandbox内のinterpreter、gate 5〜8で既存venvのinterpreter(読み取りの確認) | 一時directory、report | **A-R8b-2**(= R8計画のA4): gateの実行。archive取得のnetwork接続を含む |
| 3 | wheelを作る: clone内で `<開発venvのpython> -I -B -m pip wheel --no-deps --no-build-isolation --no-index --no-cache-dir -w <dist> <clone>`。source listing: `git -C <clone> ls-tree -r HEAD -- src/mtg_notion_manager > <listing>`。wheelのsha256を記録する | 開発venvのpip・hatchling(既存venvは変更しない。build用の一時fileはclone内) | dist、listing | **A-R8b-3**: wheelのbuild |
| 4 | 本番venvの場所が同期フォルダでないことを人が確認する(判定は名前による推定、R8-19)。本番venvを作る: `<runtimeのpython3.14> -I -B <clone>/scripts/setup_production_venv.py <新しいvenv> --wheel <wheel> --wheel-sha256 <記録した値>`(最初に `--dry-run`) | runtimeのinterpreter(gate 1〜4のPASS後)、本番venvのpip | 新しいvenv(既存のものは変更しない) | **A-R8b-4**(= A3): 新しいvenvの作成。pip wheelとlockの依存のPyPIからの取得を含む |
| 5 | manifestを生成する(step 2のgate終了から3600秒以内): `/usr/bin/python3 -I -B <clone>/scripts/runtime_attestation.py generate --runtime <gateが検証するruntime(RUNTIME_DIR/python。それ以外はFAIL)> --venv <新しいvenv> --wheel <wheel> --source-commit <commit> --source-listing <listing> --gate-report <report> --out <manifest>`。結果は `GENERATED_NOT_APPROVED` とsha256 | system Python | manifest | **A-R8b-5**: 生成 |
| 6 | 人間がmanifestのsha256を、このmachineのsessionが書き込めない場所に記録する | — | (sessionの外) | **A-R8b-6**(= H4): 記録先 |
| 7 | bootstrap: `/usr/bin/python3 -I -B <clone>/scripts/runtime_attestation.py bootstrap --manifest <manifest> --manifest-sha256 <記録した値> --python <新しいvenv>/bin/python3.14`。PASSであること(UNVERIFIEDはPASSではない) | system Python | なし | 不要(読み取り)。ただしstep 6の後に限る |
| 8 | startup observation: `/usr/bin/python3 -I -B <clone>/scripts/startup_observation.py --manifest <manifest> --manifest-sha256 <記録した値> --python <新しいvenv>/bin/python3.14 --home-canary <HOME以下の既存file> --work <新しい空のdirectory>` | sandbox内の本番interpreter(bootstrap PASS後だけ) | なし(sandboxで書き込み禁止) | **A-R8b-7**(= A7): 本番interpreterのsandbox内での起動 |
| 9 | 証跡: gate reportは `--export-evidence` で匿名化して保存。manifestのsha256・bootstrapと観測の結果・各sha256を、匿名化して `docs/evidence/` に記録 | system Python | リポジトリ(新しいbranch) | **A-R8b-8**: 証跡のcommit・push |
| 10 | G2の再評価: bootstrap・観測がPASSで、provenance(R7-6)を人間が受け入れた場合に限り、G2をPASSにできる | — | — | **H2**(provenanceの受け入れ) |

## 3. 停止条件

- いずれかのstepの結果がPASS以外(FAIL・BLOCKED・UNVERIFIED)。その場で止め、修正や再試行はしない(再実行はstep 2から)。
- step 1のsha256の照合が一致しない。
- step 2の終了からstep 5までが3600秒を超えた(step 2からやり直す)。
- 本番の認証情報・`.env`・Notionへの接続が必要になった。
- 既存の `.venv`・`.venv-py314-r5`・runtimeに変更が必要になった、または前後のsnapshotが一致しない。
- `sandbox-exec` が使えない(観測を隔離なしで行わない)。

## 4. 切り戻し

- 本番venv・manifest・wheel・作業directoryは新しく作ったものだけで、削除すれば元に戻る(削除は人間の指示による)。既存のvenv・runtime・`.env` には触れない。
- R8bはCLIを起動せず、Notionに接続しないため、外部状態の切り戻しは発生しない。

## 5. R8bで解消しないもの

- B-G1(G7 FAIL): GitHubのreviewの強制、または補償統制の受け入れ(H1)。
- B-C23: 実際のCLIの起動方法(手動の `env -i` か、実行可能なlauncherか)の承認(H5)。R8-14により、`PYTHON_DOTENV_DISABLED=1` の設定を必須にする。
- B-RB: Notion側の復旧手段の確認(H6)。
- G10: H1〜H7の判断。Production Cutover Authorization(H9)は別の承認記録。

## 6. 準備状況の確認(2026-11-29、読み取りのみ。R8bの実行承認ではない)

- 承認済みcommitの候補は、R8-25の修正(`f1e63b1`・`4547990`・`ab3f69e`・`48506ab`・`a5014e1`)とR8-29の修正(`29be7d5`)を含むR8aのheadに限る(`f1e63b1` より前はgate 5の相対pathを受け付ける。それ以降で `a5014e1` より前は、不正な入力の一部がFAILではなく異常終了になる)。
- 本番venv・clone・作業directoryの予定の場所(`~/.local/share/mtg-notion-manager/venvs/prod-<commit>`、`.../r8b/<commit>/clone`、`.../r8b/<commit>/`)は、検証器の場所の規則(同期フォルダ・リポジトリ内)で問題0件。どれもまだ存在しない。同期フォルダの判定は名前による推定なので、step 4の人による確認は残る(R8-19)。
- gateが検証するruntime(`RUNTIME_DIR/python`)は存在し、同期フォルダではない。
- `/usr/bin/sandbox-exec` は存在する(macOS 26.3.1)。開発用interpreterでのsandboxの結合testはPASS。本番interpreterでの観測は未実施(step 8)。
- 未決定: R8aのheadのCI(R8-26)、承認済みcommit、manifestのsha256の記録先(A-R8b-6)、runtimeのprovenanceの受け入れ(H2)、A-R8b-1〜8の各承認。
