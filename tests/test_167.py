"""US-167, mrgsolve scenario 1: one new RStudio Pro session sources the
mrgsolve simulation script run_mrgsolve.R (TEST_167_SCRIPT) in its console
and the run is timed.

The test does not limit how long the script runs: the run time is set in the
R script itself (TARGET_SECONDS), and the test simply waits until the script
stops on its own. No output file is checked.

Every run gets its own folder on the server,
<TEST_167_WORKING_DIR (blank = the folder TEST_167_SCRIPT is in)>/MRGSOLVE_VALIDATION_<datetime>/
(e.g. MRGSOLVE_VALIDATION_20261109-143005), which is the session's working
directory: everything the script writes stays there (never deleted).

Metrics, as in test_mrgsolve_concurrent.py: the session's timing goes to
evidence/rstudio_script_timings_<TIMINGS_LABEL>.csv and the overall summary
to evidence/rstudio_concurrent_summary_<TIMINGS_LABEL>.json, with the session
time charts (common/session_time_report.py); the script's
mrgsolve_run_summary_PID_<run id>.csv is read into
evidence/mrgsolve_run_summary_<TIMINGS_LABEL>.csv. All are attached to Allure.

The console is kept as a person would leave it. Step 3: the Files pane is
opened on the run folder, the console cleared and setwd('<run folder>') typed
there (screenshot working_directory_set_<session>.png), then getwd() typed to
confirm it (screenshot working_directory_confirmed_<session>.png). Step 4: the console
is cleared again and only source('<TEST_167_SCRIPT>') typed - no wrapper
command (common/rstudio_console_commands.py, submit_plain_console_command());
the console is screenshotted as soon as the command is in
(console_input_<session>.png) and once the script prints its start banner
(script_started_<session>.png).

The browser always opens visible and maximized (with or without --headed),
and every screenshot (login, session launch, working directory, packages,
libraries, script opened, script started, script finished, failures) is of
the whole screen - browser address bar and taskbar
date and time included (common/evidence.py).

Step 5: after getwd(), the R packages the script needs (TEST_167_PACKAGES,
default mrgsolve, dplyr, ggplot2) are installed by typing
install.packages(c("mrgsolve", "dplyr", "ggplot2")) in the console
(screenshots packages_install_started_<session>.png and
packages_installed_<session>.png). Step 6: library(mrgsolve), library(dplyr),
library(ggplot2) are typed one by one to confirm them (screenshot
libraries_loaded_<session>.png); an error in either step fails the session
before the script starts. Step 7: the script is opened in the editor by
typing file.edit('<TEST_167_SCRIPT>') and its TARGET_SECONDS setting
(the run time, e.g. TARGET_SECONDS <- 20 * 60) is scrolled into view - not
selected - and screenshotted (script_opened_<session>.png); the line is also logged.
Then every editor tab is closed (without saving), so the left side shows
only the console, and screenshotted (editor_tabs_closed_<session>.png).
"""
import posixpath
import time

import pytest

from common.concurrent_sessions import run_script_in_concurrent_sessions
from common.evidence import full_screen_screenshots, save_screenshot
from common.mrgsolve_summary import read_mrgsolve_summary, report_run_summaries
from common.result_printing import summarize_concurrent_runs
from common.rstudio_files import close_all_editor_files
from common.rstudio_console_commands import (arm_plain_commands, clear_console, get_console_output,
                                             r_single_quoted, r_string, run_console_command,
                                             type_plain_command, wait_for_console_command)
from common.script_timings import script_timings_csv_path, write_script_timings_csv
from common.session_naming_logic import TEST_167_SESSION_NAME
from common.session_time_report import describe_run, generate_session_time_report
from common.step_log import log_step
from config.config import env

pytestmark = pytest.mark.rstudio_local

