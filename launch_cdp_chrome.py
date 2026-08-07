#!/usr/bin/env python3
"""launch_cdp_chrome.py -- start the dedicated Chrome for `--cdp` runs.

Does the two things that make --cdp actually work, so you don't have to remember them:
  1) Uses a DEDICATED --user-data-dir. Modern Chrome (>=136) ignores
     --remote-debugging-port on the DEFAULT profile, so the port silently never opens.
  2) Patches that profile to FORCE-DOWNLOAD PDFs (plugins.always_open_pdf_externally).
     Otherwise Chrome shows the PDF in its inline viewer, no download event fires, and
     the downloader can't capture it -- i.e. a PDF you could click by hand is missed.

Usage:
    python launch_cdp_chrome.py [port] [--restart]   # default port 9222
    # --restart closes ONLY the dedicated-profile Chrome first (never your personal
    #   Chrome), so a pref re-patch takes effect. Needed because Preferences only
    #   reload on a fresh launch.
Then browse to a publisher once (solve any human-check to warm the session), and run:
    python download_reference_pdfs.py <refs.txt> --cdp
The profile persists at %LOCALAPPDATA%\\chrome_refdl_cdp, so Cloudflare clearances
accumulate across runs -- warmed publishers stop challenging on later runs.
"""
import json, os, shutil, subprocess, sys, time

_args = sys.argv[1:]
RESTART = "--restart" in _args
_args = [a for a in _args if a != "--restart"]
PORT = int(_args[0]) if _args else 9222
UDD = os.path.join(os.environ.get("LOCALAPPDATA", os.path.expanduser("~")), "chrome_refdl_cdp")
DEFAULT = os.path.join(UDD, "Default")
os.makedirs(DEFAULT, exist_ok=True)

def _close_own_chrome():
    """Stop ONLY chrome.exe processes launched with our dedicated --user-data-dir
    (matched by the profile folder name in their command line). Never touches the
    user's personal Chrome."""
    tag = os.path.basename(UDD)
    if os.name == "nt":
        ps = ("Get-CimInstance Win32_Process -Filter \"Name='chrome.exe'\" | "
              "Where-Object { $_.CommandLine -like '*%s*' } | "
              "ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }" % tag)
        subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True)
    else:
        subprocess.run(["pkill", "-f", tag], capture_output=True)
    time.sleep(2)
    print("Closed the dedicated-profile Chrome (your other Chrome windows are untouched).")

if RESTART:
    _close_own_chrome()

# Patch the profile Preferences to force PDF downloads (merge, don't clobber).
pref_path = os.path.join(DEFAULT, "Preferences")
try:
    pref = json.load(open(pref_path, encoding="utf-8"))
except Exception:
    pref = {}
pref.setdefault("plugins", {})["always_open_pdf_externally"] = True
pref.setdefault("download", {})["prompt_for_download"] = False
# Kill the "Translate this page? [English / Korean]" bubble (2026-08-07, user request).
# That bubble is Chrome's OWN UI, not page DOM -- CDP/Playwright can neither read nor click it,
# so a preference is the only lever. Worth setting: it drops over the top of the page, which is
# exactly where publishers put the PDF/Download button, so it can eat the one click the whole
# run is waiting on. Takes effect on a fresh launch (Preferences are read at startup).
pref["translate"] = {"enabled": False}
pref["translate_blocked_languages"] = ["en", "ko"]
# Suppress the "Restore pages? Chrome didn't shut down correctly" bubble (2026-08-07).
# WE cause it: --restart force-kills chrome.exe, so Chrome sees an unclean exit on next launch.
# Same class of nuisance as the translate bubble -- Chrome's own UI, invisible to CDP, and it
# lands on top of the page where the publisher's PDF button lives. Marking the previous session
# as a clean exit before launching is the fix (these two keys are what Chrome checks).
pref.setdefault("profile", {})["exit_type"] = "Normal"
pref["profile"]["exited_cleanly"] = True
json.dump(pref, open(pref_path, "w", encoding="utf-8"))

def _find_chrome():
    for c in (r"C:\Program Files\Google\Chrome\Application\chrome.exe",
              r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
              os.path.expandvars(r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe"),
              shutil.which("google-chrome"), shutil.which("chrome"),
              "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"):
        if c and os.path.exists(c):
            return c
    sys.exit("ERROR: Google Chrome not found. Install it: https://www.google.com/chrome/")

chrome = _find_chrome()
flags = 0x00000008 | 0x00000200 if os.name == "nt" else 0  # DETACHED_PROCESS|CREATE_NEW_PROCESS_GROUP
subprocess.Popen([chrome, "--remote-debugging-port=%d" % PORT, "--user-data-dir=" + UDD],
                 creationflags=flags, close_fds=True)
print("Launched Chrome  (debug port %d, profile %s, PDFs set to download)." % (PORT, UDD))
print("1) In that Chrome, open a publisher page once and solve any human-check (warms the session).")
print("2) Then run:  python download_reference_pdfs.py <refs.txt> --cdp")
