"""Shared fixtures, and the tests some systems skip:

- posix: the stand-in cluster is the local bash, coreutils, tmux, fake ssh scripts, Unix sockets or symlinks, so
  Windows skips them.
- GNU_TOOLS: the stand-in cluster needs GNU tools (find -printf, stat -c, readlink -m, chmod --reference, timeout,
  setsid, rsync --chown, ...), as every Linux cluster has. On macOS they run with Homebrew's GNU tools first in
  PATH (brew install coreutils findutils gnu-sed grep gnu-tar util-linux rsync), and are skipped without them.
"""

import atexit
import contextlib
import getpass
import json
import os
import shutil
import socket
import sys
import tempfile
import time
import weakref
from collections import Counter
from collections.abc import Callable
from pathlib import Path

MOUNTS = Path("/proc/self/mountinfo")


def _own_folder(prefix: str, where: str | None, at_end: Callable) -> Path:
    """A new folder, which at_end has removed by the process that made it. Not by one that was forked from it: mutmut
    runs each mutant in such a one, and they all share the stand-in home. The first to end took it from the others,
    whose tests then failed, so every mutant counted as caught."""
    folder, made_by = Path(tempfile.mkdtemp(prefix=prefix, dir=where)), os.getpid()

    def remove():
        if os.getpid() == made_by:
            try:
                _remove(folder)
            except Exception as e:  # whatever it is, the tests' result stays
                print(f"{folder} is still there: {type(e).__name__}: {e}", file=sys.stderr)
    if sys.platform != "win32":  # there the app's log is still open in it
        at_end(remove)
    return folder


def _remove(folder: Path) -> None:
    if folder.is_symlink() or MOUNTS.exists() and os.fsencode(folder.name) in MOUNTS.read_bytes():
        raise OSError("it is a link now, or something is mounted there")
    for at, folders, _ in os.walk(folder):
        for path in (Path(at, name) for name in folders):
            if not path.is_symlink():
                with contextlib.suppress(OSError):  # another user's: the rest goes
                    path.chmod(0o700)  # a test may have left it without write access
    shutil.rmtree(folder, ignore_errors=True)
    if folder.exists():
        raise OSError("not all of it can be removed")


# Before anything imports hpc_hub: its settings, caches and data go to a folder of the test run's own, never the
# person's real ones (2026-12-02: a test saved over the owner's ~/.config/hpc-hub/clusters.toml, because a module
# read the real path when it loaded). config.CONFIG_DIR and paths.log_dir() are made from these at import.
_HOME = _own_folder("hpchub-tests-", None, atexit.register)
for _name in ("XDG_CONFIG_HOME", "XDG_CACHE_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME", "APPDATA", "LOCALAPPDATA"):
    os.environ[_name] = str(_HOME / _name.lower())
# The runtime folder too (the VPN's note, SSH sockets, the app's lock): a test that ended the phone's tunnels
# deleted the real vpn-wulver.json, so the running HPC Hub lost its VPN: it couldn't pick it up or stop it, and
# signed in to a second one (2026-12-06). A short name: Unix sockets go in it.
_RUN = _HOME / "run"
if sys.platform != "win32" and len(os.fsencode(_RUN / "hpc-hub/askpass-app.sock")) > 103:  # a deep TMPDIR
    _RUN = _own_folder("hpchub-tests-", "/tmp", atexit.register) / "run"
os.environ["XDG_RUNTIME_DIR"] = str(_RUN)
# And the home folder: a stand-in cluster is the local bash, so its "home" was the person's real one in every test that
# didn't set HOME. The tests' made-up projects were saved in the real ~/.hpc-hub/projects.json (the list every HPC Hub
# of yours shares), and a later test read them back (2026-12-22: a run of an earlier test run was listed).
if sys.platform != "win32":
    os.environ["HOME"] = str(_HOME / "home")
    (_HOME / "home").mkdir()
# The app signs in with the closed login (core/ssh_async.py) on every system, tested against tests/fake_sshd.py
# (the sshd fixture, which asks for it itself). The posix tests' stand-in cluster is OpenSSH's instead: the fake ssh
# in tests/connect/fake_bin, which rides the OpenSSH ControlMaster login (core/ssh.py SshMaster), so on Linux and
# macOS a test gets that one unless it asks for another. Windows has no OpenSSH stand-in: its tests keep the default.
if sys.platform != "win32":
    os.environ.setdefault("HPC_HUB_SSH", "openssh")

# Run from inside tmux (a terminal or an agent of HPC Hub's own), tmux follows $TMUX to that server and never looks
# at TMUX_TMPDIR: the tmux tests' sessions, and their "tmux kill-server", went to the person's real one (2026-12-06:
# running the tests from a Claude tab ended every tab on the node). Without these the tests' own TMUX_TMPDIR holds.
for _name in ("TMUX", "TMUX_PANE"):
    os.environ.pop(_name, None)

import pytest  # noqa: E402

from hpc_hub.compute import job_size  # noqa: E402
from tests import parts  # noqa: E402
from tests.helpers import GNU_PATH  # noqa: E402

