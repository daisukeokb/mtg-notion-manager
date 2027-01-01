# Phase 3H-R8 Architecture(R8a: 実装と合成環境での検証)

**R8a = 実装・合成テスト・監査。実runtimeのAttestationは未実施(R8bで別承認)。G2 = UNVERIFIED、G7 = FAIL、G10 = BLOCKED のまま。MERGE NOT AUTHORIZED。PRODUCTION CUTOVER NOT AUTHORIZED。**

## 1. 方針

R7の `verify_bootstrap` は、runtime・venv・アプリケーションのsource(`app_root`)の3つのtreeを検査する。R7の読み取り確認で、開発用venv `.venv-py314-r5` のeditable installの `.pth` 2件が、同期フォルダ(Google Drive)内のcheckout(`src/` と `tools/generation_workspace`)を指していることが分かった。同期clientは利用者の操作なしにfileを変更できるため、この構成は本番候補にしない。

R8では本番候補を次の構成にする。

- 承認済みcommitから作った**通常のwheel**(`mtg_notion_manager-<version>-py3-none-any.whl`)をinstallした、**新しい本番専用venv**。
- 依存は**runtime-only lock**(`requirements/prod-lock.txt`)だけ。
- venvは同期フォルダとリポジトリの外(例: `~/.local/share/mtg-notion-manager/venvs/`)に置く。
- `.pth`、editable install、compiled cache(`__pycache__`)を置かない(`--no-compile`、`-I -B`)。

アプリケーションのcodeはvenvのtreeの一部になるため、schema 3のtreeは `runtime` と `venv` の2つで、`app_root` は存在しない。既存の `.venv`・`.venv-py314-r5`・runtimeは変更しない。

## 2. 構成要素と再利用

| 構成要素 | file | R7からの再利用 | 新規 |
|---|---|---|---|
| Manifest generator / verifier(schema 3) | `scripts/runtime_attestation.py` | `walk_tree`・`compare_tree`・`read_pinned`・`fold`・`name_problems`・`check_runtime_layout`・`check_startup_paths`・`injected_variables`(`cutover_readiness.py` から読み込む) | source commit・wheel・lock・gate report・verifierの対応付け、`.pth`/editable/cacheの拒否、同期フォルダ・リポジトリ内の拒否、Mach-Oのload commandの検査 |
| Startup observation | `scripts/startup_observation.py` | `Check`・`overall`、`verify_cutover_gate.py` と同じ `sandbox-exec` の方式(profileは別) | sandbox内での `sys.path`・`sys.flags`・module出所の観測と比較 |
| Runtime-only lock | `requirements/prod-lock.txt`、`scripts/derive_runtime_lock.py` | `lock_dependencies.target_closure`(引数 `environment` を追加。既定値は従来どおり) | 本番target(CPython 3.14.10 / macOS arm64)のmarkerで評価した完全なclosure。pin・hashは `ci-lock.txt` から逐語的に複製 |
| Production venv builder | `scripts/setup_production_venv.py` | `setup_local_venv.py` の関数(pip wheelのhash検証、`run`、`check_target` 等)を変更せずに使う | wheelのsha256照合、`--no-compile`・`--no-cache-dir`・`-I -B` |

R7のコードへの変更は2点だけ。

- `cutover_readiness.py`: `verify_bootstrap` の中にあったruntime layoutの検査と、起動pathの検査を、`check_runtime_layout()`・`check_startup_paths()` に切り出した。検査の内容・順序・messageは同じで、R7の260件のtestは変更せずに全件PASSする。
- `lock_dependencies.py`: `target_closure()`・`_applies()` に省略可能な `environment` を追加した。省略時はCIのtargetのままで、`ci-lock.txt` の生成結果は変わらない(testで確認)。

`cutover_readiness.py` はR7のstatic test(import・呼び出しの許可list)の対象のままなので、`zipfile`・`struct`・`datetime` を使うschema 3の処理は別moduleにした。process起動が必要な観測は、さらに別のmodule(`startup_observation.py`)に分けた。`runtime_attestation.py` にはexec・subprocess・socketのcodeが無い(test)。

## 3. Manifest Schema v3

`schema: "mtg-notion-manager/runtime-manifest/3"`。keyは次で完全一致(余分・欠落はFAIL)。

| key | 内容 |
|---|---|
| `created_at` | 生成時刻(UTC) |
| `python_version` | `3.14.10`(`KNOWN_VERSIONS`) |
| `runtime_root`・`venv` | 正規化済みの絶対path。symlinkを含まない(realpathと一致) |
| `interpreter` | `bin/python3.14` とsha256(venvのtreeの値とも一致) |
| `trees.runtime`・`trees.venv` | 完全な一覧(全fileのsha256、全symlinkの参照先) |
| `build.source_commit` | 承認済みcommitの完全なid |
| `build.source_listing_sha256` | `git ls-tree -r <commit> -- src/mtg_notion_manager` の出力のsha256 |
| `build.wheel_name`・`build.wheel_sha256` | wheelのfile名とsha256 |
| `build.wheel_files` | wheelがinstallする各fileのsha256(pipが書き換えるRECORD・INSTALLER・REQUESTED・direct_url.jsonを除く) |
| `build.lock_sha256`・`build.distributions` | lockのsha256と、installされるべきdistribution(lockのpin+本project+pip) |
| `provenance.archive_sha256` | Cutover Safety Gateが検証したarchive(`VERIFIED_ARCHIVE_SHA256`) |
| `provenance.gate_report`・`provenance.gate_report_sha256` | gate実行のreport(`--report`)の絶対pathとsha256 |
| `verifier.cutover_readiness_sha256`・`verifier.runtime_attestation_sha256` | 生成に使った検証器のsha256 |

