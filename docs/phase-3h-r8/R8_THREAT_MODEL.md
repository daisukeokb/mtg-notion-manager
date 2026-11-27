# Phase 3H-R8 Runtime Threat Model

対象: 本番CLIを起動するinterpreter・venv・アプリケーションcodeと、その検証器。前提: 攻撃者または事故は、利用者の権限でfileを変更できる(同期clientによる変更を含む)。kernel・system Python(Apple署名)・`sandbox-exec` は信頼する。

| # | 脅威 | 経路 | 統制(R7 / R8) | 検証(test) | 残余 |
|---|---|---|---|---|---|
| T1 | Manifest mismatch | manifestの差し替え・編集 | 独立に記録したsha256との照合(R7)、schema 3の厳格なkey | `test_manifest_mismatch_fails`・`test_edited_manifest_fails_against_the_recorded_hash`・`test_manifest_schema_is_strict` | 生成時のTOFU(R8-1) |
| T2 | Runtime tampering | runtime・venvのfile変更 | 完全な一覧、終了時の再走査、interpreterのhash(R7) | `test_runtime_tampering_after_approval_fails`・`test_interpreter_tampering_after_approval_fails` | 実行時のdlopen(R8-7) |
| T3 | 同期フォルダのcode | 同期clientによる `src/` の変更、editable install | 通常wheel、`.pth`・editableの拒否、同期フォルダ内の場所の拒否、sandboxで同期フォルダを読めない、観測でmoduleの出所を確認(R8) | `test_startup_code_in_the_venv_fails_generation`・`test_editable_direct_url_fails_generation`・`test_venv_in_a_synced_folder_fails_generation`・`test_startup_mismatches_fail[synced_import]` | — |
| T4 | Wheelとsourceの不一致 | 承認していないcodeを含むwheel | blob id照合、wheelとlistingの過不足なしの一致(R8) | `test_wheel_that_differs_from_the_source_commit_fails` ほか2件 | dist-infoのmetadataはsourceに結び付かない(R8-16) |
| T5 | Wheel hash mismatch | 別のwheelのinstall | builderが `--wheel-sha256` と照合、manifestがinstall済みfileをwheelと照合(R8) | `test_main_refuses_a_wheel_with_another_sha256`・`test_installed_file_that_differs_from_the_wheel_fails_generation` | — |
| T6 | Dependency lock mismatch | lockの変更、lock外のdistribution | lockのsha256、dist-infoの完全一致、installは `--require-hashes`(R8) | `test_dependency_lock_changed_after_generation_fails`・`test_lock_changed_without_changing_its_pins_fails`・`test_distribution_not_in_the_lock_fails_generation` | 依存のfile内容は生成時に固定(R8-6) |
| T7 | `.pth` injection | `.pth` の追加 | 一覧外はFAIL(R7)、schema 3は `.pth` を一切受け付けない(R8) | `test_pth_pointing_inside_the_trees_is_refused_too`・`test_pth_added_after_approval_fails` | — |
| T8 | Symlink substitution | fileをsymlinkに置換、directoryへのsymlink | 一覧での参照先比較、tree内の通常fileだけ(R7) | `test_symlink_replacement_after_approval_fails`・`test_symlink_to_a_directory_is_refused`・`test_symlink_wheel_member_is_refused` | — |
| T9 | Path traversal | manifest・wheel・listing・Mach-Oの `..` | 正規化済み絶対path、`_relative_ok`、rpathの解決先の確認(R7/R8) | `test_manifest_schema_is_strict`・`test_unsafe_wheel_members_are_refused`・`test_source_listing_is_strict`・`test_native_dependencies` | — |
| T10 | Startup hook injection | `sitecustomize`・`usercustomize` | `sys.path` の全directoryの走査(R7)、観測でmodule名を確認(R8) | `test_startup_code_in_the_venv_fails_generation[sitecustomize]` ほか、`test_startup_mismatches_fail[startup_hook]` | — |
| T11 | Unknown native dependency | treeの外のlibraryを読み込むextension | Mach-Oのload command検査(R8) | `test_native_dependencies`・`test_unparseable_native_binaries_fail`・`test_fat_binary_slices_are_all_checked` | 署名・`dlopen`・`LC_LOAD_DYLINKER` は対象外(R8-7) |
| T12 | Environment variable injection | `PYTHON*`・`DYLD_*`・`NOTION_*`・`PIP_*`・`LD_*`・`__PYVENV_LAUNCHER__` | 拒否(R7)、観測processの環境は固定(R8) | `test_injected_environment_fails_without_showing_the_value`・`test_observation_environment_inherits_nothing` | 手動起動は運用者に依存(B-C23) |
| T13 | `.env` の意図しない読み込み | HOME等の `.env` | `PYTHON_DOTENV_DISABLED=1`(実測で有効性を確認) | `tests/test_r8_dotenv_discovery.py` | 起動方法が変数を設定すること(R8-14) |
| T14 | Unexpected network initialization | 起動時・import時の通信 | sandboxでnetwork禁止、import中のaudit event(R8) | `test_real_sandbox_denies_network_writes_and_home_reads`・`test_startup_mismatches_fail[network_event]`・`test_application_mismatches_fail[network]` | 実際のCLI起動時はsandboxの外(B-C23) |
| T15 | TOCTOU | 検査と使用の間の変更 | 再走査、manifest・lock・verifier・gate reportの再確認(R8)、観測後の再走査 | `test_change_during_verification_fails`・`test_lock_replaced_during_verification_fails`・`test_change_during_the_observation_fails` | 観測・検査と実際のCLI起動の間(R7-3) |
| T16 | `sys.path` mismatch | 記憶に基づくgetpathの規則の誤り | 起動して観測した値との完全一致(R8) | `test_startup_mismatches_fail[sys_path_*]` | 観測値は観測対象自身が報告する(R8-5) |
| T17 | Malformed probe output | 出力の偽装・混入 | 1行・JSON・keyと型の厳格な検査 | `test_malformed_probe_output_fails`・`test_extra_output_line_fails` | — |
| T18 | Secret leakage | message・manifest・reportへの値の混入 | 名前だけを報告(R7)、manifestはhashだけ | `test_secret_files_in_a_tree_appear_only_as_hashes`・`test_injected_environment_fails_without_showing_the_value` | — |
| T19 | Insufficient isolation | `sandbox-exec` が無い・効かない | 事前probe、無ければBLOCKEDで起動しない | `test_no_start_without_the_sandbox`・`test_insufficient_isolation_blocks_the_observation`・`test_a_write_that_got_through_blocks` | `sandbox-exec` はApple非推奨(R8-4) |
| T20 | Verifier compromise | 検証scriptの変更 | 自己hash、場所の確認、人による照合 | `test_verifier_changed_since_generation_fails`・`test_verifier_in_a_synced_folder_fails` | 検証器は自分を保証できない、B-G1(R8-2) |
| T21 | Gate記録の偽装・陳腐化 | 古い・不完全なgate report | sha256、全gate PASS、script hash、時間窓 | `test_incomplete_gate_runs_fail_generation`・`test_stale_or_future_gate_run_fails`・`test_gate_report_from_another_script_fails` | attestation(gate 3)はgateに依存 |