HERE = Path(__file__).parent
WINDOWS = sys.platform == "win32"
MACOS = sys.platform == "darwin"
POSIX = {
    "agents/test_ask_all.py", "agents/test_chat_copy.py", "agents/test_chat_follows.py", "agents/test_chats.py",
    "agents/test_lock.py", "agents/test_schedules.py", "agents/test_skills.py",
    "api/test_cluster_settings.py", "api/test_files.py", "api/test_files_local.py", "api/test_latex_api.py",
    "api/test_permissions_api.py", "api/test_projects.py", "api/test_schedules_api.py", "api/test_skills_api.py",
    "api/test_backup.py", "backup/test_flow.py", "api/test_latex_assist_api.py", "connect/test_vpn_stale.py",
    "connect/test_vpn_helper.py", "connect/test_vpn_android.py",
    "compute/test_slurm.py", "connect/test_askpass.py", "connect/test_session.py", "core/test_scp_path.py",
    "connect/test_session_asyncssh.py", "core/test_paths.py", "core/test_remote.py",
    "files/test_remote_fs.py", "files/test_transfer.py", "latex/test_latex_git.py",
    "projects/test_projects.py", "terminals/test_tmux.py", "terminals/test_history.py",
    "multirun/test_claim.py", "multirun/test_watch.py", "multirun/test_watch_rules.py",
    "multirun/test_run_files.py", "multirun/test_ops.py",
    "packaging/test_pr_notes.py", "core/test_shell_quoting_props.py",
}
# single posix tests in files that otherwise run on Windows
POSIX_TESTS = {
    *(f"multirun/test_jobs_here.py::{t}" for t in (  # the real run scripts in the stand-in cluster's bash
        "test_submit_sends_nothing_there_but_starts_the_agent_there",
        "test_tidy_and_send_never_sbatch_on_a_cluster_with_jobs_here_off",
        "test_the_agent_on_a_cluster_with_jobs_here_off_never_sends_a_fixed_job_there")),
    "agents/test_agents.py::test_claude_start_reads_its_program_first",  # runs bash
    "agents/test_chat_live.py::test_a_row_that_was_blank_is_no_full_row_of_claudes_box",  # the cluster's awk
    *(f"agents/test_permissions.py::{t}" for t in (  # the save and the trash run in the cluster's bash; its file modes
        "test_save_command_is_valid_bash", "test_trash_script_is_valid_bash", "test_set_key_keeps_other_settings",
        "test_a_save_that_was_cut_off_changes_nothing", "test_a_save_on_a_mac",
        "test_a_change_made_meanwhile_is_kept_on_a_mac", "test_with_any_tool_a_change_made_meanwhile_is_kept",
        "test_with_no_tool_nothing_is_written_over", "test_settings_that_cant_be_read_are_not_written_over",
        "test_a_save_stops_at_the_first_file_it_cant_write",
        "test_the_trash_tests_skip_where_every_folder_to_write_to_is_yours",  # os.getuid
        "test_trash_keeps_files_on_their_own_disk", "test_trash_keeps_files_private",
        "test_settings_go_on_stdin_not_the_command_line", "test_settings_written_private",
        "test_remote_off_turns_off_resumed_chats_too")),
    "terminals/test_pages.py::test_a_relative_page_not_in_the_session_folder_is_found_below_it",  # runs bash
    *(f"compute/test_usage_{m}.py::test_script_is_valid_bash" for m in ("accounts", "load", "people", "storage")),
    "compute/test_usage_weekly.py::test_weekly_script_is_valid_bash",
    "compute/test_usage_weekly.py::test_only_billed_partitions_count_where_the_cluster_says_so",
    "core/test_ssh_keys.py::test_saved_key_matches_its_public_line",  # 0600 mode: the key is saved on the phone
    "core/test_ssh_keys.py::test_authorize_replaces_the_last_phone_key",  # sh: it runs on the cluster
    "core/test_vault_file.py::test_saved_encrypted_and_private",  # 0600 mode: the vault is Android only
    "backup/test_units.py::test_summary_reads_odd_names_and_never_opens_files",  # Linux file name bytes
    *(f"compute/test_slurm_args_props.py::{t}" for t in (  # salloc's arguments as bash reads them
        "test_salloc_gets_exactly_the_profiles_arguments_and_runs_nothing_else",
        "test_extra_options_typed_with_shell_words_stay_words")),
}

