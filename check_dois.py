#!/usr/bin/env python3
"""check_dois.py -- Pass-1 guard: flag references whose DOI/PMID points to a DIFFERENT
paper than the citation describes (a wrong id in the reference list -- exactly the
Kim2016 -> Pacific-Island case the downloader CANNOT catch, because there both the
expected title and the fetched file come from the same wrong id).

Method (no parsing of the title needed): for each line carrying a DOI or PMID, fetch
that id's REGISTERED title (Crossref by DOI / Europe PMC by PMID) and check whether the
registered title's words actually appear in the citation line. If they don't, the id is
wrong for that citation.

Usage:
    python check_dois.py <REFERENCE_VERIFICATION.md | any file with citations+ids>

Reads a reference list that CONTAINS the citation text (title). Prints OK / WRONG /
unchecked per entry and a WRONG summary. Exit code 1 if any WRONG (usable as a gate).
"""
import os, re, sys, urllib.parse
from concurrent.futures import ThreadPoolExecutor

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import download_reference_pdfs as m  # reuse expected_title + title_match  # noqa: E402

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

# id-parsing (PMID/DOI regex + trailing-paren cleanup) lives in ONE place -- parse_refver.
from parse_refver import _PMID, _DOI, _clean_doi  # noqa: E402

def entries(path):
    """[(context, pmid, doi)] for each id. `context` is the id's line PLUS a few lines
    above it -- because in bullet-style ref lists the title sits a line or two above the
    `- **DOI:** ...` line (in table-style lists title+DOI share the line, also covered).
    Dedupe by id so a DOI repeated on an 'Alternative:' line isn't double-counted."""
    lines = open(path, encoding="utf-8").read().splitlines()
    out, seen = [], set()
    for i, line in enumerate(lines):
        pm = _PMID.search(line)
        do = _DOI.search(line)
        if not (pm or do):
            continue
        doi = _clean_doi(do.group(1)) if do else None
        if doi and (doi.endswith("/") or "…" in doi):
            doi = None
        pmid = pm.group(1) if pm else None
        if not (pmid or doi):
            continue
        key = doi or pmid
        if key in seen:
            continue
        seen.add(key)
        ctx = " ".join(l.strip() for l in lines[max(0, i - 5):i + 2])
        out.append((ctx, pmid, doi))
    return out

def _overlap(reg, cite):
    """Fraction of the registered title's significant words present in the citation."""
    norm = lambda s: [w for w in re.sub(r"[^a-z0-9 ]", " ", s.lower()).split() if len(w) > 3]
    e = set(norm(reg))
    if not e:
        return None
    return len(e & set(norm(cite))) / len(e)

# A CORRECT citation that merely abbreviates/truncates the title still shares most words
# (~0.4-0.6); a WRONG id is a different paper and shares almost none (~0). Flag only the
# near-zero case so abbreviations don't false-positive.
WRONG_BELOW = 0.34

def suggest(context):
    """Given the citation context of a WRONG id, search Crossref by that text and return
    the best-matching (DOI, title) -- the id the reference PROBABLY should carry."""
    q = re.sub(r"[^A-Za-z0-9 ]", " ", context)
    q = re.sub(r"\s+", " ", q).strip()[:250]
    try:
        d = m._http_json("https://api.crossref.org/works?query.bibliographic=%s&rows=1"
                         % urllib.parse.quote(q))
        it = d.get("message", {}).get("items", [])
        if it:
            return it[0].get("DOI"), (it[0].get("title") or ["?"])[0]
    except Exception:
        pass
    return None, None

def check(entry):
    cite, pmid, doi = entry
    reg = m.expected_title(pmid, doi)          # the id's REGISTERED title
    if not reg:
        return (entry, "unchecked", None, None, None)
    reg = re.sub(r"<[^>]+>", " ", reg)
    ov = _overlap(reg, cite)
    if ov is not None and ov < WRONG_BELOW:
        return (entry, "WRONG", reg, ov, suggest(cite))   # detect + propose the right id
    return (entry, "OK", reg, ov, None)

def main():
    if len(sys.argv) < 2:
        sys.exit("usage: python check_dois.py <reference-list-with-citations>")
    ents = entries(sys.argv[1])
    if not ents:
        sys.exit("No lines with a DOI/PMID found in %s" % sys.argv[1])
    with ThreadPoolExecutor(max_workers=int(os.environ.get("REF_WORKERS", "8"))) as ex:
        results = list(ex.map(check, ents))
    wrong = [(e, reg, ov, sug) for (e, v, reg, ov, sug) in results if v == "WRONG"]
    unchk = [e for (e, v, reg, ov, sug) in results if v == "unchecked"]
    ok = sum(1 for r in results if r[1] == "OK")
    for (cite, pmid, doi), reg, ov, sug in wrong:
        print("WRONG id -> the DOI/PMID is a DIFFERENT paper than the citation (overlap %.0f%%):" % (100 * ov))
        print("   id:        %s" % (doi or ("PMID " + pmid)))
        print("   registered: %s" % reg[:110])
        print("   citation:   %s" % cite[:130])
        if sug and sug[0]:
            print("   -> SUGGESTED correct: %s  (%s)" % (sug[0], (sug[1] or "")[:95]))
        print()
    print("=== %d checked: %d OK, %d WRONG, %d unchecked ===" % (len(results), ok, len(wrong), len(unchk)))
    if unchk:
        print("unchecked (no registered title found -- verify by hand): "
              + ", ".join(((d or ("PMID " + p)) for (_c, p, d) in unchk)))
    sys.exit(1 if wrong else 0)

if __name__ == "__main__":
    main()
