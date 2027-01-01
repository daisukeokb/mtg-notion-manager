# Phase 3H-R8a Synthetic Test Matrix

すべて合成fixture(一時directory内のruntime・venv・wheel・lock・gate report、合成のMach-O header、合成の秘密値)で行う。実runtime・本番venv・本番interpreter・本番 `.env`・Notionは使わない。testを実行したinterpreterは開発用venv(3.14.10・3.9.6)で、sandboxとprobeの結合testでは、そのinterpreter自身をsandbox内で起動する(本番interpreterではない)。

実測の結果(件数・commit・時刻)は `docs/evidence/phase-3h-r8a/EVIDENCE.json` に記録する。ここでは対応関係と、testできない項目だけを示す。

## 1. 失敗条件(指示書 §7)

| 失敗条件 | 期待 | test(`tests/`) | 状態 |
|---|---|---|---|
| Manifest mismatch | FAIL | `test_r8_runtime_attestation.py::test_manifest_mismatch_fails`、`test_edited_manifest_fails_against_the_recorded_hash`、`test_manifest_schema_is_strict` | 合成で検証 |
| Wheel hash mismatch | 拒否 / FAIL | `test_r8_runtime_lock_and_venv.py::test_main_refuses_a_wheel_with_another_sha256`、`test_r8_runtime_attestation.py::test_installed_file_that_differs_from_the_wheel_fails_generation` | 合成で検証 |
| Wheelとsource commitの不一致 | 拒否 | `test_wheel_that_differs_from_the_source_commit_fails`、`test_wheel_with_an_unlisted_file_fails`、`test_listed_source_missing_from_the_wheel_fails`、`test_git_blob_id_is_gits` | 合成で検証 |
| Dependency lock mismatch | FAIL | `test_dependency_lock_changed_after_generation_fails`、`test_lock_changed_without_changing_its_pins_fails`、`test_distribution_not_in_the_lock_fails_generation`、`test_missing_locked_distribution_fails_generation` | 合成で検証 |
| Unexpected `.pth` | 拒否 / FAIL | `test_startup_code_in_the_venv_fails_generation[evil.pth…]`、`test_pth_pointing_inside_the_trees_is_refused_too`、`test_pth_added_after_approval_fails` | 合成で検証 |
| Editable installation | 拒否 | `test_editable_direct_url_fails_generation`、`test_startup_code_in_the_venv_fails_generation[_editable_impl…/__editable__…]` | 合成で検証 |
| Synced-folder import | 拒否 / FAIL | `test_venv_in_a_synced_folder_fails_generation`、`test_synced_folder_detection`、`test_verifier_in_a_synced_folder_fails`、`test_r8_startup_observation.py::test_startup_mismatches_fail[synced_import]`、`test_application_mismatches_fail[synced]`、`test_r8_runtime_lock_and_venv.py::test_main_refuses_unsafe_targets[synced]` | 合成で検証 |
| Symlink replacement | FAIL | `test_symlink_replacement_after_approval_fails`、`test_symlink_to_a_directory_is_refused`、`test_symlink_wheel_member_is_refused` | 合成で検証 |
| Path traversal | 拒否 | `test_manifest_schema_is_strict`、`test_unsafe_wheel_members_are_refused`、`test_source_listing_is_strict`、`test_native_dependencies[@loader_path/../../../..]`、`test_wrong_interpreter_path_fails` | 合成で検証 |
| Startup hook injection | 拒否 / FAIL | `test_startup_code_in_the_venv_fails_generation[sitecustomize/usercustomize/SiteCustomize]`、`test_startup_mismatches_fail[startup_hook]` | 合成で検証 |
| Unexpected environment variables | FAIL(値を出さない) | `test_injected_environment_fails_without_showing_the_value`(6種)、`test_observation_environment_inherits_nothing` | 合成で検証 |
| Unexpected network initialization | FAIL / 拒否 | `test_startup_mismatches_fail[network_event]`、`test_application_mismatches_fail[network]`、`test_real_sandbox_denies_network_writes_and_home_reads` | 合成で検証。実sandboxはmacOSだけ(CI(Linux)ではskip = UNVERIFIED) |
| TOCTOU | FAIL | `test_change_during_verification_fails`、`test_lock_replaced_during_verification_fails`、`test_change_during_the_observation_fails` | 合成で検証 |
| `sys.path` mismatch | FAIL | `test_startup_mismatches_fail[sys_path_extra/reordered/missing]`、`test_expected_sys_path` | 合成で検証(導出値と観測値の比較ロジック)。**実runtimeでの導出値と観測値の一致はUNVERIFIED(R8bの対象)** |
| Malformed probe output | FAIL | `test_malformed_probe_output_fails`(5種)、`test_extra_output_line_fails`、`test_non_zero_exit_fails` | 合成で検証 |
| Secret leakage | 値が出ない | `test_secret_files_in_a_tree_appear_only_as_hashes`、`test_injected_environment_fails_without_showing_the_value`、`test_observation_environment_inherits_nothing` | 合成で検証 |
| Insufficient isolation | BLOCKED(起動しない) | `test_no_start_without_the_sandbox`、`test_insufficient_isolation_blocks_the_observation`(4種)、`test_a_write_that_got_through_blocks`、`test_unsafe_observation_setups_block`、`test_no_interpreter_start_without_a_bootstrap_pass` | 合成で検証 |
| Unknown native dependency | 拒否 | `test_native_dependencies`(10種)、`test_unparseable_native_binaries_fail`、`test_fat_binary_slices_are_all_checked` | 合成で検証。実runtimeと開発venvは読み取りで検査(問題0件) |
| Gateが検証していないruntime(F1、第2回監査minor 1) | 拒否 | `test_a_runtime_other_than_the_gates_fails_provenance`、`test_gate_runtime_is_the_gate_scripts_runtime`、`test_a_gate_run_that_verified_another_runtime_fails`、`test_a_gate_run_without_the_gate5_record_fails`、`test_a_gate_run_at_another_commit_fails`、`test_malformed_gate_entries_fail_closed` | 合成で検証 |
| 相対path・NUL文字のpath(第3回監査info、R8-25) | 拒否(cwdに依存しない) | `test_gate5_base_prefix_must_be_an_absolute_path`(5種: 相対、`./`、空文字、`--export-evidence` の `~/`、NUL)、`test_an_absolute_gate5_prefix_is_compared_resolved`(`..`・symlinkは同じruntimeとして受け付ける)、`test_r8_startup_observation.py::test_startup_mismatches_fail[nul_origin/relative_origin]`、第4回監査の2件: `test_manifest_schema_is_strict[runtime_root/venv + NUL]`、`test_a_nul_in_an_approved_manifest_path_fails_without_a_crash`、`test_malformed_probe_output_fails[events_not_strings/events_mixed]`、第5回監査: `test_deeply_nested_json_fails_without_a_crash[manifest/gate_report]`、`test_deeply_nested_probe_output_fails_without_a_crash` | 合成で検証。修正前は相対の4種がcwdを選べばPASS、NULは `ValueError` で異常終了(実測) |
| 深い入れ子のJSON(R8-29) | 100段超を解析前に拒否(stackの大きさに依存しない) | `test_json_nesting_limit_is_exact_and_checked_before_parsing`(3種)、`test_brackets_in_strings_do_not_count_as_nesting`、`test_json_nesting_result_does_not_depend_on_the_stack_size`、`test_a_recursion_error_of_the_parser_is_a_rejection`、`test_deeply_nested_json_fails_without_a_crash[manifest/gate_report]`、`test_deeply_nested_probe_output_fails_without_a_crash`(5種) | 合成で検証。修正前は3.14で `RecursionError` の異常終了(実測) |
| 検証器のcheckoutとsource commit(F2) | 拒否 / FAIL | `test_the_verifier_checkout_must_be_the_source_commit`(4種)、`test_a_checkout_changed_after_approval_fails` | 合成で検証 |
| 所有者の無いfile・source無しの `.pyc`(F3) | 拒否 | `test_files_no_distribution_owns_fail_generation`(3種)、`test_sourceless_pyc_fails_generation`、`test_a_file_that_differs_from_its_record_fails_generation`、`test_a_record_listing_a_missing_file_fails_generation` | 合成で検証。実際のpipのRECORDとの両立は開発venvの読み取りで確認 |
| 本projectのmoduleのすり替え(F4、第2回監査minor 2) | FAIL | `test_application_mismatches_fail[project_from_stdlib/project_without_file/project_frozen]` | 合成で検証 |
| sandboxのHOME(F5) | accountのhome | `test_main_uses_the_account_home_not_the_environment`、`test_the_account_home_does_not_come_from_the_environment` | 合成で検証 |
| dyldのload command(F7) | 拒否 | `test_dyld_environment_load_command_is_refused`、`test_only_the_system_dynamic_linker_is_accepted` | 合成で検証 |
| Gate記録の不備 | 拒否 / UNVERIFIED | `test_incomplete_gate_runs_fail_generation`、`test_stale_or_future_gate_run_fails`、`test_gate_report_from_another_script_fails`、`test_gate_report_changed_after_generation_fails`、`test_missing_provenance_is_unverified`、`test_gate_ids_equal_the_gate_script` | 合成で検証 |
| 生成と承認の分離 | UNVERIFIED / 上書き拒否 | `test_a_generated_manifest_without_a_recorded_hash_is_unverified`、`test_manifest_is_written_once_owner_only`、`test_cli_generate_does_not_approve` | 合成で検証 |