対応付けの検査:

- **source commit ↔ wheel**: wheelのpackage fileは、listingのfileと過不足なく一致し、各fileのgit blob idがlistingの値と一致すること。wheelに `mtg_notion_manager/` 以外のfileがあればFAIL。
- **source commit ↔ 検証器のcheckout**(独立監査F2で追加): 検証器を実行するcheckoutの `.git/HEAD` が `source_commit`(detached HEAD)そのもので、wheelのpackage fileがそのcheckoutの `src/mtg_notion_manager` とbyte単位で過不足なく一致すること(生成時と検証時の両方)。listingは運用者が作るが、wheelはcheckoutにも結び付く。
- **wheel ↔ venv**: `wheel_files` の各fileが、venvのsite-packagesのfileとsha256で一致すること。projectのdirectoryにwheel以外のfileがあればFAIL。
- **所有関係**(独立監査F3で追加): site-packagesの全fileが、いずれかのdistributionの `RECORD` に載り、`RECORD` のsha256と一致すること。どのdistributionにも属さないfile(任意importに拾われうる迷い込みのmodule、依存のdirectoryへの追加)、source無しの `.pyc`・`.pyo` はFAIL。実際のpipの `RECORD` と両立することを、開発venvの読み取りで確認した(compiled cache以外の不一致0件)。
- **lock ↔ venv**: 現在のcheckoutのlockのsha256が `lock_sha256` と一致し、site-packagesの `*.dist-info` が `build.distributions` と完全に一致すること。
- **gate report ↔ runtime**(独立監査F1で追加): manifestの `runtime_root` は、Cutover Safety Gateが検証するruntime(`verify_cutover_gate.py` の `RUNTIME_DIR` / `ARCHIVE_ROOT`。account(password database)のhomeから算出。testで一致を確認)そのものであること。別の場所の複製は、gateのPASSを引き継げない。gateの `RUNTIME_DIR` はgate実行時の `$HOME` から決まるため、gate 5が記録した、gateのvenvが実際に解決した `base_prefix` もmanifestの `runtime_root` と一致することを確認する(第2回独立監査minor 1)。gate reportの `metadata.commit` は `source_commit` と一致すること。
- **gate report ↔ archive**: reportのsha256が一致し、全gate(`step0`〜`8`)とrollback前提がPASS、archiveが検証済みのもの、reportを作ったgate scriptのsha256がこのcheckoutのものと一致し、manifestの生成がgate終了後0〜3600秒以内であること。attestationそのもの(gate 3)はgateの結果で、ここでは記録の完全性と整合だけを確認する。
- **verifier**: 実行中の検証器2fileのsha256が、manifestに記録したものと一致すること。検証器が同期フォルダ・リポジトリの外の場所から実行されること。

## 4. 生成と承認の分離

1. `runtime_attestation.py generate` は、上記の検査がすべて通る状態でだけmanifestを書く(`O_EXCL`、mode 0600、上書きしない)。結果は `GENERATED_NOT_APPROVED` とsha256で、終了コードは2(PASSではない)。
2. 人間が、そのsha256を**このmachineのsessionが書き込めない場所**に記録する(承認)。
3. `runtime_attestation.py bootstrap --manifest-sha256 <記録した値>` で、記録した値と一致する場合だけ `manifest_integrity` がPASSになる。値を渡さなければUNVERIFIED。

同じ環境でmanifestを作り、同時にhashを記録しただけでは、生成時点の状態が正しかったことの根拠にならない(trust on first use)。生成をgate実行の直後(3600秒以内)に限定するのはこのため。

## 5. 検証器自身の信頼

- 検証器(`cutover_readiness.py`・`runtime_attestation.py`・`startup_observation.py`)は、macOSのsystem Python(`/usr/bin/python3 -I -B`)で実行し、検査対象のinterpreterでは実行しない。
- 実行するcopyは、承認済みcommitのclean cloneで、同期フォルダの外に置く(作業treeは同期フォルダ内にあり、同期で変更されうる)。検証器は自分の場所を確認し、同期フォルダ内ならFAILにする。cloneの `.git/HEAD` が `source_commit` であることも確認する(F2)。
- 同期フォルダの判定は名前による推定(Google Drive・iCloud(CloudStorage、Mobile Documents)・Dropbox・OneDrive・Box等、HOMEの `Desktop`・`Documents`)で、未知の同期clientは検出できない(R8-19)。
- 実行前に、人間が `git show <承認済みcommit>:scripts/<name> | shasum -a 256` と実行するfileのsha256を照合する。検証器の自己検査は「生成時から変わっていない」ことしか示さない。改変された検証器は自己検査を飛ばせるので、自分を保証できない。
- mainへの変更にはreviewが技術的に強制されない(B-G1、G7 FAIL)。検証器の信頼は、この照合とB-G1の扱いに依存する。

