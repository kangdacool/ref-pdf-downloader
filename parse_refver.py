#!/usr/bin/env python3
"""parse_refver.py -- extract a refs.txt (PMID/DOI | slug) from a project's
REFERENCE_VERIFICATION.md.

Those files list one reference per bullet like:
    - **PMID:** 19327033 | **DOI:** 10.1146/annurev.clinpsy.032408.153621
    - **DOI:** 10.1111/scd.13079
    - **PMID:** N/A (predates PubMed) | **DOI:** 10.1177/014662167700100306
Prefer the PMID (smaller, resolves better); fall back to the DOI. Lines with
neither a usable PMID nor DOI (books, N/A both) are skipped and reported.

Usage:
    python parse_refver.py <REFERENCE_VERIFICATION.md> [out_refs.txt]
Importable: refs_from_refver(path) -> list[(id, slug)].
"""
import re, sys

# Permissive across the several REFERENCE_VERIFICATION.md styles seen in the wild:
#   **PMID:** 19327033 | **DOI:** 10.1146/...       (bold-label style)
#   | PMID 23516617 / 10.1371/journal.pone.0059260 |  (table style)
#   - **PMID/DOI**: PMID: 32122215; DOI: 10.1177/...  (FTU worksheet)
#   | PMID: 20161705 |                                 (retire_dem table)
# search() (not findall) takes the FIRST PMID on a line -- correct when a note
# trails a "PMID corrected (was NNNN)" old value.
_PMID = re.compile(r"PMID[:*\s]*([0-9]{4,9})\b", re.I)
# Allow ( ) inside the DOI -- Elsevier/Lancet DOIs contain them, e.g. S0140-6736(20)30045-3.
_DOI = re.compile(r"(10\.\d{4,9}/[^\s|\]\"'<>]+)")

def _clean_doi(d):
    d = d.strip().rstrip(".,;…")
    # strip a TRAILING ) that has no matching ( (a prose paren wrapping the DOI, not
    # part of an Elsevier-style (YY) DOI)
    while d.endswith(")") and d.count(")") > d.count("("):
        d = d[:-1].rstrip(".,;…")
    return d

def refs_from_refver(path):
    """Return [(identifier, slug)] for each line that carries a PMID or DOI."""
    out, skipped, n = [], 0, 0
    for line in open(path, encoding="utf-8"):
        if "pmid" not in line.lower() and "10." not in line:
            continue
        pm = _PMID.search(line)
        do = _DOI.search(line)
        ident = pm.group(1) if pm else (_clean_doi(do.group(1)) if do else None)
        if not ident:
            skipped += 1
            continue
        n += 1
        out.append((ident, "R%02d" % n))
    if skipped:
        sys.stderr.write("  (skipped %d entr%s with no usable PMID/DOI)\n"
                         % (skipped, "y" if skipped == 1 else "ies"))
    return out

def write_refs(path, out_path):
    refs = refs_from_refver(path)
    with open(out_path, "w", encoding="utf-8") as f:
        f.write("# extracted from %s\n" % path)
        for ident, slug in refs:
            f.write("%s | %s\n" % (ident, slug))
    return len(refs)

if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit("usage: python parse_refver.py <REFERENCE_VERIFICATION.md> [out_refs.txt]")
    src = sys.argv[1]
    dst = sys.argv[2] if len(sys.argv) > 2 else "refs_from_refver.txt"
    print("%d refs -> %s" % (write_refs(src, dst), dst))
