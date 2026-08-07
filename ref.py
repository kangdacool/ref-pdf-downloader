#!/usr/bin/env python3
"""ref.py -- one command for the whole reference workflow.

    python ref.py <refs.txt>            get: (bring up Chrome) -> download --cdp -> watch & file
    python ref.py get <refs.txt>        same, explicit  [--no-cdp] [--no-watch]
    python ref.py check <ref_list.md>   audit source DOIs/PMIDs (check_dois -- catches wrong ids)
    python ref.py verify <ms> <refs_dir> citation claim-check worksheet (verify_citations)

'get' does the whole acquisition: it brings up the dedicated Chrome if the debug port is
down, downloads everything it can (repository/OA + your warmed --cdp session), writes
ref_pdfs/_manual_grab.md (exact links to click for whatever needs a hand), then watches your
Downloads folder and files each straggler you grab by hand. Ctrl+C to stop watching.

One command, the whole loop. The other tools stay available as subcommands.
"""
import os, socket, subprocess, sys, time

HERE = os.path.dirname(os.path.abspath(__file__))

def _run(script, *args):
    return subprocess.run([sys.executable, os.path.join(HERE, script), *args]).returncode

def _port_up(port=9222):
    try:
        s = socket.create_connection(("127.0.0.1", port), timeout=1); s.close(); return True
    except Exception:
        return False

def cmd_get(refs, cdp=True, watch=True, watch_timeout=None):
    if not os.path.exists(refs):
        sys.exit("refs file not found: %s" % refs)
    # ONE output dir for the whole flow (next to the refs file) -- download writes here and
    # watch reads/files here, so they can't drift apart.
    out = os.path.join(os.path.dirname(os.path.abspath(refs)), "ref_pdfs")
    env = dict(os.environ, REF_OUT_DIR=out)
    if cdp and not _port_up():
        print("Bringing up the dedicated Chrome (solve any human-check when a publisher opens)...")
        _run("launch_cdp_chrome.py")
        time.sleep(6)
    use_cdp = cdp and _port_up()
    if cdp and not use_cdp:
        print("(!) Chrome debug port never came up -- downloading without --cdp (fewer paywalled PDFs).")
    dl = [sys.executable, os.path.join(HERE, "download_reference_pdfs.py"), refs] + (["--cdp"] if use_cdp else [])
    subprocess.run(dl, env=env)
    print("\nPDFs + _manual_grab.md are in: %s" % out)
    if watch:
        print("\n--- Now watching your Downloads folder ---")
        print("The stragglers are ALREADY OPEN as tabs in the Chrome window (one per missing ref) --")
        print("just click each publisher's PDF/Download button. Chrome is set to SAVE, not preview.")
        print("Full link list if you need it: %s\\_manual_grab.md" % out)
        print("I'll file each as it lands. Ctrl+C when you're done.\n")
        wcmd = [sys.executable, os.path.join(HERE, "watch_downloads.py"), refs, "--out=" + out]
        if watch_timeout:
            wcmd.append("--timeout=%s" % watch_timeout)
        subprocess.run(wcmd)

def main():
    args = sys.argv[1:]
    if not args or args[0] in ("-h", "--help"):
        sys.exit(__doc__)
    flags = {a for a in args if a.startswith("--")}
    pos = [a for a in args if not a.startswith("--")]
    sub = pos[0] if pos else None
    if sub == "check":
        sys.exit(_run("check_dois.py", *pos[1:]))
    if sub == "verify":
        sys.exit(_run("verify_citations.py", *pos[1:]))
    refs = pos[1] if sub == "get" else (pos[0] if pos else None)
    if not refs:
        sys.exit(__doc__)
    wt = next((f.split("=", 1)[1] for f in flags if f.startswith("--watch-timeout=")), None)
    cmd_get(refs, cdp="--no-cdp" not in flags, watch="--no-watch" not in flags, watch_timeout=wt)

if __name__ == "__main__":
    main()