GNU_TOOLS = {
    "agents/test_schedules.py::test_next_run_picks_the_next_matching_day",
    "api/test_files.py::test_list_sorts_folders_first_and_gives_the_path",
    "api/test_files.py::test_list_home_and_not_connected",
    "api/test_files.py::test_zip_extract_and_copy_plan",
    "api/test_files_local.py::test_download_never_overwrites",
    "api/test_latex_api.py::test_open_a_tex_file_remembers_the_project_and_lists_the_tree",
    "api/test_latex_api.py::test_picker_shows_latex_projects_and_saved_papers",
    "api/test_latex_api.py::test_pdf_info_and_chunks",
    "api/test_latex_api.py::test_synctex_both_ways",
    "api/test_projects.py::test_browse_lists_folders_only",
    "api/test_projects.py::test_copy_plan_sizes_and_chats",
    "connect/test_session_asyncssh.py::test_duo_login_node_and_disconnect",
    "core/test_ssh_async.py::test_commands",
    "core/test_ssh_async.py::test_stopping_the_local_process_closes_the_channel",
    "files/test_remote_fs.py::test_roundtrip_on_local_shell",
    "files/test_remote_fs.py::test_list_dir_follows_link",
    "files/test_remote_fs.py::test_places",
    "files/test_remote_fs.py::test_list_dir_of_a_path_like_an_option_deletes_nothing",  # find -printf
    "files/test_remote_fs.py::test_list_dir_of_a_path_like_finds_own_signs_lists_that_folder",  # find -printf
    "files/test_transfer.py::test_copy_folder_between_shells",
    "files/test_transfer.py::test_copy_leaves_out_skipped_subfolders",
    # the backup's scan is GNU find -printf, its jobs use readlink -f and GNU df
    *(f"backup/test_flow.py::{t}" for t in (
        "test_scan_plan_try_copy_check", "test_copy_needs_the_trial_run_of_the_same_plan",
        "test_refuses_without_space", "test_destination_must_be_from_scratch_outside_scratch",
        "test_newer_files_in_project_win_and_replaced_ones_are_kept", "test_a_killed_copy_starts_again_where_it_was",
        "test_the_weekly_check_scans_like_a_scan_by_hand", "test_a_copy_out_of_time_goes_on_in_a_new_job",
        "test_every_name_arrives", "test_a_name_that_the_copy_passed_over_comes_the_second_time",
        "test_a_file_that_never_arrives_is_counted_and_named",
        "test_the_next_copy_brings_what_an_earlier_version_left_out_and_says_so",
        "test_a_file_changed_in_the_copy_is_found_by_its_own_name", "test_the_from_scratch_folder_keeps_its_own_mode",
        "test_a_folder_that_closed_is_named_with_its_reason", "test_a_scratch_that_is_not_there_is_no_finished_copy",
        "test_files_that_went_are_counted_and_named", "test_the_counts_are_of_all_files_not_of_the_list",
        "test_a_folder_where_scratch_has_a_file_is_told_and_the_rest_comes", "test_a_full_project_is_said",
        "test_the_time_limit_is_heard_while_the_copy_is_checked", "test_an_earlier_version_reads_the_new_lists",
        "test_a_file_that_changed_during_the_copy_goes_where_its_folder_goes",
        "test_all_copied_and_then_scratch_was_emptied", "test_a_scratch_that_closes_before_the_check_is_named",
        "test_a_check_that_breaks_off_says_what_rsync_said",
        "test_a_newer_link_in_project_is_kept_beside_the_file_that_replaces_it",
        "test_the_trial_run_counts_links_that_give_way",
        "test_a_file_that_waited_in_a_job_that_ran_out_of_time_and_then_went_is_named",
        "test_a_big_backup_says_how_many_files_were_not_compared_with_scratch",
        "test_the_jobs_own_words_say_done_only_when_every_file_is_in_project",
        "test_a_changed_link_is_mended_however_rsyncs_processes_meet",
        "test_a_changed_file_is_replaced_however_rsyncs_processes_meet",
        "test_the_folder_of_replaced_files_is_for_you_alone",
        "test_a_group_copies_into_one_folder",
        "test_two_copies_in_the_same_second_keep_their_old_files_apart",
        "test_a_copy_that_replaces_nothing_needs_no_folder_for_it",
        "test_a_file_is_not_replaced_where_the_older_one_cannot_be_kept",
        "test_the_last_copy_is_told_whatever_ran_after_it", "test_the_last_copy_is_told_when_it_failed",
        "test_the_last_copy_of_an_earlier_version_is_its_result", "test_a_copys_job_is_gone_only_when_slurm_says_so",
        "test_a_newer_copy_is_never_shown_as_the_one_before_it",
        "test_a_copy_is_not_started_when_nothing_can_be_kept_of_it",
        "test_of_two_copies_at_once_the_one_that_started_last_counts")),
    *(f"api/test_schedules_api.py::{t}" for t in (  # the stand-in Slurm's sed -i, the script's date -d
        "test_a_schedule_an_older_hpc_hub_saved_gets_the_new_script_once",
        "test_an_old_schedule_slurm_refuses_keeps_waiting_says_why_and_is_tried_again",
        "test_two_saves_at_once_leave_one_waiting_job")),
    *(f"api/test_backup.py::{t}" for t in (
        "test_scan_plan_try_and_copy", "test_your_choices_are_kept_for_later_scans",
        "test_reminders_are_a_scheduled_job", "test_cancel_and_not_connected",
        "test_choices_that_cant_be_read_are_kept_before_a_save",
        "test_choices_are_saved_to_a_new_file_that_takes_the_old_ones_place",
        "test_a_copy_whose_job_was_killed_ends_without_a_word")),
    "agents/test_chat_copy.py::test_copy_files_the_chat_under_the_real_folder",  # readlink -m
    "api/test_files.py::test_real_path_follows_links",
    # the paper search's stat -c (projects/papers.py PAPERS)
    *(f"projects/test_papers.py::{t}" for t in (
        "test_search_finds_papers_in_claude_and_codex_worktrees", "test_search_still_leaves_other_hidden_folders_out",
        "test_search_without_worktrees_is_as_before")),
    # saving a file: readlink -f, chmod --reference
    "api/test_latex_api.py::test_files_read_write_and_manage_inside_the_project_only",
    "api/test_latex_history_api.py::test_a_save_keeps_a_version",
    "api/test_latex_history_api.py::test_switch_is_a_job_with_steps",  # sort -z, sed -z
    *(f"api/test_latex_assist_api.py::{t}" for t in (
        "test_write_message_in_the_background", "test_ask_about_a_commit_with_a_one_time_choice",
        "test_a_one_time_choice_keeps_your_agent", "test_ask_about_lines", "test_cancel",
        "test_notes_and_check_my_list", "test_notes_write_only_over_what_was_read", "test_bad_places_and_text")),
    *(f"api/test_projects.py::{t}" for t in (
        "test_status_reads_git_of_every_project_at_once", "test_projects_are_shared_through_the_cluster",
        "test_copy_into_another_group_on_the_same_cluster",
        "test_a_shared_list_that_cant_be_read_is_kept_before_the_sync_writes_over_it",
        "test_a_second_bad_list_never_writes_over_the_first_copy")),
    *(f"latex/test_notes.py::{t}" for t in (  # stat -c, base64 -w0
        "test_damaged_notes_are_kept_before_the_next_note_writes_over_them",
        "test_a_mac_without_the_gnu_tools_keeps_notes",
        "test_a_system_that_cannot_check_what_arrived_says_so")),
    *(f"latex/test_papers_save.py::{t}" for t in (  # stat -c, base64 -w0
        "test_a_save_over_a_file_someone_else_changed_is_refused",
        "test_a_save_needs_the_version_it_started_from",
        "test_a_file_that_was_deleted_is_not_made_again_without_a_question",
        "test_a_latin1_file_opens_read_only_with_its_letters",
        "test_a_file_without_write_permission_opens_read_only",
        "test_a_windows_file_keeps_its_line_ends",
        "test_putting_back_a_line_keeps_the_files_other_bytes",
        "test_a_file_with_the_replacement_sign_of_its_own_can_be_put_back",
        "test_putting_back_a_line_keeps_what_was_saved_meanwhile",
        "test_a_line_changed_meanwhile_is_not_put_back",
        "test_a_place_that_moved_meanwhile_is_not_taken_for_the_same",
        "test_a_page_older_than_the_file_puts_nothing_back_elsewhere",
        "test_lines_around_the_place_are_compared_as_the_page_shows_them",
        "test_putting_back_a_line_in_a_file_that_keeps_changing_ends",
        "test_settling_a_spot_keeps_what_was_saved_meanwhile",
        "test_settling_a_spot_keeps_the_files_other_bytes")),
    *(f"latex/test_latex_edges.py::{t}" for t in (
        "test_notes_hpc_hub_cannot_read_are_kept_before_a_new_note_replaces_them",  # stat -c, base64 -w0
        "test_an_empty_notes_file_takes_a_new_note",
        "test_changes_name_non_ascii_files_as_they_are")),  # head -z
    *(f"latex/test_git_names.py::{t}" for t in (  # new files: git ls-files -z | head -z, as on the cluster
        "test_the_working_tree_view_names_odd_files_as_they_are",
        "test_a_files_text_never_changes_which_files_the_working_tree_lists",
        "test_the_state_lists_odd_names_as_they_are",
        "test_branch_and_folder_names_never_move_the_splits",
        "test_a_users_git_settings_do_not_change_what_the_readers_see")),
    *(f"terminals/test_terminal_state_edges.py::{t}" for t in (  # the monitor's script: timeout 5 df
        "test_a_host_without_proc_net_dev_still_shows_cpu_and_memory",
        "test_a_host_with_no_disks_listed_shows_none_and_goes_on")),
    *(f"projects/test_projects_edges.py::{t}" for t in (  # the shared list's sync script, as in api/test_projects.py
        "test_a_shared_list_in_another_shape_is_never_written_over_without_a_copy",
        "test_a_name_from_another_device_with_a_control_character_keeps_the_list_readable")),
    "api/test_terminals.py::test_a_pasted_image_lands_in_a_private_folder_and_gives_its_path",
    "api/test_terminals.py::test_old_pastes_are_cleaned_up",
    "backup/test_flow.py::test_a_scan_runs_on_the_node_without_a_new_job",  # setsid
    # the fast shell's results are sized with stat -c%s (asyncssh's shells reuse its protocol)
    *(f"core/test_fastshell_parallel.py::{t}" for t in (
        "test_a_command_gives_output_errors_and_code", "test_commands_really_run_at_the_same_time",
        "test_big_outputs_at_once_stay_whole", "test_a_shell_can_be_given_more_room",
        "test_a_slow_command_does_not_hold_up_the_others", "test_a_timeout_stops_only_that_command",
        "test_the_lock_is_free_after_a_timeout")),
    *(f"core/test_kept_shell_faults.py::{t}" for t in (  # the kept shell's results, sized with stat -c%s
        "test_output_that_is_not_text_comes_back_and_the_shell_goes_on",
        "test_output_that_looks_like_the_shells_framing_stays_with_its_command",
        "test_a_command_that_reads_stdin_cannot_swallow_the_next_ones",
        "test_a_command_that_leaves_a_program_running_answers_at_once",
        "test_a_connection_that_drops_mid_command_says_so_at_once_and_that_it_may_have_run",
        "test_a_frozen_connection_gives_a_timeout_not_a_hang_and_the_shell_comes_back",
        "test_a_command_that_does_not_parse_stops_only_that_command")),
    *(f"core/test_ssh_async.py::{t}" for t in (
        "test_a_tunnel_port_keeps_the_cluster_name_for_the_host_key", "test_commands_run_at_the_same_time",
        "test_big_outputs_at_once_stay_whole", "test_a_timeout_stops_only_that_command")),
    "files/test_transfer.py::test_copy_here_into_another_folder_and_again",
    "connect/test_vpn_android.py::test_session_on_the_phone_connects_ssh_through_the_tunnel",
    "globus/test_personal.py::test_personal_start_again_with_new_folders",  # readlink -f, setsid
    *(f"globus/test_personal.py::{t}" for t in (  # setsid
        "test_personal_never_shares_the_dotfiles_of_home", "test_personal_shares_folders_by_their_exact_names",
        "test_personal_shares_only_storage_folders_of_your_own",
        "test_personal_never_shares_the_folders_programs_run_from",
        "test_a_running_endpoint_is_started_again_only_when_its_rules_differ",
        "test_program_folders_that_are_links_are_kept_out_by_their_real_paths_too",
        "test_home_can_be_copied_from_but_not_written_to",
        "test_an_endpoint_you_started_yourself_is_started_again_with_these_rules",
        "test_an_older_install_that_is_running_is_stopped_and_the_newest_started")),
    "files/test_remote_fs.py::test_writing_a_file_whose_name_ends_in_a_newline_replaces_that_file",  # stat -c
    "latex/test_latex_edges.py::test_the_papers_tree_never_lists_a_file_that_isnt_there",  # find -printf
    "projects/test_papers.py::test_search_lists_a_paper_whose_name_has_a_newline_as_it_is",  # stat -c, head -z
    *(f"latex/test_assist.py::{t}" for t in (  # timeout
        "test_run_script_answers_after_the_mark_and_cleans_up", "test_run_script_falls_back_for_an_older_agent",
        "test_run_script_failure_and_cancel")),
    *(f"latex/test_history.py::{t}" for t in (  # head -z, chmod --reference
        "test_changes_now_include_new_files_but_not_build_files", "test_saved_versions_leave_index_and_files_alone",
        "test_changes_to_the_same_file_can_still_come_along", "test_safe_push_pulls_first_and_brings_changes_back",
        "test_a_spot_to_settle_stops_before_the_push", "test_stop_puts_everything_back",
        "test_switch_brings_changes_along_when_they_do_not_clash",  # sort -z, sed -z, grep -z
        "test_a_clash_is_found_and_keep_gives_them_back_on_return",
        "test_keep_works_on_a_branch_whose_name_has_shell_characters")),
    "latex/test_latex_build_inside.py::test_saved_versions_leave_out_what_builds_made",  # sort -z
    # a safe pull saves its state with chmod --reference; gh's release is checked with sha256sum
    "latex/test_github.py::test_get_the_latest_turned_down_by_github_says_what_to_do",
    *(f"latex/test_sync_keeps_edits.py::{t}" for t in (  # the scripts of a push: stat -c, uniq -z, sha256sum
        "test_a_file_gone_on_the_other_side_keeps_your_edits_to_every_file",
        "test_a_figure_both_changed_is_asked_about",
        "test_a_new_file_of_yours_that_came_in_too",
        "test_the_same_new_file_on_both_sides_is_no_question",
        "test_an_error_puts_everything_back_and_stop_keeps_what_was_written_after",
        "test_stop_after_a_lost_connection_keeps_what_was_written_since",
        "test_a_cut_off_pull_goes_on",
        "test_a_file_that_cannot_be_read_stops_it_before_a_file_is_touched",
        "test_your_commit_to_a_deleted_file_is_asked_about",
        "test_your_commit_to_a_figure_they_changed_is_asked_about",
        "test_a_spot_settled_in_the_editor_counts",
        "test_settling_a_file_that_is_not_utf8_keeps_its_bytes",
        "test_a_build_file_in_git_that_a_build_changed",
        "test_a_branch_that_follows_another_name_asks_where_to_push",
        "test_pushing_to_the_branch_it_follows_is_remembered",
        "test_a_refused_push_with_a_spot_says_so_and_ends_with_the_error",
        "test_a_commit_made_while_a_cut_off_pull_waits_stays",
        "test_a_commit_made_while_a_cut_off_push_waits_stays_and_is_not_pushed",
        "test_only_the_branch_the_push_began_on_is_pushed",
        "test_commits_after_you_finished_the_rebase_yourself_stay",
        "test_a_commit_made_inside_the_rebase_stays",
        "test_a_rebase_you_took_back_yourself",
        "test_a_rebase_of_your_own_is_left_alone",
        "test_a_spot_is_not_settled_on_another_branch",
        "test_a_spot_whose_file_changed_since_is_not_written_over",
        "test_text_typed_after_the_error_is_named",
        "test_an_error_names_the_text_typed_since_too",
        "test_files_that_keep_changing_stay_as_they_are",
        "test_the_lock_of_a_commit_with_its_editor_open_stays",
        "test_an_old_lock_goes_only_when_no_git_can_hold_it",
        "test_text_only_staged_is_kept_when_the_files_are_as_committed",
        "test_a_repository_inside_the_paper_is_never_touched",
        "test_edits_in_a_submodule_stay",
        "test_text_written_in_a_merge_is_pushed_with_it",
        "test_a_clash_with_a_merge_of_yours",
        "test_a_merge_of_yours_and_a_file_they_deleted",
        "test_a_push_goes_to_the_remote_you_set_for_it",
        "test_lines_that_look_like_git_marks_are_text",
        "test_a_folder_that_is_a_link_to_somewhere_else",
        "test_an_edit_in_a_folder_they_made_a_link",
        "test_two_worktrees_of_a_paper_do_not_end_each_other",
        "test_text_that_a_git_filter_leaves_out_is_kept",
        "test_a_renamed_branch_keeps_its_versions",
        "test_whatever_happens_every_edit_is_in_the_files_or_in_a_saved_version")),
    *(f"api/test_latex_github.py::{t}" for t in (
        "test_the_sign_in_installs_gh_from_its_release_then_signs_in", "test_a_release_that_does_not_match_its_sum")),
    *(f"terminals/test_pages.py::{t}" for t in (  # realpath -e
        "test_fetch", "test_fetch_follows_links", "test_same_folder_names_kept_apart",
        "test_a_relative_page_not_in_the_session_folder_is_found_below_it",
        "test_a_page_that_links_to_a_program_is_not_brought_here",
        "test_a_page_that_links_to_another_page_still_opens")),
    *(f"api/test_terminals.py::{t}" for t in (  # realpath -e
        "test_code_opens_a_page_by_its_full_path_with_its_files", "test_code_page_that_is_gone_says_so")),
    "multirun/test_claim.py::test_a_lock_left_by_a_dead_job_is_taken_over",  # touch -d, stat -c
    *(f"multirun/test_watch.py::{t}" for t in (  # the watcher runs its agent with timeout
        "test_a_failed_job_gets_the_agent_a_note_and_goes_again_at_most_twice",
        "test_an_agent_that_fails_is_not_asked_again_every_look", "test_new_notes_from_another_cluster_go_to_the_"
        "waiting_jobs_once")),
}


