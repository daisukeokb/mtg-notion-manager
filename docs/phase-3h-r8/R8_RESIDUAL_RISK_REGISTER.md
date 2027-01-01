# Phase 3H-R8a Residual Risk Register

R7の登録簿(`docs/phase-3h-r7/R7_RESIDUAL_RISK_REGISTER.md`)のBlocker B-G1・B-D1・B-C23・B-RBと各リスクは、R8aでは解消していない。R8aは、B-D1を解消するための部品(schema 3、観測、lock、builder)を合成環境で用意しただけで、G2はUNVERIFIEDのまま。

- Owner(全件): リポジトリ所有者。Acceptance authority(全件): 人間の承認者。

| Risk ID | 内容 | 根拠 | 残余の重大度 | Cutover blocker | 次の対応 |
|---|---|---|---|---|---|
| R8-1 | manifest生成時のtrust on first use。生成時点の状態が侵害されていれば、記録したhashも侵害された状態を固定する | 設計上 | major | Yes(B-D1の一部) | gate実行の直後(3600秒以内)に生成し、hashをsessionの外に記録する |
| R8-2 | 検証器は自分を保証できない(自己hashは「生成時から不変」だけを示す)。mainへのreviewが技術的に強制されない | B-G1、G7 FAIL | major | Yes(B-G1) | clean cloneから実行し、承認済みcommitのblobと人がsha256を照合する |
| R8-3 | 観測は本番interpreterを起動する(起動時のcodeが実行される) | 設計上 | minor | No | bootstrap PASSの後だけ、sandbox内だけで起動する(R8b、A7の承認) |
| R8-4 | `sandbox-exec` はAppleが非推奨とする仕組み | R7から継続 | minor | No | 使えなくなればBLOCKED(fail closed)。代替の検討 |
| R8-5 | 観測値は観測対象のinterpreter自身が報告する(改変されたinterpreterは偽れる) | 設計上 | minor | No | interpreterのhash固定(manifest)とgate 4の検証が前提。観測は整合の確認で、証明ではない |
| R8-6 | 依存distributionのfile内容は、manifest生成時に固定する(install時の `--require-hashes` がPyPIのhashとの対応を担う。installed fileはwheelのbyte列そのものではない) | 設計上 | minor | No | builderの実行記録(lockのhash)を承認記録に残す |
| R8-7 | native依存の検査は、load commandの名前の解決、`LC_DYLD_ENVIRONMENT` の拒否、`LC_LOAD_DYLINKER` の固定(独立監査F7の修正)まで。code署名、`dlopen` による動的な読み込みは対象外 | Mach-O検査の範囲 | minor | No | 観測でnative extensionの出所を確認(import時のもの)。範囲外は記録 |
| R8-8 | gate reportは利用者のpathを含むためcommitしない。manifestは絶対pathでそれを参照する | 設計上 | info | No | 証跡にはgateの `--export-evidence`(匿名化)を使う |
| R8-9 | Python 3.9では4件をskip(`sys.flags.safe_path`、lockと異なるversion) | 実測 | info | No | 本番は3.14。3.14では全件実行 |
| R8-10 | sandboxの結合testはmacOSだけ。CI(Linux)ではskip | 実測 | minor | No | macOSのローカル実行の結果を証跡にする |
| R8-11 | Stacked PR: R8aはR7のhead `4c8eeec` を基準にする。R7が変われば依存を再評価する | branch戦略 | info | No | R7のhead変更時に差分とtestを再確認 |
| R8-12 | R7の監査済みcode(`cutover_readiness.py`)の構造を変更した(2つの関数への切り出し) | 実装 | minor | No | R7の260件をそのままPASS、mutation 1件(`home` の照合)をkilled。独立監査の対象に含める |
| R8-13 | scriptsはmypyの対象外(CIのmypyは `src/` とgeneration workspaceのpackageだけ)。2026-11-29に個別に実測(mypy 1.19.1、pyprojectの設定のまま): `runtime_attestation.py` 19件、`startup_observation.py` 6件、`derive_runtime_lock.py` 1件、`setup_production_venv.py` 0件。全件を確認し、すべて誤検知(sibling moduleの動的な読み込みによる `valid-type`/`attr-defined` 17件、先に検査済みのNone(`Match`・module origin)の絞り込みを追えない6件、dict literalの推論2件、`tomllib` のfallback 1件、計26件)。R8で変更した `cutover_readiness.py` 1件・`lock_dependencies.py` 2件はR7の `4c8eeec` と同じ(R8による増加なし) | 実測 | info | No | CIの対象にするには`TYPE_CHECKING` でのimportと数か所の型注釈が必要(4 file、数十行の見込み)。CIの変更を伴うため別承認 |
| R8-14 | `Config.load()` は引数なしの `load_dotenv()` を呼ぶ。`PYTHON_DOTENV_DISABLED=1` が無いと、本番venvの祖先(HOMEを含む)の `.env` が読まれ、未設定の変数が追加される(実測) | `tests/test_r8_dotenv_discovery.py` | major | Yes(B-C23の一部) | 起動方法の承認時に変数の設定を必須にする(launch planと観測は設定済み) |
| R8-15 | 本番venvにpip(`ci-pip-lock.txt` で固定)が含まれる。起動時には読み込まれない | 設計上 | info | No | 必要なら後でpipを除く方法を検討 |
| R8-16 | wheelのdist-info(METADATA等)はsource commitに結び付かない。wheelのbuildの再現性は未確認 | 設計上 | minor | No | METADATAはinstall済みfileとwheelのhash一致だけを確認 |
| R8-17 | 観測のcanary(HOME以下の既存file)の選び方は運用者に依存する | 設計上 | info | No | R8bの手順で、canaryの条件(HOME以下、rootの外、通常file)を検査する(実装済み) |
| R8-18 | R8aの作業中、誤ったpath(リポジトリの外)へのWrite 1件が権限不足で失敗した。何も作成されていないことを確認した | governance exception | info | No | なし |
| R8-19 | 同期フォルダの判定は名前による推定(Google Drive・iCloud・Dropbox・OneDrive・Box等、HOMEの `Desktop`・`Documents`)。未知の同期clientや、別の名前の同期先は検出できない | 独立監査F6 | minor | No | R8bで本番venvの場所を人が確認する(計画step 4) |
| R8-20 | 観測値は観測対象のprocess(interpreterとapplication code)が出力する。改変されたcodeは偽の観測行を出して終了できる | 独立監査F8 | minor | No | 観測はhash固定とbootstrap PASSの後の整合確認で、証明ではないと明記 |
| R8-21 | 観測後の再走査は内容の比較(identityは比較しない)。manifest・lockは再確認しない(検証器のsha256は再確認する) | 独立監査F9 | info | No | 観測の直前にbootstrapを同じprocessで実行する(`startup_observation.py` のCLI) |
| R8-22 | 本番venvのbuilderは、pipのbootstrap後のversion確認を省いた(R5のbuilderにはある)。manifestの `distributions` の比較で検出される | 独立監査F10 | info | No | なし |
| R8-23 | 所有関係の検査は、`RECORD` がfileを主張していることと、そのhashだけを見る(どのdistributionのdirectoryかは問わない)。site-packagesの外(`bin/` 等)の `RECORD` の行は存在だけを確認する。`RECORD` 自体は生成時に固定(trust on first use) | 第2回独立監査info 3 | info | No | treeの完全な一覧とlockのhashで補う。CLIは `-m` で起動し `bin/` のscriptを使わない |
| R8-24 | 検証時のsource commitとの結び付きは、検証器のcheckoutの `.git/HEAD` の文字列と、wheel = checkoutのfile。git objectの検証は、生成時に運用者が作るlistingを通じてだけ。`.git` がsymlinkのdirectoryでも受け付ける | 第2回独立監査info 4 | info | No | clean cloneの作成手順(R8b step 1)と、人による検証器のsha256の照合 |
| R8-25 | gate 5の `executable_prefix_base` が相対pathでも、検証器のcwdを基準に `realpath` で解決して受け付けていた(手作りや `--export-evidence` の `~/...` のreportで、cwdを選べばPASS)。NUL文字は`ValueError` で異常終了した(FAILではない)。観測のmodule originのNUL文字も同じ。第4回独立監査で同じ種類を2件追加: 承認済みmanifestの `runtime_root` のNUL文字(treeの走査で `ValueError`)、観測の `events` の文字列以外の要素(`TypeError`)。第5回独立監査でさらに1件: 深く入れ子になったJSON(gate report、manifest、観測の行、sandboxのprobeの出力)で `json.loads` が `RecursionError` を送出(`ValueError` ではない)。いずれもPASSにはならない | 第3回独立監査info、第4回独立監査minor 2件、修正前の実測(`tests/test_r8_runtime_attestation.py::test_gate5_base_prefix_must_be_an_absolute_path`、`tests/test_r8_startup_observation.py::test_startup_mismatches_fail[nul_origin]`) | info(解消済み) | No | `f1e63b1` で絶対pathとNUL文字なしを要求(gateが記録する `sys.base_prefix` は常に絶対path)。`4547990` でmanifestのpathのNUL文字と、文字列以外のeventを拒否。`ab3f69e` で4か所の `RecursionError` をFAIL/BLOCKEDにする。**訂正(2026-12-31、第6回独立監査m-1): 「`direct_url.json` は64 KiBの上限のため届かない」という以前の記述は誤り**。R8bが使う `/usr/bin/python3`(3.9.6)では約1100段で、3.14.10でも閉じていない65536段で `RecursionError` になる。`48506ab` で、信頼できないJSONの読み込みを `load_json()` 1つにまとめ(深い入れ子、単独surrogate、UTF-8以外をすべて拒否)、観測processのUTF-8以外の出力と、objectでない `dir_info` もFAILにした(同監査m-2〜m-4。いずれも修正前もPASSにはならない)。`48506ab` は `gate_report` のpathのNUL文字を再び `ValueError` の異常終了にしていた(第7回独立監査n-1、PASSにはならない)。`a5014e1` で修正 |
| R8-26 | stacked PRではCIが自動では走らない(`ci.yml` はmainへのpushとPRと `workflow_dispatch` だけ)。R8aのheadのCIは手動実行の承認が必要 | 実測(`.github/workflows/ci.yml`) | minor | No | `workflow_dispatch` をR8a branchに対して実行する(承認後)。結果はR8bの前提条件 |
| R8-27 | R7の `scripts/cutover_readiness.py`(schema 2の検証器)の `json.loads` 2か所(402行・650行)も、`except` に `RecursionError` を含まない。R8aでは変更していない(R7の監査済みcode)。2026-12-31に実測: 読み取り上限内の200 KBの入力(100000段)で、2か所とも `RecursionError` の異常終了になる(PASSにはならない) | 第5回独立監査M-1の調査 | info | No | R7のcodeの変更として別に判断する |
| R8-28 | 第6回独立監査のinfo(未修正): `generate` で、破損したwheelは `BadZipFile`、UTF-8でないlockは `UnicodeDecodeError` の異常終了になる(manifestは作られない)。`wheel_name` の末尾の改行1つと、`sys.flags` のbool/floatを同値として受け付ける。FIFOをreportやmanifestに渡すと待ち続ける可能性(コードの読解のみ、未実測) | 第6回独立監査i-2〜i-5 | info | No | 入力はR8bの運用者が直前に作るfile。別の作業で判断する |
| R8-29 | Python 3.14では、JSONを解析できる深さがstackの大きさで変わり、解析できても `repr()` で表示できない深さがある。`startup_observation.py` はその値をmessageに入れる箇所で `RecursionError` の異常終了になった(PASSにはならない。3.9.6では再現しない)。同じ原因でCI run 53131492686のテスト1件が失敗した(拒否理由の違い) | 第9回独立監査d-1、CI run 53131492686、修正前の実測 | minor(解消済み) | No | `29be7d5` で、`load_json()` が配列とobjectの入れ子100段超を解析前に拒否する(実gate reportの最大は12段)。R7の `json.loads` 2か所は対象外(R8-27) |