## 6. Startup observation

`observe_startup()` は、schema 3のbootstrapがPASSした後にだけ、本番interpreterをsandbox内で起動する。

- sandbox(`sandbox-exec`): network禁止、書き込み禁止(`/dev/null` を除く)、HOME以下の読み取りは、runtime・venv・空のwork directoryを除いて禁止。HOMEは `$HOME` ではなくaccountのhome(password database)を使う(F5)。同期フォルダ内・リポジトリ内のcodeは読み込めない。HOMEの外(`/tmp`・`/opt` 等)のdataは読めるが、そこからのmoduleの読み込みは出所の検査でFAILになる。
- 先にprobe(network接続、work directoryへの書き込み、HOME以下のcanary fileの読み取り)ですべて拒否されることを確認する。`sandbox-exec` が無い、またはprobeが隔離を示さない場合はBLOCKEDで、interpreterを起動しない。`-I` と空の環境変数だけを隔離とはみなさない。
- 環境変数は `HOME`(work directory)・`PATH=/usr/bin:/bin`・`LC_ALL=C`・`PYTHON_DOTENV_DISABLED=1` だけ。
- 比較(完全一致): `sys.path` と導出値(`expected_sys_path`)、`sys.flags`(isolated・ignore_environment・no_user_site・dont_write_bytecode・safe_pathが1、no_siteが0 等)、`sys.executable`・`sys.prefix`・`sys.base_prefix`・`sys.exec_prefix`・`sys.base_exec_prefix`・version、本projectのmoduleはvenvの `mtg_notion_manager` packageのfileからだけ(file以外のorigin(`None`・frozen)も不可。F4、第2回監査minor 2)、起動時のmodule(`sitecustomize`・`usercustomize` は不可。stdlibかbuilt-in・frozenだけ)、CLI moduleのimport後のmodule(stdlibかvenvのsite-packagesだけ、各fileがmanifestにあること。native extensionを含む)、import中のaudit event(socket・subprocess等が無いこと)。
- 出力が1行のobservationでない、JSONでない、keyが違う、終了コードが0でない場合はFAIL。観測後にtreeを再走査し、検証器のsha256も再確認して、変化があればFAIL。
- 観測値は観測対象のprocessが出力する。改変されたinterpreterやapplication codeは偽の観測行を出せる(R8-5・R8-20)。観測は、hashで固定したtreeとの整合の確認で、証明ではない。

## 7. Native依存関係

venvとruntimeの全fileのうちMach-Oのもの(fatを含む)のload command(`LC_LOAD_DYLIB` 等と `LC_RPATH`)を、読み込まずに解析する。読み込めるのは、署名されたsystemのlibrary(`/usr/lib/`・`/System/Library/`)か、`@loader_path`・`@executable_path`・`@rpath` を解決した結果がmanifestに載っているfileだけ。rpathがtreeの外を指す、解決できない、解析できない場合はFAIL。`LC_DYLD_ENVIRONMENT`(dyldの環境変数を埋め込むcommand)はFAIL、`LC_LOAD_DYLINKER` は `/usr/lib/dyld` だけ(F7)。R8aでは実runtimeと `.venv-py314-r5` を読み取りだけで検査し、native file 247件で問題0件だった(F7の修正後も0件。`docs/evidence/phase-3h-r8a/EVIDENCE.json`)。

## 8. python-dotenvの探索(実測)

`tests/test_r8_dotenv_discovery.py` で、installedのpython-dotenv 1.2.1と実際の `config.py` を合成layoutに複製して確認した(3.14・3.9)。

- 通常installでは、`load_dotenv()` は `mtg_notion_manager/config.py` のdirectoryから上へ(venv → HOME → `/`)探す。作業directoryの `.env` は読まない(`python -m` 相当、console script相当)。
- `python -c` のように `__main__` にfileが無い起動では、作業directoryから探す。
- editable installでは、checkoutの `.env` が見つかる。
- 迷い込んだ `.env` は、既に設定済みの変数は置き換えないが、未設定の変数(例: `NOTION_CARD_DATA_SOURCE_ID`)を追加する。
- `PYTHON_DOTENV_DISABLED=1` は、どの起動形式でも探索を止める。launch planとobservationはこれを設定する。

したがって本番venvを `~/.local/share/...` に置いても、`PYTHON_DOTENV_DISABLED=1` が無ければ `~/.env` が読まれうる。起動方法(B-C23)の承認時に、この変数の設定を必須にする。