def _name(path: Path) -> str:
    return path.relative_to(HERE).as_posix() if path.is_relative_to(HERE) else ""


def _short_base(config) -> Path | None:
    """Linux: a short folder for the tests' own ones when pytest's usual one is too deep for a Unix socket, whose path
    may take 107 characters; None when it fits. 2026-12-22: with a TMPDIR of its own and more than 10 workers it was
    108, and two tests failed that passed alone."""
    room = 107 - len("/run/hpc-hub/askpass-app.sock") - len("/") - 33  # a test's own folder: 30 of its name, a number
    temp = os.environ.get("PYTEST_DEBUG_TEMPROOT") or tempfile.gettempdir()
    try:
        user = getpass.getuser()
    except (KeyError, OSError):  # quiet: a user id without a name, which pytest calls so too
        user = "unknown"
    if len(f"{temp}/pytest-of-{user}/pytest-999/popen-gw99") <= room:
        return None
    return _own_folder("hh", temp if len(f"{temp}/hh12345678/popen-gw99") <= room else "/tmp", config.add_cleanup)


_ALL: list[str] = []  # --part-record: the tests there are, and those that ran (skipped ones too)
_RAN: list[str] = []
_SECONDS: Counter[str] = Counter()  # and how long each file's took, for tests/parts.py
_FAILED: list[str] = []  # for .github/ci/choose_tests.py