SESSION_COUNT = 1
BROWSER_COUNT = 1
USER = int(env("TEST_167_USER", "1"))
SESSION_NAMES = [TEST_167_SESSION_NAME]
# Checked in the test, not here: a missing setting skips only this test
# instead of failing the collection of every other one.
SCRIPT_PATH = env("TEST_167_SCRIPT")
# Folder the run folder goes in (blank = the folder TEST_167_SCRIPT is in)
WORKING_DIR = env("TEST_167_WORKING_DIR") or (posixpath.dirname(SCRIPT_PATH) if SCRIPT_PATH else None)
RUN_STARTED = time.strftime("%Y%m%d-%H%M%S")
# This run's own folder on the server - the session's working directory
RUN_FOLDER = "MRGSOLVE_VALIDATION_%s" % RUN_STARTED
RUN_DIR = posixpath.join(WORKING_DIR, RUN_FOLDER) if WORKING_DIR else None
LAUNCH_ATTEMPTS = int(env("TEST_167_LAUNCH_ATTEMPTS", "3"))
# Longest one session launch attempt may take, in minutes
LAUNCH_TIMEOUT_MIN = float(env("TEST_167_LAUNCH_TIMEOUT_MIN", "3"))
LAUNCH_RETRY_WAIT_S = int(env("TEST_167_LAUNCH_RETRY_WAIT_S", "15"))
# How often the console is checked for the end of the script
POLL_INTERVAL_MS = int(env("TEST_167_POLL_MS", "500"))
# Slow-session limit drawn on the session time chart (blank = none)
THRESHOLD_S = float(env("TEST_167_THRESHOLD_S") or 0) or None
# The test never stops the script: the R script sets its own run time and
# stops by itself. The shared runner needs a number, so it gets one far
# beyond any real run (7 days, in minutes) - it is not a test duration.
NO_LIMIT_MIN = 7 * 24 * 60
# Same name as the run folder: this run's CSV, charts and summary never
# overwrite another run's
TIMINGS_LABEL = RUN_FOLDER
# Step 5: packages installed with install.packages() before the script runs
PACKAGES = [p.strip() for p in env("TEST_167_PACKAGES", "mrgsolve,dplyr,ggplot2").split(",") if p.strip()]
INSTALL_COMMAND = "install.packages(c(%s))" % ", ".join(r_string(p) for p in PACKAGES)
# Step 6: each package loaded to confirm the install
LIBRARY_COMMANDS = ["library(%s)" % p for p in PACKAGES]
# Longest one library() may take
LIBRARY_TIMEOUT_S = 300
# Longest the install may take (mrgsolve compiles from source on Linux)
INSTALL_TIMEOUT_MIN = float(env("TEST_167_INSTALL_TIMEOUT_MIN", "60"))
# Step 7: the setting shown when the script is opened in the editor
SCRIPT_SETTING = "TARGET_SECONDS"
OPEN_SCRIPT_TIMEOUT_S = 60
# Closing the editor tabs after step 7: the console command plus the wait for the tabs to go
CLOSE_TABS_S = 60
# Longest steps 3 to 7 (after_prepare) may take per browser
SHOW_WORKING_DIR_S = (120 + INSTALL_TIMEOUT_MIN * 60 + LIBRARY_TIMEOUT_S * len(LIBRARY_COMMANDS)
                      + OPEN_SCRIPT_TIMEOUT_S + CLOSE_TABS_S)


class PackageInstallFailed(RuntimeError):
    """Step 5 or 6 failed; the session's run is recorded as "package install failed: ..."."""
    status_prefix = "package install failed"


class OpenScriptFailed(RuntimeError):
    """Step 7 failed; the session's run is recorded as "open script failed: ..."."""
    status_prefix = "open script failed"


# Finds the editor (not the console) holding the script and scrolls the line
# that sets `setting` (e.g. TARGET_SECONDS <- 20 * 60) into view, without
# selecting anything. Returns that line's text, or null while the file is
# not open yet.
_SHOW_SETTING_JS = """(setting) => {
    const sets = new RegExp('^\\\\s*' + setting + '\\\\s*(<-|=)');
    for (const el of document.querySelectorAll('.ace_editor')) {
        if (el.closest('#rstudio_console_input') || !el.offsetParent) continue;
        const editor = el.env && el.env.editor;
        if (!editor) continue;
        const lines = editor.session.getDocument().getAllLines();
        const row = lines.findIndex(l => sets.test(l));
        if (row < 0) continue;
        editor.clearSelection();
        editor.scrollToLine(row, true, false, () => {});
        return lines[row].trim();
    }
    return null;
}"""

# Number of source editors (script tabs) still showing - the console's own
# editor does not count. 0 once every tab is closed.
_VISIBLE_SOURCE_EDITORS_JS = """() => Array.from(document.querySelectorAll('.ace_editor'))
    .filter(el => !el.closest('#rstudio_console_input') && el.offsetParent).length"""
# The same editors, described (id / class) for the log
_REMAINING_EDITORS_JS = """() => Array.from(document.querySelectorAll('.ace_editor'))
    .filter(el => !el.closest('#rstudio_console_input') && el.offsetParent)
    .map(el => (el.id || '(no id)') + ' [' + el.className + ']').join('; ')"""
CLOSE_TABS_TIMEOUT_S = 30