## 2. python-dotenv(指示書 §6)

`tests/test_r8_dotenv_discovery.py`(12件): 通常install(非同期フォルダ)、明示的な作業directory、`PYTHON_DOTENV_DISABLED`、意図しない自動探索(HOMEの祖先、venvの祖先、editableのcheckout)、起動形式による差(`-m` 相当、console script相当、`-c`)。installedのpython-dotenvと実際の `config.py` を複製して実行する。

## 3. Runtime-only lockとproduction venv builder

`tests/test_r8_runtime_lock_and_venv.py`: lockが `ci-lock.txt` の逐語的な部分集合であること、開発・build用distributionを含まないこと、直接依存が全部あること、installed metadataから導出した結果と一致すること、`importlib.metadata` による別の走査と同じ集合であること、markerを本番targetで評価すること、builderのcommandがhash固定・offline・compileなしであること、wheelの検証済みbyte列をinstallすること、危険なtarget(同期フォルダ、リポジトリ内、既存)の拒否。

## 4. Mutation tests

scratchのcopy(リポジトリ外)で防御を1つずつ無効にし、R8のtestとR7のbootstrap testを実行した。最初の33件で生存3件(`.pth` の拒否、lockのsha256比較、観測での同期フォルダの理由表示)を見つけ、testを3件追加して全件killed。独立監査の指摘(F1〜F7・F9)の修正後に、その防御の変異を加えて再実行した(件数と結果は `docs/evidence/phase-3h-r8a/EVIDENCE.json`)。R8-25の修正後は、新しい防御の変異を加えて再実行した(生存1件をtestの強化で解消。件数は同じ証跡)。

## 5. testできない項目(UNVERIFIED)

| 項目 | 理由 | 扱い |
|---|---|---|
| 実runtime・本番venvでのmanifest生成・bootstrap PASS | 本番venvの作成とgate実行はR8bで別承認 | G2はUNVERIFIEDのまま |
| 実interpreterで観測した `sys.path` と導出値の一致 | 本番interpreterの起動はR8bで別承認 | R8b |
| CI(Linux)でのsandbox結合test | `sandbox-exec` はmacOSだけ | CIではskip(理由を表示)。macOSのローカル実行で検証 |
| Python 3.9でのprobe code・lock導出の一部 | `sys.flags.safe_path` は3.11以降、3.9のvenvはlockと異なるversion | 3.9ではskip(4件)。本番は3.14 |
| OSのレベルでのnetwork隔離(観測以外の実際のCLI起動) | 起動方法が未承認(B-C23) | 残リスク |