def pytest_addoption(parser):
    parser.addoption("--part", type=parts.which, metavar="2/3", help="run one part of the tests (tests/parts.py)")
    parser.addoption("--part-record", metavar="FILE", help="write down which tests there are and which ran")


def pytest_runtest_logfinish(nodeid, location):
    _RAN.append(nodeid)


def pytest_runtest_logreport(report):
    _SECONDS[parts.file_of(report.nodeid)] += report.duration
    if report.failed and report.nodeid not in _FAILED:
        _FAILED.append(report.nodeid)


def pytest_collectreport(report):
    """A test file that can't be imported has no test that fails: the file is written down. With -n the workers send
    these reports to the run that started them."""
    if report.failed and report.nodeid not in _FAILED:
        _FAILED.append(report.nodeid)


def pytest_sessionfinish(session, exitstatus):
    if hasattr(session.config, "workeroutput"):  # a worker of pytest-xdist (-n): the run that started it writes
        session.config.workeroutput["all"] = _ALL
    elif file := session.config.option.part_record:
        part, _ = session.config.option.part or (1, 1)
        seconds = {f: round(s, 1) for f, s in _SECONDS.items()}
        Path(file).write_text(json.dumps({"part": part, "all": _ALL, "ran": _RAN, "seconds": seconds,
                                          "failed": _FAILED, "exit": int(exitstatus)}), encoding="utf-8")


