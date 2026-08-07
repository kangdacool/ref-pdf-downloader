#!/usr/bin/env python3
"""watch_downloads.py -- auto-file manually-downloaded straggler PDFs into ref_pdfs/.

For papers automation can't reach (ScienceDirect / OUP / Neurology reCAPTCHA, etc.) you
download them BY HAND in a normal browser tab -- you pass the human-check AS A HUMAN, no
evasion. This watches your Downloads folder; when a new PDF lands it matches it (by title)
to a still-missing reference and files it as NN_Name.pdf, validated + identity-checked.

The human does the one thing that must be human (the check); the tool does the filing.

Usage:
    python watch_downloads.py <refs.txt> [--out=DIR] [--downloads=DIR] [--timeout=SECS]
    # default out = <refs.txt dir>/ref_pdfs, downloads = ~/Downloads, timeout = 0 (forever)
Ctrl+C to stop.
"""
import glob, os, shutil, sys, time
from concurrent.futures import ThreadPoolExecutor

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import download_reference_pdfs as m  # reuse valid_pdf / _pdf_first_text / expected_title / title_match

def load_refs(path):
    items, n = [], 0
    for line in open(path, encoding="utf-8"):
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        n += 1
        name = None
        if "|" in s:
            s, name = [x.strip() for x in s.split("|", 1)]
        pmid = s if s.isdigit() else None
        doi = None if pmid else s
        items.append((n, name or ("R%02d" % n), pmid, doi))
    return items

def main():
    out = dl = None
    timeout = 0
    rest = []
    for a in sys.argv[1:]:
        if a.startswith("--out="):
            out = a.split("=", 1)[1]
        elif a.startswith("--downloads="):
            dl = a.split("=", 1)[1]
        elif a.startswith("--timeout="):
            timeout = float(a.split("=", 1)[1])
        else:
            rest.append(a)
    if not rest:
        sys.exit("usage: python watch_downloads.py <refs.txt> [--out=DIR] [--downloads=DIR] [--timeout=SECS]")
    refs_file = rest[0]
    out = out or os.path.join(os.path.dirname(os.path.abspath(refs_file)), "ref_pdfs")
    os.makedirs(out, exist_ok=True)
    dl = dl or os.path.join(os.path.expanduser("~"), "Downloads")

    def path_of(n, name):
        return os.path.join(out, "%02d_%s.pdf" % (n, name))

    refs = load_refs(refs_file)
    missing = [r for r in refs if (r[2] or r[3]) and not m.valid_pdf(path_of(r[0], r[1]))]
    if not missing:
        print("Nothing missing -- every ref already has a valid PDF in %s" % out)
        return
    # authoritative titles for the missing ones (parallel)
    titles = {}
    with ThreadPoolExecutor(max_workers=8) as ex:
        for r, t in zip(missing, ex.map(lambda r: m.expected_title(r[2], r[3]), missing)):
            titles[r[0]] = t

    print("Watching %s" % dl)
    print("Download these %d by hand (normal tab); I'll file each as it lands:" % len(missing))
    for (n, name, _p, _d) in missing:
        print("   [%02d] %s" % (n, name))
    print("Ctrl+C to stop.\n")

    processed = set(glob.glob(os.path.join(dl, "*.pdf")))  # ignore what's already there
    t0 = time.time()
    try:
        while missing:
            if timeout and time.time() - t0 > timeout:
                print("(timeout)"); break
            time.sleep(2)
            for f in glob.glob(os.path.join(dl, "*.pdf")):
                if f in processed:
                    continue
                if not m.valid_pdf(f):
                    continue                       # still downloading / not a real PDF -> retry later
                processed.add(f)
                text = m._pdf_first_text(f)
                hit = next((r for r in missing if m.title_match(titles.get(r[0]), text)), None)
                if hit:
                    n, name = hit[0], hit[1]
                    dest = path_of(n, name)
                    shutil.copy2(f, dest)          # copy, never delete the user's download
                    print("FILED  %-40s -> %s" % (os.path.basename(f), os.path.basename(dest)))
                    missing = [r for r in missing if r[0] != n]
                    if not missing:
                        break
                else:
                    print("new PDF %-40s -> no title match (leave/rename by hand; or its title text "
                          "couldn't be read)" % os.path.basename(f))
        if not missing:
            print("\nAll references filed. Done.")
    except KeyboardInterrupt:
        print("\nstopped -- %d still missing." % len(missing))

if __name__ == "__main__":
    main()
