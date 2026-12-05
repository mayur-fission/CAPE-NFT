"""Test evidence for the running test's folder (config.config evidence_dir()):
screenshots of a tab and copies of files a session wrote, attached to
Allure. Never raises - collecting evidence must not fail a test.

Failures are always screenshotted; EVIDENCE_SCREENSHOTS=1 adds every step
and EVIDENCE_TEST_DATA=1 keeps copies of session output files.

Inside `with full_screen_screenshots():` (headed runs of test_167 and
test_create_edit_open_delete_text_file), every screenshot is taken, and is
of the whole desktop - browser address bar and Windows taskbar clock
included - instead of only the page.
"""
import os
import posixpath
import re
import threading
import time
from contextlib import contextmanager

from common.perf_report import attach_allure_file
from common.step_log import log_step

from config.config import env, evidence_dir
from common.rstudio_console_commands import read_text_file

_OFF = ("", "0", "false", "False", "no")
SCREENSHOTS_ENABLED = env("EVIDENCE_SCREENSHOTS", "0") not in _OFF
TEST_DATA_ENABLED = env("EVIDENCE_TEST_DATA", "0") not in _OFF
# Larger output files are not copied: they are read back through the
# console, which only keeps its last lines.
OUTPUT_FILE_MAX_BYTES = int(env("EVIDENCE_OUTPUT_FILE_MAX_BYTES", "200000"))


def _evidence_path(name):
    """evidence/<name> with a timestamp before the extension, so a later
    screenshot of the same step and session does not overwrite it."""
    root, ext = os.path.splitext(re.sub(r"[^\w.-]", "_", name))
    stamp = time.strftime("%Y%m%d-%H%M%S") + "-%03d" % (int(time.time() * 1000) % 1000)
    return os.path.join(evidence_dir(), "%s_%s%s" % (root, stamp, ext))


# Set by full_screen_screenshots(); one flag for all threads, since the
# browsers a test opens itself (test_167) run in threads of their own.
_full_screen = {"on": False}
# One screen capture at a time: each brings its tab to the front first.
_screen_lock = threading.Lock()


@contextmanager
def full_screen_screenshots(enabled=True):
    """While inside, every save_screenshot() is taken (as if `always`) and
    is a capture of the whole screen: the browser window with its address
    bar, and the taskbar with the date and time. Only for headed runs on a
    desktop someone is logged in to - pass enabled=False otherwise, and
    nothing changes. A capture that fails, or comes out black (no desktop,
    e.g. a Jenkins agent run as a Windows service), falls back to the
    page-only screenshot, and the reason is written to the step log."""
    previous = _full_screen["on"]
    _full_screen["on"] = bool(enabled)
    if enabled:
        print("\n[rstudio-local] full-screen screenshots on (address bar and taskbar included)")
    try:
        yield
    finally:
        _full_screen["on"] = previous


def _raise_browser_window(page):
    """Bring the browser window itself in front of every other window on
    the desktop (page.bring_to_front() only picks the tab inside it):
    minimize, restore and maximize it, over Chrome DevTools. Chromium only - a
    no-op for other browsers."""
    try:
        cdp = page.context.new_cdp_session(page)
    except Exception:
        return
    try:
        window_id = cdp.send("Browser.getWindowForTarget")["windowId"]
        for state in ("minimized", "normal", "maximized"):
            cdp.send("Browser.setWindowBounds", {"windowId": window_id, "bounds": {"windowState": state}})
            page.wait_for_timeout(300)
    except Exception as exc:
        print("\n[rstudio-local] could not bring the browser window to the front: %s" % exc)
    finally:
        try:
            cdp.detach()
        except Exception:
            pass


def _capture_fallback(reason):
    """Say - in the console and the step log - why a full-screen capture
    became a page-only screenshot."""
    log_step("WARNING: full-screen capture not possible (%s) - saving a page-only screenshot instead", reason)


def _save_screen_capture(page, path):
    """Bring `page`'s tab to the front and save the whole screen (every
    monitor) to `path` as PNG. Returns False, saving nothing, if it cannot."""
    try:
        import mss
        import mss.tools
    except ImportError:
        _capture_fallback("the mss package is not installed on this machine - pip install -r requirements.txt")
        return False
    with _screen_lock:
        try:
            page.bring_to_front()
            _raise_browser_window(page)
            page.wait_for_timeout(500)  # let the window repaint in front
            with mss.mss() as screen:
                shot = screen.grab(screen.monitors[0])  # 0 = all monitors together
            if not max(shot.rgb[::997]):
                _capture_fallback("the screen capture is black - no visible desktop: the Remote Desktop / "
                                  "Windows 365 window is minimized or locked, or the runner is a service")
                return False
            mss.tools.to_png(shot.rgb, shot.size, output=path)
            return True
        except Exception as exc:
            _capture_fallback("screen capture failed: %s" % " ".join(str(exc).split())[:200])
            return False


def save_screenshot(page, name, always=False):
    """Screenshot `page` to evidence/<name> (timestamped) and attach it to
    Allure as `name`. Skipped unless EVIDENCE_SCREENSHOTS=1 or `always`
    (use it for failures), or inside full_screen_screenshots(), which also
    makes it a capture of the whole screen.
    """
    full_screen = _full_screen["on"]
    if not (SCREENSHOTS_ENABLED or always or full_screen):
        return
    if not os.path.splitext(name)[1]:
        name += ".png"  # Playwright picks the image type from the extension
    path = _evidence_path(name)
    try:
        if not (full_screen and path.lower().endswith(".png") and _save_screen_capture(page, path)):
            page.screenshot(path=path)
        print("\n[rstudio-local] screenshot saved to %s" % path)
    except Exception as exc:
        print("\n[rstudio-local] could not save screenshot %s: %s" % (path, exc))
        return
    attach_allure_file(path, name=name)


def save_output_file(page, session_name, path, size=None):
    """Copy the text file `path` (e.g. a script's CSV output) from the
    session to evidence/output_<session name>_<file name> (timestamped) and
    attach it to Allure. Pass its `size` in bytes when known: files over
    EVIDENCE_OUTPUT_FILE_MAX_BYTES are skipped, and nothing is copied
    unless EVIDENCE_TEST_DATA=1.
    """
    if not TEST_DATA_ENABLED:
        return
    if size is not None and size > OUTPUT_FILE_MAX_BYTES:
        print("\n[rstudio-local] session %s: %s is %d bytes, over EVIDENCE_OUTPUT_FILE_MAX_BYTES (%d) - not copied"
              % (session_name, path, size, OUTPUT_FILE_MAX_BYTES))
        return
    name = "output_%s_%s" % (session_name, posixpath.basename(path))
    local_path = _evidence_path(name)
    try:
        content = read_text_file(page, path)
        if content is None:
            print("\n[rstudio-local] session %s: %s not found, nothing to save" % (session_name, path))
            return
        with open(local_path, "w", encoding="utf-8", newline="") as f:
            f.write(content.replace("\r\n", "\n").rstrip("\n") + "\n")
        print("\n[rstudio-local] session %s: output saved to %s" % (session_name, local_path))
    except Exception as exc:
        print("\n[rstudio-local] session %s: could not save %s: %s" % (session_name, path, exc))
        return
    attach_allure_file(local_path, name=name)