@pytest.hookimpl(optionalhook=True)
def pytest_testnodedown(node, error):
    """With -n only the workers look for the tests. One that found others than the rest has them counted too, so they
    show up as tests that didn't run."""
    _ALL[:] = (Counter(_ALL) | Counter(getattr(node, "workeroutput", {}).get("all", []))).elements()


_OWN = pytest.StashKey[bool]()  # this run made a folder for its tests, which goes at its end. 2026-12-25: those of
# failed runs were kept, 25,000 files and more each, and used up all that /tmp can have


def pytest_terminal_summary(terminalreporter, config):
    if config.stash.get(_OWN, False) and (terminalreporter.stats.keys() & {"failed", "error"}):
        terminalreporter.write_line("The tests' own folders are removed now. To look into them, run the failed test "
                                    "with --basetemp=DIR, a new folder with a short path (pytest empties it first). "
                                    "The stand-in home and settings go in any case.")


def pytest_configure(config):
    if not WINDOWS and not config.option.basetemp:  # a worker of pytest-xdist has its own already
        # macOS: Unix socket paths may not pass 104 characters. A new one each time: a run that a test starts would
        # empty the folder of the run that the test is in
        if own := _own_folder("hh", "/tmp", config.add_cleanup) if MACOS else _short_base(config):
            config.option.basetemp, config.stash[_OWN] = str(own), True
    config.addinivalue_line("markers", "posix: needs a POSIX system (bash, coreutils, Unix sockets)")
    config.addinivalue_line("markers", "gnu: the stand-in cluster needs GNU tools (macOS: Homebrew's, first in PATH)")
    config.addinivalue_line("markers", "alone_on_macos: looks at every program of yours there, so no other test may "
                                       "run at the same time")
    config.addinivalue_line("markers", "keyring_backends: may call credentials' real backend functions "
                                       "(the test stands in for the vault modules itself)")
    config.addinivalue_line("markers", "source_scan: reads the backend's source files rather than running them "
                                       "(left out of mutation runs: mutmut's copy holds every mutant beside the code)")
    config.addinivalue_line("markers", "by_the_clock: fails on a slow computer though the code is right, as it has "
                                       "little time to spare (left out of mutation runs: four at once are slow, and "
                                       "a failure there counts as a bug noticed)")


def pytest_report_header(config):
    lines = []
    if WINDOWS:
        lines.append(f"posix: skipped on Windows: {len(POSIX)} files, {len(POSIX_TESTS)} tests "
                     "(see tests/conftest.py)")
    if MACOS:
        lines.append(f"gnu: {len(GNU_TOOLS)} tests run with " + (", ".join(GNU_PATH) if GNU_PATH else
                     "no GNU tools found: skipped") + " (see tests/conftest.py)")
    return lines