def show_working_directory(launched, prepared):
    """Test step 3, as a person does it, once the runner has created the
    run folder and set it as the working directory: Files pane on the run
    folder -> clear the console -> type setwd('<run folder>') -> screenshot
    -> type getwd() and check it prints the run folder -> screenshot. Then
    test step 5: type install.packages(c(...)) -> screenshot -> wait until
    it ends -> screenshot; test step 6: type library(<package>) for each,
    waiting for each, -> screenshot; test step 7: file.edit('<script>'),
    TARGET_SECONDS line in view -> screenshot -> close all editor tabs,
    only the console left -> screenshot. A session
    where this fails is marked failed in `prepared`, so its script is not
    run."""
    for session in launched:
        folder, error = prepared.get(session.session_name, (None, None))
        if error is not None or not folder:
            continue
        page = session.page
        try:
            run_console_command(page, "if (exists('.rs.api.filesPaneNavigate')) .rs.api.filesPaneNavigate(%s)"
                                % r_string(folder), timeout_ms=60000)
            # Set R up now to report the end of step 5's install and of each of
            # step 6's library() calls, so that no setup command shows in the
            # console between getwd() and them
            markers = arm_plain_commands(page, [INSTALL_COMMAND] + LIBRARY_COMMANDS)
            clear_console(page)
            type_plain_command(page, "setwd(%s)" % r_single_quoted(folder))
            page.wait_for_timeout(1500)  # setwd answers at once; let the console settle
            if "Error" in get_console_output(page):
                raise RuntimeError("setwd(%s) failed: %s" % (folder, " ".join(get_console_output(page).split())[:300]))
            log_step("Working directory set to %s in session %s with setwd() in the console",
                     folder, session.session_name)
            save_screenshot(page, "working_directory_set_%s.png" % session.session_name, always=True)
            # Confirm it: getwd() prints [1] "<run folder>"
            type_plain_command(page, "getwd()")
            expected = '"%s"' % folder.rstrip("/")
            deadline = time.time() + 30
            while expected not in get_console_output(page):
                if time.time() > deadline:
                    raise RuntimeError("getwd() did not show %s: %s"
                                       % (folder, " ".join(get_console_output(page).split())[-300:]))
                page.wait_for_timeout(500)
            log_step("getwd() confirms the working directory %s in session %s", folder, session.session_name)
            save_screenshot(page, "working_directory_confirmed_%s.png" % session.session_name, always=True)
        except Exception as exc:
            log_step("Could not set the working directory with setwd() in session %s: %s", session.session_name, exc)
            save_screenshot(page, "working_directory_failed_%s.png" % session.session_name, always=True)
            prepared[session.session_name] = (folder, exc)
            continue
        try:
            install_packages(page, session.session_name, markers[0])
            load_libraries(page, session.session_name, markers[1:])
        except Exception as exc:
            log_step("Could not install the packages in session %s: %s", session.session_name, exc)
            save_screenshot(page, "packages_install_failed_%s.png" % session.session_name, always=True)
            prepared[session.session_name] = (folder, PackageInstallFailed(" ".join(str(exc).split())[:300]))
            continue
        try:
            open_script(page, session.session_name)
        except Exception as exc:
            log_step("Could not open %s in the editor in session %s: %s", SCRIPT_PATH, session.session_name, exc)
            save_screenshot(page, "script_open_failed_%s.png" % session.session_name, always=True)
            prepared[session.session_name] = (folder, OpenScriptFailed(" ".join(str(exc).split())[:300]))


def install_packages(page, session_name, marker):
    """Test step 5: type INSTALL_COMMAND in the console as it is (armed
    with arm_plain_commands(), `marker`), screenshot, wait until it ends,
    screenshot. install.packages() only warns when a package fails to
    install: step 6's library() calls are the check."""
    started = type_plain_command(page, INSTALL_COMMAND)
    log_step("%s typed in session %s", INSTALL_COMMAND, session_name)
    save_screenshot(page, "packages_install_started_%s.png" % session_name, always=True)
    seconds = wait_for_console_command(page, marker, started, timeout_ms=int(INSTALL_TIMEOUT_MIN * 60000))
    log_step("%s finished in session %s after %.0fs", INSTALL_COMMAND, session_name, seconds)
    save_screenshot(page, "packages_installed_%s.png" % session_name, always=True)


def load_libraries(page, session_name, markers):
    """Test step 6: type each of LIBRARY_COMMANDS in the console as it is
    (armed with arm_plain_commands(), `markers`), waiting for each - an
    error (e.g. there is no package called ...) raises - then screenshot."""
    for command, marker in zip(LIBRARY_COMMANDS, markers):
        started = type_plain_command(page, command)
        seconds = wait_for_console_command(page, marker, started, timeout_ms=LIBRARY_TIMEOUT_S * 1000)
        log_step("%s loaded without errors in session %s (%.1fs)", command, session_name, seconds)
    save_screenshot(page, "libraries_loaded_%s.png" % session_name, always=True)


