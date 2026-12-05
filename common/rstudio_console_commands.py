"""R console: type commands (waiting or not), read values back, and check
files/folders through R. Results are read from the console text, tagged
with a marker R assembles at run time, so the echoed command never matches.
"""
import itertools
import re
import time

from common import locators
from config.config import env

_POLL_INTERVAL_MS = 200
# How long a console read waits for the console to be on the page. With many
# tabs a busy or reconnecting tab can drop it for a while; Playwright's
# default (30s) then failed steps like setwd or deleting an output file.
CONSOLE_WAIT_TIMEOUT_MS = int(env("CONSOLE_WAIT_TIMEOUT_MS", "120000"))

_marker_seq = itertools.count()
# Ends every value read_console_value() prints, so a half-printed line is
# not taken for the value.
_VALUE_END = "@@AUTO_PERF_END@@"


def _unique_marker(kind):
    # Timestamp last, so no marker is a prefix of another (matched by substring).
    return "AUTO_PERF_%s_%d_%d" % (kind, next(_marker_seq), int(time.time() * 1000))


def _r_split_literal(marker):
    """R expression that evaluates to `marker` without spelling it out."""
    half = len(marker) // 2
    return "paste0('%s', '%s')" % (marker[:half], marker[half:])


def r_string(value):
    """`value` as an escaped, double-quoted R string literal."""
    escaped = (
        str(value).replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n").replace("\r", "\\r")
    )
    return '"%s"' % escaped