def pytest_collection_modifyitems(config, items):
    for item in items:
        name = _name(Path(str(item.fspath)))
        test = f"{name}::{getattr(item, 'originalname', item.name)}"
        if name in POSIX or test in POSIX_TESTS:
            item.add_marker(pytest.mark.posix)
            if WINDOWS:
                item.add_marker(pytest.mark.skip(reason="posix: the stand-in cluster is the local bash and "
                                                        "Unix tools; runs on Linux"))
        if MACOS and (test in GNU_TOOLS or item.get_closest_marker("gnu")):
            item.add_marker(pytest.mark.gnu)
            if not GNU_PATH:
                item.add_marker(pytest.mark.skip(reason="gnu: the stand-in cluster needs GNU tools (brew install "
                                                        "coreutils findutils gnu-sed grep gnu-tar util-linux rsync)"))
    _ALL[:] = [item.nodeid for item in items]
    if config.option.part:
        part, of = config.option.part
        mine = parts.split(_ALL, of)
        config.hook.pytest_deselected(items=[i for i in items if mine[parts.file_of(i.nodeid)] != part])
        items[:] = [i for i in items if mine[parts.file_of(i.nodeid)] == part]


@pytest.fixture
def sshd(tmp_path, monkeypatch, request):
    """An SSH server in this process (tests/fake_sshd.py) whose files are tmp_path/remote; asyncssh logins see
    only it: no keys, agent, config or known_hosts of yours. Its key is known already, except in a test file that
    says NOTHING_KNOWN = True."""
    pytest.importorskip("asyncssh")
    from tests import fake_sshd
    if not fake_sshd.BASH:
        pytest.skip("no bash to stand in for the cluster's shell")
    from hpc_hub.core import ssh_async

    monkeypatch.setenv("HPC_HUB_SSH", "asyncssh")  # a session here must never start OpenSSH against it
    monkeypatch.setattr(ssh_async, "KNOWN_HOSTS", tmp_path / "ssh" / "known_hosts")
    monkeypatch.setattr(ssh_async, "SYSTEM_KNOWN_HOSTS", tmp_path / "etc" / "ssh_known_hosts")  # never the real one
    monkeypatch.setattr(ssh_async, "OPTIONS", {"client_keys": None, "agent_path": None, "config": []})
    server = fake_sshd.FakeSshd(tmp_path / "remote")
    server.start()
    if not getattr(request.module, "NOTHING_KNOWN", False):
        ssh_async.KNOWN_HOSTS.parent.mkdir(parents=True)
        ssh_async.KNOWN_HOSTS.write_text(f"* {server.public()}\n")  # on whatever port it starts again
    yield server
    server.stop()


@pytest.fixture
def trace(tmp_path):
    """Opt in: a TraceRecorder (tests/trace/recorder.py) the fakes write what they saw to. At teardown the checker
    must find no contradiction: no second job for one intent, no push you didn't ask for, no job let go on a poll
    that didn't say it ended. The trace stays in tmp_path/trace.jsonl to read."""
    from tests.trace.recorder import TraceRecorder
    recorder = TraceRecorder(tmp_path / "trace.jsonl")
    yield recorder
    recorder.verify()


@pytest.fixture(autouse=True)
def _gnu_tools_for_the_stand_in_cluster(request, monkeypatch):
    """macOS: a test whose stand-in cluster needs GNU tools gets Homebrew's first in PATH, as a cluster has them.
    The other tests keep macOS's own, so the app's code that runs on the Mac is tested with what a Mac has."""
    if GNU_PATH and request.node.get_closest_marker("gnu"):
        monkeypatch.setenv("PATH", os.pathsep.join([*GNU_PATH, os.environ.get("PATH", "")]))


@pytest.fixture(autouse=True)
def _saves_end_soon(monkeypatch):
    """A save that never ends is a failed test with a name after 30 seconds, not a run that stands still: the app
    itself waits 5 minutes for a slow cluster."""
    from hpc_hub.files import remote_fs
    monkeypatch.setattr(remote_fs.pipe, "__defaults__", (30,))


@pytest.fixture(autouse=True)
def _no_mailbox_reader_left():
    """A mailbox reader a test starts (multirun's api.poller(), started by a cluster coming up) stops with the test.
    Left running, it read the next test's stand-in clusters too and answered a request that test's own reader was
    answering: two setups in one project raced in git, about 1 run in 10 (test_a_no_in_the_app_runs_nothing)."""
    from hpc_hub.multirun import mailbox
    started: list = []
    real = mailbox.Poller.start

    def start(self):
        started.append(self)
        return real(self)

    mailbox.Poller.start = start
    try:
        yield
    finally:
        mailbox.Poller.start = real
        for p in started:
            p.stop.set()


@pytest.fixture(autouse=True)
def _no_cluster_home_kept(monkeypatch):
    """files/remote_fs.py keeps each sign-in's home folder, and the projects API when each cluster's shared list was
    read. The next test's "wulver" is another folder: with the last one's kept, its shared list was read and written
    there."""
    if fs := sys.modules.get("hpc_hub.files.remote_fs"):
        monkeypatch.setattr(fs, "_homes", weakref.WeakKeyDictionary())
    if api := sys.modules.get("hpc_hub.api.methods.projects"):
        monkeypatch.setattr(api, "_synced", {})


