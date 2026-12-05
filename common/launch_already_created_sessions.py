"""Open sessions that already exist on Posit Workbench (e.g. ones created
through the API by common.api_helper) in the browser, one tab per session,
and run an R script in all of them at once.

The tabs stay open so callers can keep working in each session's IDE; close
them with close_launched_sessions() when done. The sessions keep running.
"""
import posixpath
from collections import namedtuple

from config.config import env
from common.evidence import save_screenshot
from common.rstudio_console_commands import (
    get_console_output, r_source_command, recover_console, wait_for_console_ready)
from common.rstudio_session_helper import is_session_alive, open_existing_session
from common.script_outputs import check_console_run_summary, check_output_file, read_run_summary
from common.script_timings import new_run_record, submit_in_each, wait_for_console_runs
from common.session_actions import close_all_editor_files, recreate_session_folder, set_session_working_directory
from common.step_log import log_step

API_SESSION_NAME_PREFIX = "AUTO_API_SESSION_"
API_SESSION_START = int(env("API_SESSION_START", "105"))
API_SESSION_END = int(env("API_SESSION_END", "109"))

# A suspended session is resumed when opened, which takes longer than
# joining an Active one.
OPEN_SESSION_TIMEOUT_MS = int(env("OPEN_SESSION_TIMEOUT_MS", "120000"))
# How long to wait, after the IDE shows, for the console to answer commands
# (a resumed session may still be restoring its workspace).
CONSOLE_READY_TIMEOUT_MS = int(env("CONSOLE_READY_TIMEOUT_MS", "120000"))
# Tries (and the wait between them) for setting a session's working
# directory before its script runs
SETWD_ATTEMPTS = int(env("SETWD_ATTEMPTS", "2"))
SETWD_RETRY_WAIT_S = int(env("SETWD_RETRY_WAIT_S", "10"))

# page is the tab showing the session's IDE (None if it failed to open);
# launch is the SessionLaunch from open_existing_session(); error is None
# on success, else why the session could not be opened.
LaunchedSession = namedtuple("LaunchedSession", ["session_name", "page", "launch", "error"])


def api_session_names(start=API_SESSION_START, end=API_SESSION_END, prefix=API_SESSION_NAME_PREFIX):
    """[<prefix><start>, ..., <prefix><end>], end inclusive. Defaults to
    AUTO_API_SESSION_105 .. AUTO_API_SESSION_109."""
    return ["%s%d" % (prefix, n) for n in range(start, end + 1)]


def launch_already_created_session(context, home_url, session_name, timeout_ms=OPEN_SESSION_TIMEOUT_MS):
    """Open the existing session `session_name` in a new tab of `context`
    and wait for its IDE and for the console to answer commands. Returns a
    LaunchedSession; the tab stays open on success and is closed on failure.
    """
    page = context.new_page()
    try:
        launch = open_existing_session(page, home_url, session_name, timeout_ms=timeout_ms)
        if not is_session_alive(page):
            raise RuntimeError("session %s did not show its IDE after opening" % session_name)
        ready_s = wait_for_console_ready(page, timeout_ms=CONSOLE_READY_TIMEOUT_MS)
        close_all_editor_files(page, session_name)
    except Exception as exc:
        page.close()
        print("\n[rstudio-local] session %s could not be opened: %s" % (session_name, exc))
        return LaunchedSession(session_name=session_name, page=None, launch=None, error=str(exc))

    print(
        "\n[rstudio-local] session %s opened in %.2fs, console ready %.2fs later"
        % (session_name, launch.elapsed_s, ready_s)
    )
    return LaunchedSession(session_name=session_name, page=page, launch=launch, error=None)


def launch_already_created_sessions(context, home_url, session_names=None, timeout_ms=OPEN_SESSION_TIMEOUT_MS):
    """launch_already_created_session() for each name in `session_names`
    (default api_session_names()), each in its own tab. One session failing
    to open does not stop the rest.

    Returns one LaunchedSession per name, in order. Check `.error` for
    failures and pass the result to close_launched_sessions() when done.
    """
    return [
        launch_already_created_session(context, home_url, name, timeout_ms=timeout_ms)
        for name in (session_names if session_names is not None else api_session_names())
    ]


def prepare_session_folders(launched, working_dir=None, per_session_dir=False, session_folders=None):
    """The per-session setup of run_script_in_launched_sessions(), on its own
    so a caller can do it before the scripts start (e.g. before waiting for
    other browsers) and then start them all within seconds: in each session
    that opened, setwd to `working_dir` (default RSTUDIO_WORKING_DIR; skipped
    if neither is set), or with per_session_dir to its own
    `working_dir`/<session name> folder (emptied first: data left there by an
    earlier run is deleted, see recreate_session_folder()), with
    SETWD_ATTEMPTS tries. `session_folders` ({session name: folder name})
    names a session's folder other than after the session.

    Returns {session name: (session folder or None, error or None)} for the
    sessions that opened; pass it to run_script_in_launched_sessions(prepared=...).
    """
    if per_session_dir and not working_dir:
        raise ValueError("per_session_dir needs a working_dir")
    prepared = {}
    for session in launched:
        if session.error:
            continue
        folder = (session_folders or {}).get(session.session_name, session.session_name)
        session_dir = posixpath.join(working_dir, folder) if per_session_dir else None
        for attempt in range(1, SETWD_ATTEMPTS + 1):
            try:
                if session_dir:
                    recreate_session_folder(session.page, working_dir, folder)
                if set_session_working_directory(session.page, path=session_dir or working_dir):
                    log_step("Working directory set to %s in session %s%s", session_dir or working_dir,
                             session.session_name, " (the script's output goes here)" if session_dir else "")
                prepared[session.session_name] = (session_dir, None)
                break
            except Exception as exc:
                # A tab that is busy (many tabs open) can miss one console read; try again
                if attempt < SETWD_ATTEMPTS:
                    log_step("Could not set the working directory in session %s (attempt %d of %d), "
                             "pressing Esc in its console and retrying once R answers: %s",
                             session.session_name, attempt, SETWD_ATTEMPTS, exc)
                    session.page.wait_for_timeout(SETWD_RETRY_WAIT_S * 1000)
                    # a console stuck on an unfinished command takes no more: clear it first
                    recover_console(session.page, timeout_ms=CONSOLE_READY_TIMEOUT_MS)
                    continue
                prepared[session.session_name] = (session_dir, exc)
                log_step("Could not set the working directory in session %s: %s", session.session_name, exc)
                save_screenshot(session.page, "setwd_failed_%s.png" % session.session_name, always=True)
                report_console_timeout(session.page, session.session_name)
    return prepared