def _type_command(page, command, marker=None, attempts=3, echo_timeout_ms=10000):
    """Type `command` into the console input and press Enter.

    With `marker` (split into `command` by _r_split_literal()), also wait
    until the console shows the command was taken: its echo or its output
    contains the marker's second half. Right after a session loads the IDE
    can steal focus and drop the keystrokes; then the input is empty and
    the command is typed again, or if it is still sitting in the input,
    Enter is pressed again. Raises RuntimeError if it is never taken.
    """
    console_input = page.locator(locators.CONSOLE_INPUT_SELECTOR).first
    console_input.click(force=True, timeout=CONSOLE_WAIT_TIMEOUT_MS)
    page.keyboard.type(command)
    page.keyboard.press("Enter")
    if marker is None:
        return

    fragment = marker[len(marker) // 2:]
    for attempt in range(attempts):
        deadline = time.time() + echo_timeout_ms / 1000.0
        while time.time() < deadline:
            if fragment in get_console_output(page):
                return
            page.wait_for_timeout(_POLL_INTERVAL_MS)
        if attempt + 1 == attempts:
            break
        console_input.click(force=True, timeout=CONSOLE_WAIT_TIMEOUT_MS)
        typed = " ".join(page.locator(locators.CONSOLE_INPUT_TEXT_SELECTOR).first.inner_text(
            timeout=CONSOLE_WAIT_TIMEOUT_MS).split())
        if typed == " ".join(command.split()):
            print("[rstudio-local] console command not submitted, pressing Enter again")
        else:
            print("[rstudio-local] console command was lost, typing it again")
            if typed:  # only part of it arrived
                page.keyboard.press("Control+A")
                page.keyboard.press("Backspace")
            page.keyboard.type(command)
        page.keyboard.press("Enter")
    raise RuntimeError("the console did not take the command %r" % command[:120])


def read_console_value(page, r_expr, timeout_ms=10000):
    """Evaluate `r_expr` in the console and return its value as a str.

    `r_expr` must produce one value cat() can print. Raises RuntimeError if
    nothing is printed within timeout_ms (including when `r_expr` errors).

    The value is printed as one string ending in _VALUE_END, and only a
    line that has reached that end counts: cat() writes its pieces
    separately, and a busy console can show "<marker>=" before the value,
    which would otherwise be read as an empty value.
    """
    marker = _unique_marker("VAL")
    _type_command(
        page,
        "cat(paste0(%s, '=', paste(%s, collapse=''), '%s'), '\\n', sep='')"
        % (_r_split_literal(marker), r_expr, _VALUE_END),
        marker=marker,
    )

    pattern = re.compile(re.escape(marker) + r"=(.*?)" + re.escape(_VALUE_END))
    console = page.locator(locators.CONSOLE_OUTPUT_SELECTOR)
    deadline = time.time() + timeout_ms / 1000.0
    while time.time() < deadline:
        match = pattern.search(console.inner_text(timeout=CONSOLE_WAIT_TIMEOUT_MS))
        if match:
            return match.group(1).strip()
        page.wait_for_timeout(_POLL_INTERVAL_MS)

    raise RuntimeError(
        "console printed no result for %s within %dms (the R expression may have errored)"
        % (r_expr, timeout_ms)
    )


def _read_console_block(page, r_statements, timeout_ms, what):
    """Run `r_statements` between start/end markers and return the text they
    print. Raises RuntimeError on timeout.
    """
    start, end = _unique_marker("START"), _unique_marker("END")
    _type_command(
        page,
        "cat(%s, '\\n', sep=''); %s; cat('\\n', %s, '\\n', sep='')"
        % (_r_split_literal(start), r_statements, _r_split_literal(end)),
        marker=start,
    )

    # Only horizontal whitespace is tolerated around the marker lines - a
    # bare \s* would also swallow blank lines at the start/end of the content.
    pattern = re.compile(re.escape(start) + r"[ \t\r]*\n(.*?)\n[ \t\r]*" + re.escape(end), re.S)
    console = page.locator(locators.CONSOLE_OUTPUT_SELECTOR)
    deadline = time.time() + timeout_ms / 1000.0
    while time.time() < deadline:
        match = pattern.search(console.inner_text(timeout=CONSOLE_WAIT_TIMEOUT_MS))
        if match:
            return match.group(1)
        page.wait_for_timeout(_POLL_INTERVAL_MS)

    raise RuntimeError(
        "%s did not appear in the console within %dms (the R command may have errored)"
        % (what, timeout_ms)
    )


def r_source_command(script_path, plain=False):
    """R command that source()s `script_path`; plain: as a person types it,
    source('/path/script.R')."""
    return "source(%s)" % (r_single_quoted(script_path) if plain else r_string(script_path))


def get_file_size(page, path, timeout_ms=10000):
    """Size of `path` in bytes, or None if it doesn't exist."""
    value = read_console_value(page, 'format(file.size(%s), scientific=FALSE)' % r_string(path), timeout_ms)
    return None if value == "NA" else int(value)


def get_file_sizes(page, paths, timeout_ms=15000):
    """{path: size in bytes, or None if it is missing (or a folder)} for each
    of `paths`, read with a single console command."""
    paths = list(paths)
    value = read_console_value(
        page,
        "paste(vapply(c(%s), function(p) if (file.exists(p) && !dir.exists(p)) "
        "format(file.size(p), scientific=FALSE) else 'NA', ''), collapse=' ')"
        % ", ".join(r_string(p) for p in paths),
        timeout_ms,
    )
    sizes = value.split()
    if len(sizes) != len(paths):
        raise RuntimeError("expected %d file sizes, the console printed %r" % (len(paths), value))
    return {path: None if size == "NA" else int(size) for path, size in zip(paths, sizes)}


def get_folder_size(page, path, timeout_ms=30000):
    """(file count, total bytes) of the files under the folder `path`
    (recursive), or None if `path` is not a folder."""
    value = read_console_value(
        page,
        "local({p <- %s; if (!dir.exists(p)) 'NA' else {f <- list.files(p, recursive=TRUE, full.names=TRUE); "
        "paste(length(f), format(sum(file.size(f), na.rm=TRUE), scientific=FALSE))}})" % r_string(path),
        timeout_ms,
    )
    if value == "NA":
        return None
    count, size = value.split()
    return int(count), int(size)


def read_text_file(page, path, timeout_ms=30000):
    """Contents of the text file `path` (read by printing it in the console),
    or None if it doesn't exist. Meant for small files: the console only
    keeps its last lines.
    """
    r_statements = "local({p <- %s; if (file.exists(p)) cat(readLines(p, warn=FALSE), sep='\\n') " \
                   "else cat('%s')})" % (r_string(path), _MISSING_FILE)
    body = _read_console_block(page, r_statements, timeout_ms, "contents of %r" % path)
    return None if body.strip() == _MISSING_FILE else body


def read_text_lines(page, path, first, last, timeout_ms=60000):
    """Lines `first`..`last` (1-based, inclusive) of the text file `path`,
    printed one per console line. RStudio truncates console lines longer
    than its output line length limit (1000 characters by default), so
    long content must not be joined into one line to be read back."""
    r_statements = "cat(readLines(%s, warn=FALSE)[%d:%d], sep='\\n')" % (r_string(path), first, last)
    body = _read_console_block(page, r_statements, timeout_ms, "lines %d-%d of %r" % (first, last, path))
    return [line.rstrip("\r") for line in body.split("\n")]


_MISSING_FILE = "@@AUTO_PERF_MISSING@@"
_FILE_LIST_SEPARATOR = "@@AUTO_PERF_SEP@@"


def get_file_list(page, path, recursive=False, timeout_ms=15000):
    """Names of the files in `path` ([] if empty or missing). recursive=True
    includes subdirectories.
    """
    r_statements = "cat(paste(list.files(%s, recursive=%s), collapse='%s'))" % (
        r_string(path), "TRUE" if recursive else "FALSE", _FILE_LIST_SEPARATOR
    )
    body = _read_console_block(page, r_statements, timeout_ms, "file list for %r" % path).strip()
    return body.split(_FILE_LIST_SEPARATOR) if body else []


# R errors that come from the client's original scripts, not from us: a
# command stopping with one of these counts as finished, not failed.
# Regexes valid in both Python and R; '.' stands for the quote, which R
# prints as a straight or a curly one depending on the locale.
IGNORED_R_ERROR_PATTERNS = (
    r"object .p_live. not found",
)


def is_ignored_r_error(message):
    """Whether the R error `message` is one of IGNORED_R_ERROR_PATTERNS."""
    return any(re.search(pattern, message) for pattern in IGNORED_R_ERROR_PATTERNS)


def r_ignored_error_condition(message_var):
    """R expression that is TRUE when the R string `message_var` is an
    ignored error (IGNORED_R_ERROR_PATTERNS)."""
    return "any(vapply(c(%s), grepl, logical(1), x = %s))" % (
        ", ".join(r_string(p) for p in IGNORED_R_ERROR_PATTERNS), message_var)


class RCommandError(RuntimeError):
    """A console command submitted by submit_console_command() stopped with
    an R error; the message is R's."""


def _fail_marker(marker):
    """The marker R prints instead of `marker` when the command errors."""
    return marker.replace("_DONE_", "_FAIL_", 1)


def submit_console_command(page, command, confirm=True):
    """Type `command` into the console and press Enter without waiting.

    It runs inside tryCatch(), so an R error prints a failure marker that
    is_console_command_done() raises as RCommandError at once. Assignments
    and source() still land in the global environment, and a visible result
    is printed as at top level. Returns (marker, started).
    """
    marker = _unique_marker("DONE")
    # The error message is cut to 500 characters on one line: RStudio truncates
    # console lines over 1000 characters, which would cut off the end marker
    # and leave the failure unseen until the timeout.
    full_command = (
        "invisible(tryCatch({(function(r) if (r$visible) print(r$value))(withVisible({%s})); "
        "cat(%s, '\\n', sep='')}, error=function(e) "
        "cat(%s, ': Error: ', substr(gsub('[\\r\\n]+', ' ', conditionMessage(e)), 1, 500), '%s', '\\n', sep='')))"
        % (command, _r_split_literal(marker), _r_split_literal(_fail_marker(marker)), _VALUE_END)
    )
    _type_command(page, full_command, marker=marker if confirm else None)
    return marker, time.time()


def r_single_quoted(value):
    """`value` as an escaped, single-quoted R string literal - the way a
    person types it, e.g. '/home/u/run_mrgsolve.R'."""
    return "'%s'" % str(value).replace("\\", "\\\\").replace("'", "\\'")


def clear_console(page, timeout_ms=10000):
    """Clear the console output, as Ctrl+L does by hand (falling back to
    typing cat("\\014"), which clears it too, echo included). Returns True
    once the console is empty; never raises."""
    def _empty():
        deadline = time.time() + timeout_ms / 1000.0
        while time.time() < deadline:
            if not get_console_output(page).strip():
                return True
            page.wait_for_timeout(_POLL_INTERVAL_MS)
        return False

    try:
        page.locator(locators.CONSOLE_INPUT_SELECTOR).first.click(force=True, timeout=CONSOLE_WAIT_TIMEOUT_MS)
        page.keyboard.press("Control+L")
        if _empty():
            return True
        _type_command(page, 'cat("\\014")')
        if _empty():
            return True
    except Exception as exc:
        print("\n[rstudio-local] could not clear the console: %s" % " ".join(str(exc).split())[:200])
        return False
    print("\n[rstudio-local] the console did not clear - carrying on")
    return False


def type_plain_command(page, command):
    """Type `command` into the console exactly as given (no wrapper) and
    press Enter, waiting until the console echoes it. Does not wait for it
    to finish and cannot tell whether it worked - see
    submit_plain_console_command() for a plain command that is tracked."""
    _type_command(page, command, marker=command)
    return time.time()


_PLAIN_CALLBACK = "AUTO_PERF_PLAIN"


def arm_plain_commands(page, commands):
    """Set R up to report when each of `commands`, typed later one after
    another as they are (type_plain_command()), finishes - without the
    tryCatch() wrapper in the console. A setup command (wrapped, waited for)
    arms a task callback that prints a command's done marker once it has
    finished, and an error option that prints the failure marker of the
    command running if it stops with an error, so is_console_command_done()
    / wait_for_console_command() work as usual for each. Both are undone
    once the last command ends, or at the first error. Other commands typed
    in between (e.g. setwd(), getwd()) do not trigger it. Clear the console
    afterwards to hide the setup. Returns the markers, in order.
    """
    markers = [_unique_marker("DONE") for _ in commands]
    name = r_string(_PLAIN_CALLBACK)
    drop_callback = "if (%s %%in%% getTaskCallbackNames()) removeTaskCallback(%s)" % (name, name)
    setup = (
        "local({targets <- vapply(c(%s), function(t) paste(deparse(parse(text = t)[[1]]), collapse = ' '), ''); "
        "done <- c(%s); failed <- c(%s); state <- new.env(); state$i <- 1L; old <- getOption('error'); "
        "%s; "
        "options(error = function() {cat(failed[state$i], ': Error: ', "
        "substr(gsub('[\\r\\n]+', ' ', geterrmessage()), 1, 500), '%s', '\\n', sep=''); options(error = old); %s}); "
        "invisible(addTaskCallback(function(expr, value, ok, visible) {i <- state$i; "
        "if (!identical(paste(deparse(expr), collapse = ' '), unname(targets[i]))) return(TRUE); "
        "cat(done[i], '\\n', sep=''); state$i <- i + 1L; "
        "if (state$i <= length(targets)) return(TRUE); options(error = old); FALSE}, name = %s))})"
        % (", ".join(r_string(c) for c in commands), ", ".join(_r_split_literal(m) for m in markers),
           ", ".join(_r_split_literal(_fail_marker(m)) for m in markers), drop_callback, _VALUE_END,
           drop_callback, name)
    )
    run_console_command(page, setup, timeout_ms=60000)
    return markers


def arm_plain_command(page, command):
    """arm_plain_commands() for one command. Returns its marker."""
    return arm_plain_commands(page, [command])[0]


def submit_plain_console_command(page, command, clear=True):
    """Like submit_console_command(), but the console shows only `command`,
    typed as a person would (e.g. source('/path/run_mrgsolve.R')), not the
    tryCatch() wrapper: arm_plain_command(), then with `clear` the console is
    cleared (setup included), then `command` alone is typed.
    Returns (marker, started).
    """
    marker = arm_plain_command(page, command)
    if clear:
        clear_console(page)
    return marker, type_plain_command(page, command)


def is_console_command_done(page, marker):
    """Non-blocking check for whether `marker` has appeared in the console.
    Raises RCommandError if the command stopped with an R error.
    """
    # Search the console's textContent in the page and send back only what
    # matched: inner_text() forces a layout and copies the whole console
    # every poll, which over a long run with many tabs crashes the renderer.
    found = page.evaluate(
        """([selector, marker, failMarker]) => {
            const el = document.querySelector(selector);
            const text = el ? el.textContent : "";
            if (text.includes(marker)) return true;
            const i = text.indexOf(failMarker);
            return i < 0 ? null : text.slice(i, i + 4000);
        }""",
        [locators.CONSOLE_OUTPUT_SELECTOR, marker, _fail_marker(marker)],
    )
    if found is True:
        return True
    if found is None:
        return False
    failed = re.search(re.escape(_fail_marker(marker)) + r": Error: (.*?)" + re.escape(_VALUE_END), found, re.S)
    if failed:
        message = " ".join(failed.group(1).split())
        if is_ignored_r_error(message):
            print("\n[rstudio-local] ignoring R error from the client script: %s" % message)
            return True
        raise RCommandError(message)
    return False


def wait_for_console_command(page, marker, started, timeout_ms=300000, poll_interval_ms=500):
    """Wait until `marker` appears and return seconds since `started`.

    Raises RCommandError as soon as the command stops with an R error, and
    RuntimeError if it has not finished within timeout_ms.
    """
    deadline = started + timeout_ms / 1000.0
    while time.time() < deadline:
        if is_console_command_done(page, marker):
            return time.time() - started
        page.wait_for_timeout(poll_interval_ms)

    raise RuntimeError(
        "command did not complete within %dms - the marker %r never "
        "appeared in the console (it may have errored, or is still running)"
        % (timeout_ms, marker)
    )


def wait_for_console_ready(page, timeout_ms=120000, probe_interval_ms=15000, poll_interval_ms=500):
    """Wait until the console has loaded and R answers commands, and return
    the seconds waited.

    Waits for the console input, then sends a no-op probe and waits for R
    to print its marker - which only happens once R is idle, e.g. after a
    resumed session has restored its workspace. The probe is re-sent every
    probe_interval_ms in case its keystrokes were lost while the console
    was still starting up. Raises RuntimeError on timeout.
    """
    started = time.time()
    deadline = started + timeout_ms / 1000.0
    page.locator(locators.CONSOLE_INPUT_SELECTOR).first.wait_for(state="visible", timeout=timeout_ms)

    markers = []
    while time.time() < deadline:
        # Not confirmed: this loop re-sends the probe itself.
        markers.append(submit_console_command(page, "invisible(NULL)", confirm=False)[0])
        probe_deadline = min(deadline, time.time() + probe_interval_ms / 1000.0)
        while time.time() < probe_deadline:
            output = get_console_output(page)
            if any(marker in output for marker in markers):
                return time.time() - started
            page.wait_for_timeout(poll_interval_ms)

    raise RuntimeError("console did not become ready within %dms" % timeout_ms)


def run_console_command(page, command, timeout_ms=300000, poll_interval_ms=500):
    """Run `command` in the console, wait for it to finish, and return the
    elapsed seconds.

    A split marker is appended and polled for: RStudio echoes the submitted
    line immediately, so a literal marker would match before the command
    finishes. Raises RuntimeError on timeout.
    """
    marker, started = submit_console_command(page, command)
    return wait_for_console_command(
        page, marker, started, timeout_ms=timeout_ms, poll_interval_ms=poll_interval_ms
    )


def get_console_output(page):
    """Full text currently in the console output pane."""
    return page.locator(locators.CONSOLE_OUTPUT_SELECTOR).inner_text(timeout=CONSOLE_WAIT_TIMEOUT_MS)


def recover_console(page, timeout_ms=120000):
    """Get a console that stopped taking commands back to a prompt: press
    Esc in it (cancels a half-typed or unfinished command - one left waiting
    at the "+" prompt - and interrupts R if it is busy), then wait until R
    answers again. Returns True if it does; never raises."""
    try:
        page.locator(locators.CONSOLE_INPUT_SELECTOR).first.click(force=True, timeout=CONSOLE_WAIT_TIMEOUT_MS)
        page.keyboard.press("Escape")
        page.wait_for_timeout(1000)
        wait_for_console_ready(page, timeout_ms=timeout_ms)
        return True
    except Exception as exc:
        print("\n[rstudio-local] console did not come back after Esc: %s" % " ".join(str(exc).split())[:200])
        return False