@pytest.fixture(autouse=True)
def _no_host_key_looked_for(monkeypatch, request):
    """A sign-in to a made-up server looks for no key: its made-up port can be the one where another test's SSH server
    listens at that moment. Not for a test with an SSH server of its own."""
    if "sshd" in request.fixturenames or getattr(request.module, "NOTHING_KNOWN", False):
        return
    try:
        from hpc_hub.core import new_host_key
    except ImportError:  # quiet: no asyncssh here, and no look without it
        return

    def nobody(m, config, kinds):
        raise OSError("no server in this test")
    monkeypatch.setattr(new_host_key, "_shown", nobody)


@pytest.fixture(autouse=True)
def _no_ssh_g(monkeypatch):
    """OpenSSH's own known_hosts files, which ssh -G says for a cluster, are its defaults in a
    test: no test runs the computer's ssh for them (tests that count the commands a login runs saw it)."""
    from hpc_hub.core import ssh, ssh_async
    known = str(ssh_async.SYSTEM_KNOWN_HOSTS)
    monkeypatch.setattr(ssh, "_known_files", lambda host, port: ([known, known + "2"], [str(ssh_async.KNOWN_HOSTS)]))


@pytest.fixture(autouse=True)
def _no_sign_ins_of_this_computer(monkeypatch):
    """A VPN sign-in ends the ones an app that quit left waiting. In a test there are none: it never looks at the
    computer's own programs, which can be yours or another test's (test_vpn_stale.py looks at those it started)."""
    from hpc_hub.connect import vpn
    monkeypatch.setattr(vpn, "_sign_ins", lambda: [])


@pytest.fixture(autouse=True)
def _one_test_alone(request, tmp_path_factory):
    """With pytest-xdist on macOS: a test marked alone_on_macos waits until those of the other workers are over, and
    no new one starts before it ends. Stop says there that some may be left while any program without a parent began
    since (core/remote.py), and other tests start such programs all the time."""
    if not (MACOS and hasattr(request.config, "workerinput")):
        yield
        return
    import fcntl
    alone = request.node.get_closest_marker("alone_on_macos")
    shared = tmp_path_factory.getbasetemp().parent  # the run's own folder, of all its workers
    with open(shared / "door", "w") as door, open(shared / "room", "w") as room:
        fcntl.flock(door, fcntl.LOCK_EX)  # the one that wants to be alone keeps the door shut while it waits
        fcntl.flock(room, fcntl.LOCK_EX if alone else fcntl.LOCK_SH)
        fcntl.flock(door, fcntl.LOCK_UN)
        if alone:  # ps says whole seconds, and Stop allows for one more: what the others started last must be older
            time.sleep(2.5)
        yield


@pytest.fixture
def gives_up_soon(monkeypatch):
    """For a program that doesn't end: a stop (core/noted.py) asks it as often as always and gives up after 3 seconds
    instead of 8. tests/core/test_noted.py has one with the real times."""
    from hpc_hub.core import noted
    assert noted.SH.count("else sleep 0.5; fi") == 1
    monkeypatch.setattr(noted, "SH", noted.SH.replace("else sleep 0.5; fi", "else sleep 0.15; fi"))


@pytest.fixture(autouse=True, scope="session")
def _no_name_lookups_for_test_servers():
    """HTTPServer asks DNS for the name of 127.0.0.1 (socket.getfqdn): 35 seconds for each one on GitHub's Macs. The
    app's own servers don't ask (pdf/readaloud/stream.py). Only there: elsewhere one that did would still be seen."""
    with pytest.MonkeyPatch.context() as mp:
        if MACOS:
            mp.setattr(socket, "getfqdn", lambda name="": name or "localhost")
        yield


@pytest.fixture(autouse=True)
def _own_cache_folder(tmp_path_factory, monkeypatch):
    """Logs and the chat lists the app keeps go to a temporary folder, never the user's ~/.cache."""
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path_factory.mktemp("cache")))


@pytest.fixture(autouse=True)
def _never_the_real_keyring(request, monkeypatch):
    """Every test gets an in-memory keyring, so none can read, change or delete the logins of whoever runs the
    tests (a missed monkeypatch once called the real one). Tests marked keyring_backends stub the vaults
    themselves. Either way the logins kept in memory start empty."""
    from hpc_hub.core import credentials
    monkeypatch.setattr(credentials, "_cache", {})
    if request.node.get_closest_marker("keyring_backends"):
        yield
        return
    store: dict = {}
    key = lambda attrs: tuple(sorted(attrs.items()))  # noqa: E731
    monkeypatch.setattr(credentials, "_store", lambda attrs, label, secret: store.__setitem__(key(attrs), secret))
    monkeypatch.setattr(credentials, "_lookup", lambda attrs: store.get(key(attrs)))
    monkeypatch.setattr(credentials, "_clear", lambda attrs: store.pop(key(attrs), None))
    yield



@pytest.fixture(autouse=True)
def _no_version_lookups_on_the_web(monkeypatch):
    """Tools' newest-version lookups never reach the web in a test (2026-12-16: a test on GitHub's macOS machine
    asked GitHub for uv's newest release and waited 4 s for "timed out"). Tests that want versions stub newest.get
    or newest.SOURCES themselves, which wins over this."""
    from hpc_hub.agents import newest

    def offline(url: str) -> str:
        raise OSError(f"no web in tests: {url}")
    monkeypatch.setattr(newest, "get", offline)
    newest.forget()
    yield
    newest.forget()


# The mutation job tests a copy of the tree, mutants/, where each script holds all its mutants: too long for the command
# that puts hpchub-size on a cluster, and not Python 3.6. Tests that install it get the scripts as shipped.
if job_size.SIZING.parents[2].name == "mutants":
    job_size.SIZING = job_size.SIZING.parents[3] / "hpc_hub" / "compute" / "sizing"