def run_script_in_launched_sessions(launched, script_path, working_dir=None, timeout_ms=1800000,
                                    poll_interval_ms=500, output_path=None, per_session_dir=False,
                                    delete_output=False, on_poll=None, prepared=None, summary_file=None,
                                    after_run=None, plain_source=False):
    """In each session from launch_already_created_sessions(), setwd to
    `working_dir` (default RSTUDIO_WORKING_DIR; skipped if neither is set),
    or with per_session_dir to its own `working_dir`/<session name> folder
    (emptied first: data left there by an earlier run is deleted, see
    recreate_session_folder()). Then source `script_path` in every console and
    wait for all runs together, so the scripts run concurrently. With
    `prepared` (from prepare_session_folders(), same arguments) that setup
    was done already and the scripts are started straight away.
    `script_path` can also be {session name: script path}, a script of its
    own per session.

    With `output_path` (relative paths resolve against the working
    directory), a run only counts as "ok" if that file exists once the
    script has finished; with delete_output it is then deleted (and the
    per-session folder too, if left empty). on_poll, if given, is called
    once per polling round so callers can drive other sessions meanwhile;
    keep it quick. Tabs are left open. With `summary_file` (the script's run
    summary, e.g. "pmx_10kb_output/logs/run_summary.txt") its figures -
    replicates, runtime, why it stopped - are added to each finished run's
    record first (read_run_summary()), before the output is deleted; without
    it, a run summary the script printed to its console is read instead
    (check_console_run_summary()). Either way a summary showing the script
    stopped on an error, or fitted no study, fails the run. `after_run`, if
    given, is called as after_run(page, record) once a session's script has
    finished, before its output is checked (e.g. to read more figures into
    the record); it runs in the browser's thread, so keep Allure out of it.
    plain_source: clear each console and type only source('<script>'), as a
    person would, instead of the tryCatch() wrapper (submit_in_each(plain=True)).

    Returns one run record per session (see common.script_timings); sessions
    that failed to open are recorded as such.
    """
    if prepared is None:
        prepared = prepare_session_folders(launched, working_dir, per_session_dir)
    scripts = script_path if isinstance(script_path, dict) else None
    what = "R script" if scripts else "R script %s" % posixpath.basename(script_path)
    runs, ready = [], []

    for session in launched:
        record = new_run_record(session.session_name)
        runs.append(record)
        if session.error:
            record["status"] = "open failed: %s" % session.error
            continue
        session_dir, error = prepared.get(session.session_name, (None, "its working directory was not set"))
        if error is not None:
            # an after_prepare step (e.g. a setup) can name its own failure
            record["status"] = "%s: %s" % (getattr(error, "status_prefix", "setwd failed"), error)
            continue
        ready.append((session.page, record, session_dir))

    def _on_done(page, record, session_dir):
        if summary_file:
            read_run_summary(page, record, summary_file)
        else:
            check_console_run_summary(page, record)
        if after_run is not None:
            after_run(page, record)
        if output_path:
            check_output_file(page, record, output_path, delete=delete_output, remove_dir=session_dir)

    if scripts:
        pending = []
        for path in dict.fromkeys(scripts[record["session_name"]] for _, record, _ in ready):
            pending += submit_in_each([r for r in ready if scripts[r[1]["session_name"]] == path],
                                      r_source_command(path, plain=plain_source),
                                      what="R script %s" % posixpath.basename(path), plain=plain_source)
    else:
        pending = submit_in_each(ready, r_source_command(script_path, plain=plain_source), what=what,
                                 plain=plain_source)
    wait_for_console_runs(
        pending, timeout_ms, poll_interval_ms, on_done=_on_done,
        on_timeout=lambda page, record, _: report_console_timeout(page, record["session_name"]), on_poll=on_poll,
        what=what,
    )
    return runs


def report_console_timeout(page, session_name, tail_lines=15):
    """Print the end of a timed-out session's console, to show whether the
    command was never submitted, errored or is still running (the timeout
    screenshot is taken by wait_for_console_runs()). Errors are printed,
    not raised.
    """
    try:
        tail = get_console_output(page).strip().splitlines()[-tail_lines:]
        print("\n[rstudio-local] session %s timed out; console ends with:\n%s" % (session_name, "\n".join(tail)))
    except Exception as exc:
        print("\n[rstudio-local] session %s timed out; could not capture its console: %s" % (session_name, exc))


def close_launched_sessions(launched):
    """Close the tabs opened by launch_already_created_sessions(). The
    sessions themselves keep running on the server."""
    for session in launched:
        if session.page is not None:
            try:
                session.page.close()
            except Exception:
                pass  # already closed (e.g. the browser went away)