def open_script(page, session_name):
    """Test step 7: type file.edit('<script>') in the console, wait until
    the script shows in the editor, scroll its SCRIPT_SETTING line
    (TARGET_SECONDS <- 20 * 60, the run time) into view - nothing selected -
    and screenshot it."""
    type_plain_command(page, "file.edit(%s)" % r_single_quoted(SCRIPT_PATH))
    deadline = time.time() + OPEN_SCRIPT_TIMEOUT_S
    line = None
    while line is None:
        if time.time() > deadline:
            raise RuntimeError("%s did not open in the editor, or has no %s" % (SCRIPT_PATH, SCRIPT_SETTING))
        page.wait_for_timeout(500)
        line = page.evaluate(_SHOW_SETTING_JS, SCRIPT_SETTING)
    page.wait_for_timeout(500)  # let the editor scroll and repaint
    log_step("%s opened in the editor in session %s: %s", posixpath.basename(SCRIPT_PATH), session_name, line)
    save_screenshot(page, "script_opened_%s.png" % session_name, always=True)
    close_editor_tabs(page, session_name)


def close_editor_tabs(page, session_name):
    """After step 7's screenshot: close every tab in the editor (the script
    and any file left open by an earlier run, without saving), so the left
    side of the IDE shows only the console, and screenshot it
    (editor_tabs_closed_<session>.png). An editor still showing after
    CLOSE_TABS_TIMEOUT_S is logged, not raised."""
    close_all_editor_files(page, session_name)
    deadline = time.time() + CLOSE_TABS_TIMEOUT_S
    while page.evaluate(_VISIBLE_SOURCE_EDITORS_JS):
        if time.time() > deadline:
            # Not a failure: RStudio can keep other ace editors on screen
            # (not script tabs), and this step only tidies the view
            log_step("Session %s: %s still visible after closing all editor tabs - going on",
                     session_name, page.evaluate(_REMAINING_EDITORS_JS))
            break
        page.wait_for_timeout(500)
    else:
        log_step("All editor tabs closed in session %s: only the console is on the left", session_name)
    page.wait_for_timeout(1000)  # let the console grow into the source pane's space
    save_screenshot(page, "editor_tabs_closed_%s.png" % session_name, always=True)


def test_mrgsolve_single_session_167(browser_name, browser_type_launch_args, browser_context_args):
    """The mrgsolve R script runs in one new session until it stops by
    itself, in this run's MRGSOLVE_VALIDATION_<datetime> folder; its
    timing and run summary are reported.

    Flow: login -> quit a leftover session with this name -> launch the
    session -> create the run folder, setwd there -> Files pane on it, clear
    the console, type setwd('<run folder>'), screenshot -> type getwd(),
    check it shows the run folder, screenshot -> clear the console,
    type source('<script>'), screenshot -> wait until it finishes -> read its run summary -> close tab -> quit the
    session -> timings CSV, charts and run summary table
    """
    if not SCRIPT_PATH:
        pytest.skip("TEST_167_SCRIPT is not set - set it in .env (on Jenkins: in the environment's .env "
                    "credential) to the path of run_mrgsolve.R")
    print("\n[rstudio-local] test_167 run folder: %s" % RUN_DIR)
    # Always a visible, maximized browser (even without --headed): every
    # screenshot is of the whole screen, address bar and taskbar date and
    # time included
    launch_args = {**browser_type_launch_args, "headless": False}
    context_args = {**browser_context_args, "no_viewport": True}
    with full_screen_screenshots():
        runs, errors = run_script_in_concurrent_sessions(
            browser_name, launch_args, context_args, USER, SESSION_NAMES, BROWSER_COUNT,
            TIMINGS_LABEL, SCRIPT_PATH, WORKING_DIR, None, int(NO_LIMIT_MIN * 60000),
            attempts=LAUNCH_ATTEMPTS, launch_timeout_ms=int(LAUNCH_TIMEOUT_MIN * 60000),
            retry_wait_s=LAUNCH_RETRY_WAIT_S,
            delete_output=False, poll_interval_ms=POLL_INTERVAL_MS,
            session_folders={name: RUN_FOLDER for name in SESSION_NAMES},
            after_run=read_mrgsolve_summary,
            after_prepare=show_working_directory, after_prepare_s=SHOW_WORKING_DIR_S,
            plain_source=True,
        )
    timings_csv = script_timings_csv_path(TIMINGS_LABEL)
    write_script_timings_csv(timings_csv, runs)
    summarize_concurrent_runs(runs, TIMINGS_LABEL, SESSION_COUNT, BROWSER_COUNT)
    report_run_summaries(runs, TIMINGS_LABEL, describe_run(SESSION_COUNT, BROWSER_COUNT, USER), RUN_DIR)
    generate_session_time_report(
        timings_csv, title="Time taken - test_167 mrgsolve scenario 1 (single session)", threshold=THRESHOLD_S,
        browser=browser_name, test_name=describe_run(SESSION_COUNT, BROWSER_COUNT, USER),
        script=SCRIPT_PATH,
    )
    assert not errors, "\n".join(errors)
