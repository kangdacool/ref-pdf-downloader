#!/usr/bin/env python3
"""verify_citations.py -- turn fetched reference content into a claim-check worksheet.

The point of downloading references is Pass 2: confirming each reference actually
supports the sentence that cites it (the McKenna-2014 problem). This pairs every
numeric in-text citation [N] in a manuscript with the evidence we fetched for
reference N (full-text .txt or _abstract.txt in the references dir), extracts that
source's Results/Conclusions, and writes a worksheet for a human -- or Claude -- to
judge. It does NOT invent verdicts; it lays the claim next to the evidence.

Usage:
    python verify_citations.py <manuscript.md|.txt> <references_dir> [out.md]

References dir = the tool's output folder (NN_Name.txt / NN_Name_abstract.txt / *.pdf).
"""
import os, re, sys, glob

def load_evidence(refs_dir):
    """Map ref number -> (name, kind, text). Prefers full-text over abstract."""
    ev = {}
    for path in sorted(glob.glob(os.path.join(refs_dir, "*"))):
        b = os.path.basename(path)
        m = re.match(r"(\d+)_(.+?)(_abstract)?\.(txt|xml|json|pdf)$", b)
        if not m:
            continue
        n = int(m.group(1)); name = m.group(2)
        is_abs = bool(m.group(3)); ext = m.group(4)
        kind = "abstract" if is_abs else ("fulltext" if ext in ("txt", "xml", "json") else "pdf")
        if ext == "txt":
            try:
                text = open(path, encoding="utf-8", errors="replace").read()
            except Exception:
                text = ""
        else:
            text = ""  # xml/json/pdf: rely on the sibling .txt if present
        cur = ev.get(n)
        rank = {"fulltext": 3, "abstract": 2, "pdf": 1}
        if not cur or rank[kind] > rank[cur[1]]:
            ev[n] = (name, kind, text)
    return ev

def results_conclusions(text):
    """Pull the Results/Conclusions region if present, else a leading snippet."""
    if not text:
        return "(no text extracted -- open the PDF/xml directly)"
    m = re.search(r"(?is)\b(results?|findings|conclusions?|discussion)\b", text)
    snip = text[m.start():] if m else text
    return re.sub(r"\s+", " ", snip[:1800]).strip()

def expand_range(tok):
    tok = tok.replace("–", "-").replace("—", "-").strip()
    if "-" in tok:
        a, b = tok.split("-", 1)
        if a.strip().isdigit() and b.strip().isdigit():
            return list(range(int(a), int(b) + 1))
    return [int(tok)] if tok.isdigit() else []

def citing_sentences(text):
    """Map ref number -> list of sentences in the manuscript that cite it as [N]."""
    sents = re.split(r"(?<=[.!?])\s+", text)
    cited = {}
    for s in sents:
        nums = set()
        for grp in re.findall(r"\[([\d,\s–—-]+)\]", s):
            for tok in grp.split(","):
                nums.update(expand_range(tok))
        for n in nums:
            cited.setdefault(n, []).append(re.sub(r"\s+", " ", s).strip())
    return cited

def main():
    if len(sys.argv) < 3:
        sys.exit("usage: python verify_citations.py <manuscript> <references_dir> [out.md]")
    ms_path, refs_dir = sys.argv[1], sys.argv[2]
    out_path = sys.argv[3] if len(sys.argv) > 3 else os.path.join(refs_dir, "citation_check_worksheet.md")
    manuscript = open(ms_path, encoding="utf-8", errors="replace").read()
    ev = load_evidence(refs_dir)
    cited = citing_sentences(manuscript)
    nums = sorted(set(ev) | set(cited))

    lines = ["# Citation check worksheet", "",
             "For each reference: does the EVIDENCE support the CLAIM(s) that cite it?",
             "Fill **Verdict** (SUPPORTS / PARTIAL / CONTRADICTS / CANT-TELL) + a one-line why.",
             "", "_manuscript: %s | evidence: %s_" % (os.path.basename(ms_path), refs_dir), ""]
    n_noev, n_nocite = 0, 0
    for n in nums:
        name, kind, text = ev.get(n, ("(not fetched)", "none", ""))
        claims = cited.get(n, [])
        if kind == "none":
            n_noev += 1
        if not claims:
            n_nocite += 1
        lines.append("## [%d] %s  _(evidence: %s)_" % (n, name, kind))
        lines.append("**Cited by:**")
        lines += ["> " + c for c in claims] or ["> (no [%d] citation found in manuscript)" % n]
        lines.append("")
        lines.append("**Evidence (Results/Conclusions):**")
        lines.append("> " + results_conclusions(text))
        lines.append("")
        lines.append("**Verdict:** _____   **Why:** _____")
        lines.append("")
    lines.insert(6, "Coverage: %d refs | %d without fetched evidence | %d cited-but-unmatched\n"
                 % (len(nums), n_noev, n_nocite))
    open(out_path, "w", encoding="utf-8").write("\n".join(lines))
    print("Worksheet: %s  (%d refs; %d missing evidence)" % (out_path, len(nums), n_noev))

if __name__ == "__main__":
    main()
