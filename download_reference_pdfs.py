#!/usr/bin/env python3
"""download_reference_pdfs.py

Bulk-download a manuscript's reference PDFs over your institution's
IP-transparent journal access, by driving REAL Chrome (Playwright).

Why a browser and not curl/wget? Publishers (Wiley, Sage, Elsevier, T&F...)
return 403 or an HTML page to scripts even from an entitled campus IP, because
they gate on browser behaviour (JavaScript, cookies, fingerprint) -- not IP.
A real browser is indistinguishable from you clicking, so it gets the PDF.

USAGE
  1) pip install playwright         (uses your installed Chrome; no big download)
  2) Put identifiers in refs.txt (one per line): a PMID or a DOI, optional name:
        31142316
        10.1002/cre2.70305 | Zhang2026
        # lines starting with # are ignored
  3) python download_reference_pdfs.py            (or: python ... myrefs.txt)
  PDFs land in ./ref_pdfs/. Cookie banners and the PDF button are auto-clicked;
  PDFs opening in a new tab are captured automatically. If a publisher shows a
  "verify you're human" box, click it -- the script waits patiently.

  Two reliability upgrades:
  * REPOSITORY-FIRST -- before any browser, each ref is looked up in OpenAlex +
    Unpaywall; if a repository (Pure/IRIS/handle/CORE/uni) hosts the PDF it is
    fetched with a plain GET (no browser, no CAPTCHA). This rescues open-access
    refs that NCBI PMC now hides behind a reCAPTCHA.
  * --cdp -- attach to YOUR already-logged-in Chrome instead of a fresh profile.
    This is the only path that reliably defeats both Cloudflare and reCAPTCHA,
    because the requests carry your real, trusted session. Launch Chrome once:
        & "C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe" --remote-debugging-port=9222
    browse/log in normally, then run:  python download_reference_pdfs.py --cdp

  Anything the browser passes miss gets a final automatic try that forces Chrome
  to DOWNLOAD pdfs instead of opening the inline viewer (rescues Elsevier/
  ScienceDirect, Taylor & Francis, and some Lancet PDFs that only open the viewer).

  A machine-readable outcome log is written to <OUT>/_run_report.csv (one row per
  ref: how it was obtained, or why it failed) so reliability can be measured.

REQUIREMENTS: Python 3.8+, Google Chrome, and on-network/VPN access that is
IP-transparent (a fresh Incognito window gets the PDF without any login).
"""
import csv, json, os, re, socket, subprocess, sys, shutil, time, urllib.request, urllib.parse
from concurrent.futures import ThreadPoolExecutor

HERE = os.path.dirname(os.path.abspath(__file__))

# ---- CLI / env parsing: [refs.txt] [--cdp] [--port=NNNN]; REF_OUT_DIR env overrides OUT ----
_argv = sys.argv[1:]
CDP = "--cdp" in _argv
CDP_PORT = int(os.environ.get("CDP_PORT", "9222"))
_rest = []
for a in _argv:
    if a == "--cdp":
        continue
    if a.startswith("--port="):
        CDP_PORT = int(a.split("=", 1)[1]); continue
    _rest.append(a)
REFS_FILE = _rest[0] if _rest else os.path.join(HERE, "refs.txt")
OUT = os.environ.get("REF_OUT_DIR") or os.path.join(HERE, "ref_pdfs")
# Unpaywall and OpenAlex's polite pool both want a contact address. There is no sensible default
# here -- shipping one person's address would send every user's traffic under their name.
EMAIL = os.environ.get("UNPAYWALL_EMAIL", "").strip()
if not EMAIL:
    sys.exit("Set UNPAYWALL_EMAIL to your own address first:\n"
             "    Windows      set UNPAYWALL_EMAIL=you@university.edu\n"
             "    macOS/Linux  export UNPAYWALL_EMAIL=you@university.edu\n"
             "Unpaywall/OpenAlex use it only to reach you if a script misbehaves.\n"
             "  https://unpaywall.org/products/api")
WAIT_S = 120            # patient wait per paper for a human click; captures early if auto-grabbed
CH_GRACE = 40           # seconds to allow a challenge to clear before bailing (no click-loops)
WORKERS = int(os.environ.get("REF_WORKERS", "8"))  # parallelism for no-browser API/GET lookups
TRY_CF = bool(os.environ.get("REF_TRY_CF"))  # attempt Elsevier/ScienceDirect-class Cloudflare pubs
                                             # instead of auto-skipping (on-campus warmed test)
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/126.0 Safari/537.36")
os.makedirs(OUT, exist_ok=True)

CDP_HELP = (
    "\n[--cdp] Chrome is not listening on port %d. To use a real (non-automation)\n"
    "Chrome that clears Cloudflare/reCAPTCHA, CLOSE all Chrome windows, then launch\n"
    "(modern Chrome IGNORES the debug port on the default profile -- a dedicated\n"
    "--user-data-dir is REQUIRED):\n"
    '    & "C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe" '
    '--remote-debugging-port=%d --user-data-dir="$env:LOCALAPPDATA\\chrome_refdl_cdp"\n'
    "browse to a publisher once (solve any human-check), then re-run with --cdp.\n"
    "Falling back to a fresh automation browser for now.\n")

def valid_pdf(path):
    """A real PDF, dependency-free: %PDF header + %%EOF trailer + >5KB.
    (Header+size alone is not enough -- truncated/HTML files pass that but have
    no %%EOF.)"""
    try:
        sz = os.path.getsize(path)
        if sz <= 5000:
            return False
        with open(path, "rb") as f:
            if f.read(5)[:4] != b"%PDF":
                return False
            f.seek(max(0, sz - 3072))
            return b"%%EOF" in f.read()
    except Exception:
        return False

def _host(url):
    try:
        return urllib.parse.urlparse(url or "").netloc.lower()
    except Exception:
        return ""

# Consent overlays sit ON TOP of the page and swallow clicks, so a run can fail at the very last
# step: the PDF button is right there but every click lands on the banner. 2026-08-07: the user
# reported exactly this, and the cause was that "Accept non-essential cookies" (Sage/Elsevier's
# current wording) was missing from this list. Keep wording variants generous -- a stale selector
# here costs a whole reference.
COOKIE = ["#onetrust-accept-btn-handler", "#truste-consent-button",
          "button:has-text('Accept non-essential cookies')",   # Sage / Elsevier (2026 wording)
          "button:has-text('Accept all cookies')",
          "button:has-text('Accept all')", "button:has-text('Accept All Cookies')",
          "button:has-text('Accept All')", "button:has-text('Accept & close')",
          "button:has-text('I Accept')", "button:has-text('Agree')",
          "[aria-label='Accept cookies']",
          "button:has-text('모두 수락')", "button:has-text('동의')"]
PDFBTN = ["a:has-text('View PDF')", "a:has-text('Download PDF')", "a[aria-label*='PDF' i]",
          "a:has-text('Full text PDF')", "a:has-text('PDF')"]

# Stealth: hide the automation fingerprints (navigator.webdriver etc.) that make
# Cloudflare/Elsevier throw a "verify you're human" challenge at Playwright. With these
# patched, many publisher pages (ScienceDirect, thelancet) load with NO challenge at all.
STEALTH = """
Object.defineProperty(navigator, 'webdriver', {get: () => undefined});
Object.defineProperty(navigator, 'languages', {get: () => ['en-US','en']});
Object.defineProperty(navigator, 'plugins', {get: () => [1,2,3,4,5]});
window.chrome = window.chrome || {runtime: {}};
const _q = window.navigator.permissions && window.navigator.permissions.query;
if (_q) window.navigator.permissions.query = (p) =>
  p && p.name === 'notifications' ? Promise.resolve({state: Notification.permission}) : _q(p);
"""

# Human-challenge detection (Cloudflare Turnstile / reCAPTCHA / NCBI "보안 확인").
CH = ["challenges.cloudflare.com", "just a moment", "verify you are human",
      "checking your browser", "recaptcha", "보안 확인", "enable javascript and cookies"]

# Publishers whose Cloudflare Turnstile re-challenges automation forever. If one of
# these is challenging, do NOT ask the user to click (it never sticks) -- skip on
# sight and log it for a manual/one-click grab (or a warmed --cdp retry).
KNOWN_CF = ("sciencedirect.com", "elsevier.com", "thelancet.com", "cell.com",
            "linkinghub.elsevier", "academic.oup.com",  # OUP: article-page behavioral loop
            "neurology.org")                             # AAN Neurology: reCAPTCHA (behavioral)

def challenge_kind(pg):
    """Return 'recaptcha', 'cloudflare', or None for the page's current state."""
    try:
        if pg.query_selector('iframe[src*="recaptcha"]'):
            return "recaptcha"
        if pg.query_selector('iframe[src*="challenges.cloudflare.com"]'):
            return "cloudflare"
        t = (pg.title() or "").lower()
        if "recaptcha" in t or "보안 확인" in t:
            return "recaptcha"
        if "just a moment" in t:
            return "cloudflare"
        b = (pg.inner_text("body")[:600] or "").lower()
        if not any(m in b for m in CH):
            return None
        if "recaptcha" in b or "보안 확인" in b:
            return "recaptcha"
        return "cloudflare"
    except Exception:
        return None

def find_pdf_link(page):
    """Scan the page for a plausible PDF <a> href when citation_pdf_url is absent
    (some publishers -- Nature news, etc. -- omit the meta tag). Returns an
    absolute URL or None."""
    try:
        for a in page.query_selector_all("a"):
            href = (a.get_attribute("href") or "")
            hl = href.lower()
            try:
                txt = (a.inner_text() or "").strip().lower()
            except Exception:
                txt = ""
            if (".pdf" in hl or "/pdf" in hl) and not any(s in hl for s in ("/bin/", "mmc", "suppl", "supplement")):
                if href.startswith("/"):
                    href = page.url.split("/")[0] + "//" + page.url.split("/")[2] + href
                return href
            if txt in ("pdf", "download pdf", "full text pdf", "view pdf"):
                if href.startswith("/"):
                    href = page.url.split("/")[0] + "//" + page.url.split("/")[2] + href
                return href or None
    except Exception:
        pass
    return None

def direct_pdf_url(landed, doi):
    """Publisher-specific direct-PDF URL that downloads once the domain's
    human-check is cleared (so the user only solves the check, no PDF click)."""
    d = (landed or "").lower()
    if "sagepub" in d:      return "https://journals.sagepub.com/doi/pdf/%s?download=true" % doi
    if "tandfonline" in d:  return "https://www.tandfonline.com/doi/pdf/%s?download=true" % doi
    if "acpjournals" in d:  return "https://www.acpjournals.org/doi/pdf/%s" % doi
    # Nature/Springer: article <suffix> -> /articles/<suffix>.pdf. Nature *news* items
    # (DOI 10.1038/d41573-...) have a PDF button but NO citation_pdf_url meta, so this
    # constructed URL is the only way the script finds them.
    if "nature.com" in d and doi and doi.lower().startswith("10.1038/"):
        return "https://www.nature.com/articles/%s.pdf" % doi.split("/", 1)[1]
    # Wiley: use the DOWNLOAD endpoint (pdfdirect) on the SAME subdomain the article
    # landed on -- the inline /doi/pdf/ viewer Cloudflare-loops, and the PDF host is
    # often a different subdomain (aap.onlinelibrary vs onlinelibrary) that the article
    # page's cleared challenge did NOT warm. Staying on the landed host reuses that trust.
    if "wiley.com" in d:
        return "https://%s/doi/pdfdirect/%s?download=true" % (_host(landed) or "onlinelibrary.wiley.com", doi)
    return None

REFS_TEMPLATE = """# One reference per line: a PubMed ID (PMID) OR a DOI. Optional "| Name".
# Lines starting with # are ignored. Replace the examples below with your refs.
# Tip: in PubMed, select your refs -> Save -> Format: PMID to get a plain list.
31142316
29676998 | Levine2018
10.1002/cre2.70305 | Zhang2026
"""

def _chrome_found():
    if shutil.which("google-chrome") or shutil.which("google-chrome-stable") or shutil.which("chrome"):
        return True
    for c in (r"C:\Program Files\Google\Chrome\Application\chrome.exe",
              r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
              os.path.expandvars(r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe"),
              "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"):
        if os.path.exists(c):
            return True
    return False

def preflight():
    """Check the three prerequisites and give a clear, actionable message for each."""
    if sys.version_info < (3, 8):
        sys.exit("ERROR: needs Python 3.8+ (you have %d.%d). Install a newer Python." % sys.version_info[:2])
    try:
        import playwright  # noqa: F401
    except ImportError:
        sys.exit("ERROR: Playwright is not installed.\n\n    pip install playwright\n\n"
                 "then run this script again.")
    if not _chrome_found():
        print("! Google Chrome not detected in the usual location. If the browser fails to\n"
              "  launch below, install Chrome: https://www.google.com/chrome/")
    try:
        urllib.request.urlopen("https://doi.org", timeout=8)
    except Exception:
        print("! Could not reach the internet (https://doi.org). Connect to your campus\n"
              "  network or VPN before running.")
    print("Preflight OK. NOTE: your journal access must be IP-TRANSPARENT -- a fresh\n"
          "Incognito window must open paywalled PDFs with NO login (on-campus or VPN).\n")

def load_refs():
    if not os.path.exists(REFS_FILE):
        with open(REFS_FILE, "w", encoding="utf-8") as f:
            f.write(REFS_TEMPLATE)
        sys.exit("Created a template '%s'. Put your PMIDs/DOIs in it, then run this again." % REFS_FILE)
    # Number by REFERENCE position (only counting real refs), NOT by file line -- else a
    # comment/blank line shifts every NN and misaligns downstream tools (verify_citations
    # then pairs citation [N] with reference N-1's evidence).
    items = []
    n = 0
    for line in open(REFS_FILE, encoding="utf-8"):
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        n += 1
        name = None
        if "|" in s:
            s, name = [x.strip() for x in s.split("|", 1)]
        pmid = s if s.isdigit() else None
        doi = None if pmid else s
        items.append((n, name or re.sub(r"[^A-Za-z0-9]+", "", s)[:24] or str(n), pmid, doi))
    return items

def _http_json(url):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
    return json.load(urllib.request.urlopen(req, timeout=25))

def _http_get(url, timeout=25):
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    return urllib.request.urlopen(req, timeout=timeout).read()

def epmc(pmid, doi):
    """Resolve PMCID + DOI via Europe PMC (for the open-access fallback)."""
    q = ("EXT_ID:%s AND SRC:MED" % pmid) if pmid else ('DOI:"%s"' % doi)
    url = ("https://www.ebi.ac.uk/europepmc/webservices/rest/search?query=%s"
           "&resultType=core&format=json" % urllib.parse.quote(q))
    try:
        res = json.load(urllib.request.urlopen(url, timeout=25))["resultList"]["result"]
        if res:
            return res[0].get("pmcid"), (doi or res[0].get("doi"))
    except Exception:
        pass
    return None, doi

# ---- Repository-first resolution (no browser) --------------------------------
# Institutional repositories serve the accepted-manuscript PDF over a plain GET
# with no CAPTCHA and no publisher paywall. Prefer them over publisher hosts.
# Repository hosts worth trying via plain GET, ranked ahead of publisher hosts.
# NB: NCBI PMC / Europe PMC are deliberately excluded -- they block plain-GET bots
# now, so they belong to the browser PMC fallback, not this path.
REPO_HINTS = ("pure.", "iris.", "refubium", "hdl.handle.net", "core.ac.uk", ".edu",
              "repositor", "diva-portal", "escholarship", "dspace", "eprints",
              "spiral.imperial", "research-repository", "hal.", "semanticscholar",
              "biorxiv", "medrxiv", "zenodo", "osf.io")

def _rank_repo_first(urls):
    seen, out = set(), []
    scored = sorted([u for u in urls if u],
                    key=lambda u: 0 if any(h in u.lower() for h in REPO_HINTS) else 1)
    for u in scored:
        if u not in seen:
            seen.add(u); out.append(u)
    return out

def repo_candidates(pmid, doi):
    """Collect OA PDF URLs from OpenAlex + Unpaywall, repository hosts first.
    Returns (ranked_urls, doi) -- doi may be filled in from Europe PMC/OpenAlex.

    OpenAlex's `works/pmid:<PMID>` route 404s for some PMIDs, but the DOI route
    is reliable and returns the best repository copies -- and Unpaywall needs the
    DOI too. So resolve the DOI up front (Europe PMC) and query by DOI first."""
    urls = []
    if pmid and not doi:
        try:
            _pmcid, doi = epmc(pmid, None)
        except Exception:
            pass
    keys = []
    if doi:
        keys.append("doi:" + doi)          # reliable route, best repository copies
    if pmid:
        keys.append("pmid:" + pmid)        # fallback (may 404)
    for key in keys:
        try:
            d = _http_json("https://api.openalex.org/works/%s" % urllib.parse.quote(key, safe=":/"))
        except Exception:
            continue
        if not doi and d.get("doi"):
            doi = d["doi"].replace("https://doi.org/", "")
        for loc in (d.get("locations") or []):
            if loc.get("pdf_url"):
                urls.append(loc["pdf_url"])
        blo = d.get("best_oa_location") or {}
        if blo.get("pdf_url"):
            urls.append(blo["pdf_url"])
        if urls:
            break                          # got usable candidates; skip the fallback route
    if doi:
        try:
            d = _http_json("https://api.unpaywall.org/v2/%s?email=%s"
                           % (urllib.parse.quote(doi), urllib.parse.quote(EMAIL)))
            for loc in (d.get("oa_locations") or []):
                u = loc.get("url_for_pdf") or loc.get("url")
                if u:
                    urls.append(u)
        except Exception:
            pass
    if doi:
        # Semantic Scholar open-access PDF (broad coverage incl. non-biomed)
        try:
            d = _http_json("https://api.semanticscholar.org/graph/v1/paper/DOI:%s"
                           "?fields=openAccessPdf" % urllib.parse.quote(doi))
            u = (d.get("openAccessPdf") or {}).get("url")
            if u:
                urls.append(u)
        except Exception:
            pass
        # Crossref text-mining PDF links
        try:
            d = _http_json("https://api.crossref.org/works/%s" % urllib.parse.quote(doi))
            for L in (d.get("message", {}).get("link") or []):
                if "pdf" in (L.get("content-type", "") + " " + L.get("URL", "")).lower():
                    urls.append(L["URL"])
        except Exception:
            pass
    return _rank_repo_first(urls), doi

def repo_pdf(path, pmid, doi):
    """Try each repository/OA candidate with a plain GET. On the first that is a
    real PDF, write it to `path` and return the winning URL; else return None.
    Candidates are capped and given a short timeout so dead links fail fast."""
    cands, _doi = repo_candidates(pmid, doi)
    for u in cands[:6]:
        try:
            req = urllib.request.Request(u, headers={"User-Agent": UA,
                                                     "Accept": "application/pdf,*/*"})
            data = urllib.request.urlopen(req, timeout=12).read()
        except Exception:
            continue
        if data[:5] == b"%PDF-" and len(data) > 5000:
            try:
                open(path, "wb").write(data)
            except Exception:
                continue
            if valid_pdf(path):
                return u
            try:
                os.remove(path)
            except Exception:
                pass
    return None

# ---- OA full text via API (no browser, no CAPTCHA) ---------------------------
# For the read/verify goal, the article's FULL TEXT beats a PDF: machine-readable and
# not browser-gated. PMC's OA subset is served as XML/JSON by Europe PMC and NCBI BioC,
# so OA references need no Chrome at all -- this rescues most of the reCAPTCHA failures.

def idconv(pmid, doi):
    """PMID/DOI -> PMCID via NCBI's ID converter (no browser). Returns 'PMC#' or None."""
    key = pmid or doi
    if not key:
        return None
    try:
        d = _http_json("https://www.ncbi.nlm.nih.gov/pmc/utils/idconv/v1.0/"
                       "?tool=refdl&email=%s&ids=%s&format=json"
                       % (urllib.parse.quote(EMAIL), urllib.parse.quote(str(key))))
        recs = d.get("records") or []
        if recs and recs[0].get("pmcid"):
            return recs[0]["pmcid"]
    except Exception:
        pass
    return None

def fulltext_api(pmcid):
    """Fetch OA full text for a PMCID without a browser. Returns (bytes, ext) where
    ext is 'xml' (Europe PMC) or 'json' (NCBI BioC); (None, None) if not OA-available."""
    pid = pmcid if pmcid.startswith("PMC") else "PMC" + pmcid
    try:
        b = _http_get("https://www.ebi.ac.uk/europepmc/webservices/rest/%s/fullTextXML" % pid)
        if b and len(b) > 2000 and b"<" in b[:200]:
            return b, "xml"
    except Exception:
        pass
    try:
        b = _http_get("https://www.ncbi.nlm.nih.gov/research/bionlp/RESTful/pmcoa.cgi/"
                      "BioC_json/%s/unicode" % pid)
        if b and len(b) > 2000 and b.lstrip()[:1] in (b"{", b"["):
            return b, "json"
    except Exception:
        pass
    return None, None

def fulltext_to_txt(content, ext):
    """Reduce full-text XML/BioC-JSON to readable plain text (drops refs/tables/markup)."""
    try:
        if ext == "json":
            d = json.loads(content)
            if isinstance(d, list):
                d = d[0] if d else {}
            out = []
            for doc in (d.get("documents") or []):
                for p in (doc.get("passages") or []):
                    t = p.get("text")
                    if t:
                        out.append(t)
            return "\n".join(out)
        s = content.decode("utf-8", "replace")
        s = re.sub(r"(?is)<(ref-list|table-wrap|xref|fig|script|style)\b.*?</\1>", " ", s)
        s = re.sub(r"<[^>]+>", " ", s)
        return re.sub(r"\s+", " ", s).strip()
    except Exception:
        return ""

def abstract_text(pmid, doi):
    """Last-resort verification aid: the abstract from Europe PMC (works for almost
    every PubMed article, OA or not, no browser). Returns plain text or None."""
    q = ("EXT_ID:%s AND SRC:MED" % pmid) if pmid else ('DOI:"%s"' % doi)
    url = ("https://www.ebi.ac.uk/europepmc/webservices/rest/search?query=%s"
           "&resultType=core&format=json" % urllib.parse.quote(q))
    try:
        res = _http_json(url)["resultList"]["result"]
        if res and res[0].get("abstractText"):
            ab = re.sub(r"<[^>]+>", " ", res[0]["abstractText"])
            return re.sub(r"\s+", " ", ab).strip()
    except Exception:
        pass
    # Fallbacks for refs Europe PMC has no abstract for (non-biomed / non-PubMed DOIs).
    if doi:
        try:
            d = _http_json("https://api.semanticscholar.org/graph/v1/paper/DOI:%s"
                           "?fields=abstract" % urllib.parse.quote(doi))
            if d.get("abstract"):
                return re.sub(r"\s+", " ", d["abstract"]).strip()
        except Exception:
            pass
        try:
            d = _http_json("https://api.crossref.org/works/%s" % urllib.parse.quote(doi))
            ab = d.get("message", {}).get("abstract")
            if ab:
                ab = re.sub(r"<[^>]+>", " ", ab)
                return re.sub(r"\s+", " ", ab).strip()
        except Exception:
            pass
    return None

# ---- identity check: did we fetch the RIGHT paper? (title match) -------------
# Catches a candidate URL / browser tab that returned a DIFFERENT article than the
# reference. (It CANNOT catch a wrong DOI/PMID in the source list -- both the expected
# title and the fetched file then come from the same wrong id.)

def expected_title(pmid, doi):
    """Authoritative title from Europe PMC (by id) or Crossref (by DOI)."""
    q = ("EXT_ID:%s AND SRC:MED" % pmid) if pmid else ('DOI:"%s"' % doi)
    try:
        res = _http_json("https://www.ebi.ac.uk/europepmc/webservices/rest/search?query=%s"
                         "&resultType=lite&format=json" % urllib.parse.quote(q))["resultList"]["result"]
        if res and res[0].get("title"):
            return res[0]["title"]
    except Exception:
        pass
    if doi:
        try:
            t = _http_json("https://api.crossref.org/works/%s" % urllib.parse.quote(doi)).get("message", {}).get("title")
            if t:
                return t[0]
        except Exception:
            pass
    return None

def _pdf_first_text(path):
    # Whole first page (not a short prefix): journal PDFs put a header/boilerplate band
    # above the title, so a 900-char cut misses the title on BMC/Elsevier/etc. layouts.
    try:
        import fitz
        doc = fitz.open(path)
        t = doc[0].get_text() if doc.page_count else ""
        doc.close()
        if len(t.strip()) >= 30:
            return t[:4000]
    except Exception:
        pass
    # Fallback: pdfminer handles some PDFs whose streams MuPDF can't decode (zlib errors).
    # If BOTH engines yield almost nothing (image-only / odd font encoding), return "" so
    # identity stays 'unchecked' (honest) rather than a false 'mismatch' on empty text.
    try:
        from pdfminer.high_level import extract_text
        t = extract_text(path, maxpages=1) or ""
        return t[:4000] if len(t.strip()) >= 30 else ""
    except Exception:
        return ""

def pdf_decodes(path):
    """True if the PDF's first page actually yields content (text, or a non-blank
    render). valid_pdf() only checks %PDF+%%EOF+size, so a structurally-valid but
    CORRUPT download (streams won't decompress) passes it -- this catches those."""
    try:
        import fitz
        d = fitz.open(path)
        if not d.page_count:
            return False
        pg = d[0]
        if len((pg.get_text() or "").strip()) >= 20:
            return True
        pix = pg.get_pixmap(dpi=72)          # rasterise; corrupt streams -> blank page
        s = pix.samples
        dark = sum(1 for i in range(0, len(s), max(1, pix.n)) if s[i] < 240)
        return dark > 300
    except Exception:
        return False

def fetched_title_text(path, reason):
    """Text from the fetched artifact to match a title against; '' if uncheckable."""
    base = re.sub(r"\.(txt|pdf|xml|json)$", "", path)
    xp = base + ".xml"
    if os.path.exists(xp):
        try:
            s = open(xp, encoding="utf-8", errors="replace").read(20000)
            m = re.search(r"(?is)<article-title[^>]*>(.*?)</article-title>", s)
            if m:
                return re.sub(r"<[^>]+>", " ", m.group(1))
        except Exception:
            pass
    pdfp = base + ".pdf"
    if os.path.exists(pdfp):
        return _pdf_first_text(pdfp)
    if path.endswith(".txt") and os.path.exists(path):
        return open(path, encoding="utf-8", errors="replace").read(900)
    return ""

def title_match(expected, found):
    """True/False/None(unchecked): >=55% of the title's significant words present."""
    if not expected or not found:
        return None
    norm = lambda s: [w for w in re.sub(r"[^a-z0-9 ]", " ", s.lower()).split() if len(w) > 3]
    e = set(norm(expected))
    f = set(norm(found))
    if not e:
        return None
    return (len(e & f) / len(e)) >= 0.55

def cdp_alive(port):
    try:
        s = socket.create_connection(("127.0.0.1", port), timeout=2); s.close(); return True
    except Exception:
        return False

def _final_host(doi):
    """Resolve a DOI to its landing host without a browser (best-effort, for
    pre-warming). Cloudflare hosts that block this simply warm inline instead."""
    for method in ("HEAD", "GET"):
        try:
            req = urllib.request.Request("https://doi.org/" + doi, method=method,
                                         headers={"User-Agent": UA})
            h = _host(urllib.request.urlopen(req, timeout=10).url)
            if h and h != "doi.org":
                return h
        except Exception:
            continue
    return ""

def prewarm_hosts(todo):
    """Print the unique publisher domains the browser pass will hit, so the user can
    clear each Cloudflare box ONCE up front (warming persists for the whole run)."""
    dois = [doi for (_n, _name, _pmid, doi) in todo if doi]
    if not dois:
        return
    with ThreadPoolExecutor(max_workers=WORKERS) as ex:
        hosts = [h for h in ex.map(_final_host, dois) if h]
    uniq = sorted(set(hosts))
    if uniq:
        print("Pre-warm (open each ONCE in the Chrome window to clear Cloudflare up front):")
        for h in uniq:
            print("   https://%s/" % h)

def run_pass(sync_playwright, refs, force_dl, results, pass_tag, cdp_port=None):
    """Download `refs` into OUT, recording outcome/reason into `results`.

    pass_tag: 'cdp' | 'launch' | 'force' (labels the report reason on success).
    force_dl=True relaunches a fresh Chrome configured to DOWNLOAD PDFs instead of
    opening the inline viewer (rescues Elsevier/T&F/Lancet viewer-only PDFs).
    cdp_port set => attach to the user's already-running Chrome via connect_over_cdp
    (their trusted session defeats Cloudflare/reCAPTCHA)."""
    import tempfile
    with sync_playwright() as p:
        if cdp_port:
            browser = p.chromium.connect_over_cdp("http://127.0.0.1:%d" % cdp_port)
            ctx = browser.contexts[0] if browser.contexts else browser.new_context(accept_downloads=True)
            protect = list(ctx.pages)            # user's own tabs -- never close these
            page = ctx.new_page()
            try: ctx.add_init_script(STEALTH)
            except Exception: pass
            closer = browser                     # .close() only disconnects; user's Chrome stays open
        elif force_dl:
            udd = os.path.join(tempfile.gettempdir(), "chrome_refdl_prof_%d" % os.getpid())
            os.makedirs(os.path.join(udd, "Default"), exist_ok=True)
            json.dump({"plugins": {"always_open_pdf_externally": True}},
                      open(os.path.join(udd, "Default", "Preferences"), "w"))
            ctx = p.chromium.launch_persistent_context(
                udd, channel="chrome", headless=False, accept_downloads=True,
                args=["--disable-blink-features=AutomationControlled"])
            ctx.add_init_script(STEALTH)
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            protect = []
            closer = ctx
        else:
            browser = p.chromium.launch(channel="chrome", headless=False,
                                        args=["--disable-blink-features=AutomationControlled"])
            ctx = browser.new_context(accept_downloads=True)
            ctx.add_init_script(STEALTH)
            page = ctx.new_page()
            protect = []
            closer = browser
        st = {"path": None, "got": False, "via": "publisher"}

        def flush_tabs():
            for pg in list(ctx.pages):
                if pg is page or pg in protect:
                    continue
                try: pg.close()
                except Exception: pass

        def save_bytes(b):
            if not (b and b[:4] == b"%PDF" and len(b) > 5000 and st["path"] and not st["got"]):
                return False
            open(st["path"], "wb").write(b)
            if valid_pdf(st["path"]):
                st["got"] = True; return True
            try: os.remove(st["path"])
            except Exception: pass
            return False

        def on_download(dl):
            if st["path"] and not st["got"]:
                try:
                    dl.save_as(st["path"])
                    if valid_pdf(st["path"]):
                        st["got"] = True
                    else:
                        os.remove(st["path"])
                except Exception:
                    pass

        def body(resp):
            try: return resp.body()
            except Exception: return b""

        def on_page(pg):   # a new tab (often the inline PDF viewer)
            try:
                pg.on("response", lambda r: ("pdf" in r.headers.get("content-type", "").lower())
                      and not st["got"] and save_bytes(body(r)))
            except Exception:
                pass
            try:
                pg.wait_for_load_state("domcontentloaded", timeout=20000)
                r = ctx.request.get(pg.url)
                if r.ok:
                    save_bytes(r.body())
            except Exception:
                pass

        ctx.on("download", on_download)
        ctx.on("page", on_page)
        try:
            page.on("response", lambda r: ("pdf" in r.headers.get("content-type", "").lower())
                    and not st["got"] and save_bytes(body(r)))
        except Exception:
            pass

        def nav_download(url, timeout):
            if not url or st["got"]:
                return
            try:
                with page.expect_download(timeout=timeout):
                    try:
                        page.goto(url, wait_until="commit")
                    except Exception:
                        pass
            except Exception:
                pass

        for n, name, pmid, doi in refs:
            t0 = time.perf_counter()
            path = os.path.join(OUT, "%02d_%s.pdf" % (n, name))
            if valid_pdf(path):
                print("== %-22s already have" % name); continue
            # DISARM capture during the inter-ref transition: with st["path"]=None any
            # late download/response from the PREVIOUS ref (that outran its tab flush)
            # is discarded instead of being saved under THIS ref's name (cross-attribution).
            st["path"] = None
            # flush stale tabs / in-flight responses from the previous ref so we
            # never capture the wrong article, then arm capture for this one.
            flush_tabs()
            try: page.goto("about:blank"); page.wait_for_timeout(600)
            except Exception: pass
            pmcid, doi = epmc(pmid, doi)
            st["path"], st["got"], st["via"], st["reason_hint"] = path, False, "publisher", None
            landed = None
            dpu = None  # publisher direct-PDF URL (e.g. Sage /doi/pdf/)
            # (1) publisher article page via DOI
            if doi:
                try:
                    page.goto("https://doi.org/" + doi, wait_until="domcontentloaded")
                    page.wait_for_timeout(2500)
                    landed = page.url
                    # Bail on a known-Cloudflare publisher THE MOMENT we land, before the
                    # cookie/citation/PDF-button steps -- otherwise its reCAPTCHA sits on
                    # screen for ~5-10s and tempts a (futile) click. OA copies were already
                    # taken by the no-browser passes; the rest fall to the abstract fallback.
                    if not TRY_CF and any(h in _host(landed) for h in KNOWN_CF):
                        print("--  %-22s %s -> Cloudflare publisher, skipping on sight" % (name, _host(landed)))
                        _r = results.get(n)
                        if _r is not None and _r.get("outcome") != "ok":
                            _r.update(reason="fail_cloudflare", host=_host(landed),
                                      elapsed=round(time.perf_counter() - t0, 1))
                        flush_tabs()
                        continue
                    for s in COOKIE:
                        try:
                            e = page.query_selector(s)
                            if e and e.is_visible():
                                e.click(timeout=1500); break
                        except Exception:
                            pass
                    dpu = direct_pdf_url(page.url, doi)
                    cpu = None
                    try:
                        cpu = page.get_attribute('meta[name="citation_pdf_url"]', "content", timeout=3000)
                    except Exception:
                        pass
                    # no citation_pdf_url meta? scan the page for a PDF link (Nature news etc.)
                    if not cpu and not dpu and not any(h in _host(page.url) for h in KNOWN_CF):
                        cpu = find_pdf_link(page)
                    # Grab now ONLY if the article page is not challenged. If it IS challenged,
                    # do nothing here -- the wait loop lets the user clear the box on the article
                    # page (one solve), then this same logic runs.
                    if not challenge_kind(page):
                        # (a) human-equivalent FIRST: click the on-page "Download PDF" button.
                        # The click carries the article-page referer/session, so with the profile
                        # set to force-download the PDF saves -- and it avoids a bare goto to the
                        # PDF endpoint, which Cloudflare re-challenges as if accessed directly.
                        if not st["got"] and not any(h in _host(page.url) for h in KNOWN_CF):
                            for s in PDFBTN:
                                try:
                                    e = page.query_selector(s)
                                    if e and e.is_visible():
                                        e.click(timeout=2000); page.wait_for_timeout(3500); break
                                except Exception:
                                    pass
                        # (b) fallback: the constructed direct URL / citation_pdf_url
                        if not st["got"] and (cpu or dpu):
                            nav_download(dpu or cpu, 8000)
                            if not st["got"] and cpu and cpu != dpu:
                                nav_download(cpu, 8000)
                except Exception:
                    pass
            # (2) open-access fallback via PMC
            if not st["got"] and pmcid:
                st["via"] = "pmc"
                pid = pmcid if pmcid.startswith("PMC") else "PMC" + pmcid
                try:
                    page.goto("https://pmc.ncbi.nlm.nih.gov/articles/%s/" % pid, wait_until="domcontentloaded")
                    page.wait_for_timeout(1500)
                    cpu = None
                    try:
                        cpu = page.get_attribute('meta[name="citation_pdf_url"]', "content", timeout=3000)
                    except Exception:
                        pass
                    if cpu:
                        nav_download(cpu, 12000)
                except Exception:
                    pass
            # (3) patient wait: you ONLY solve a 'verify you're human' box. The moment
            #     the article loads (citation_pdf_url appears), the PDF auto-downloads
            #     (Sage/T&F/ACP via their direct /doi/pdf/ URL).
            st["via"] = "publisher" if doi else st["via"]
            # Known-Cloudflare publisher (Elsevier/ScienceDirect/Lancet/Cell): if the quick
            # citation_pdf_url path above didn't already get it, DO NOT fight the Turnstile
            # loop -- skip on sight, no detection, no wait, no prompt. (OA copies are handled
            # by the repository-first pass; what reaches here is paywalled and unwinnable.)
            # REF_TRY_CF disables this skip so an on-campus warmed session can attempt them.
            if not TRY_CF and not st["got"] and any(h in _host(landed) for h in KNOWN_CF):
                st["reason_hint"] = "fail_cloudflare"
                print("--  %-22s Elsevier/ScienceDirect-class Cloudflare publisher -> skipping (grab in a"
                      " normal tab, or warm it once then --cdp). NOT asking you to click." % name)
                rec = results.get(n)
                if rec is not None and rec.get("outcome") != "ok":
                    rec.update(reason="fail_cloudflare", host=_host(landed),
                               elapsed=round(time.perf_counter() - t0, 1))
                flush_tabs()
                continue
            print(">>> %-22s solve a 'verify you're human' box ONCE on the article page if it shows - I grab the PDF the moment it clears. Up to %ds..." % (name, WAIT_S))
            acted = st["got"]
            ch_since = None                      # loop-index a challenge was first seen
            for i in range(WAIT_S):
                if st["got"]:
                    break
                # A challenge on the ARTICLE page (Wiley/Sage/OUP...) clears with ONE human
                # solve -- give the user the full window and DON'T jump to the PDF URL until it
                # clears. (Unwinnable Elsevier/ScienceDirect loops never reach here: KNOWN_CF
                # publishers were already skipped on sight above.)
                kind = challenge_kind(page)
                if kind:
                    # Distinguish the two challenge locations:
                    #  - a PDF ENDPOINT (/pdf, /pdfdirect, .pdf) that challenges is an unwinnable
                    #    loop (Wiley's PDF host re-challenges even when the article page is warm)
                    #    -> bail instantly, don't make the user fight it.
                    #  - an ARTICLE page challenge clears with one human solve -> wait it out.
                    url_l = (page.url or "").lower()
                    if "/pdf" in url_l or url_l.endswith(".pdf"):
                        st["reason_hint"] = "fail_recaptcha" if kind == "recaptcha" else "fail_cloudflare"
                        print("    %s: PDF endpoint is Cloudflare-looping -> skipping (grab it by hand from the article page's PDF button)." % name)
                        break
                    if ch_since is None:
                        ch_since = i
                        st["reason_hint"] = "fail_recaptcha" if kind == "recaptcha" else "fail_cloudflare"
                        print("    challenge (%s) on %s - solve it ONCE on the article page; I grab the PDF the instant it clears. Don't navigate away." % (kind, name))
                    page.wait_for_timeout(1000)
                    continue                     # wait for the human to clear it (up to WAIT_S)
                ch_since = None                  # challenge cleared -> proceed to fetch the PDF
                st["reason_hint"] = None
                if not acted and doi:
                    acted = True  # challenge cleared -> try once
                    # click-first on the now-warmed article page (human-equivalent: the click
                    # carries referer/session so a force-download PDF saves without a bare goto
                    # that Cloudflare would re-challenge on the PDF endpoint).
                    if not any(h in _host(page.url) for h in KNOWN_CF):
                        for s in PDFBTN:
                            try:
                                e = page.query_selector(s)
                                if e and e.is_visible():
                                    e.click(timeout=2000); page.wait_for_timeout(3500); break
                            except Exception:
                                pass
                    if not st["got"]:
                        cpu = None
                        try:
                            cpu = page.get_attribute('meta[name="citation_pdf_url"]', "content", timeout=800)
                        except Exception:
                            pass
                        if cpu or dpu:
                            nav_download(dpu or cpu, 15000)
                            if not st["got"] and cpu and cpu != dpu:
                                nav_download(cpu, 12000)
                if i and i % 30 == 0:
                    print("    ...waiting for %s (%ds left)" % (name, WAIT_S - i))
                page.wait_for_timeout(1000)
            # ---- record outcome/reason for the report ----
            rec = results.get(n)
            if rec is not None:
                elapsed = round(time.perf_counter() - t0, 1)
                host = _host(landed)
                if st["got"]:
                    if pass_tag == "force":
                        reason = "ok_force_dl"
                    elif st["via"] == "pmc":
                        reason = "ok_pmc_oa"
                    else:
                        reason = "ok_publisher"
                    rec.update(outcome="ok", reason=reason, host=host or rec.get("host", ""), elapsed=elapsed)
                elif rec.get("outcome") != "ok":
                    reason = st.get("reason_hint") or "fail_unknown"
                    if reason == "fail_unknown":
                        kind = challenge_kind(page)
                        if kind == "recaptcha":
                            reason = "fail_recaptcha"
                        elif kind == "cloudflare":
                            reason = "fail_cloudflare"
                        elif doi or pmcid:
                            reason = "fail_paywall_noaccess"
                    rec.update(reason=reason, host=host or rec.get("host", ""), elapsed=elapsed)
            print(("OK  %s" % name) if st["got"] else ("--  %s  (grab manually)" % name))
            flush_tabs()
        closer.close()

def resolve_offline(ref):
    """PDF-first, no browser (thread-safe: touches only its own files): already-have
    -> repository PDF. Returns a result-field dict, or None if it needs the browser.
    Full text / abstract are NOT tried here -- they are last-resort fallbacks that run
    AFTER the browser, so an OA article's actual PDF gets a real chance first."""
    n, name, pmid, doi = ref
    path = os.path.join(OUT, "%02d_%s.pdf" % (n, name))
    if valid_pdf(path):
        return {"outcome": "ok", "reason": "ok_have"}
    if not (pmid or doi):
        return {"outcome": "fail", "reason": "fail_no_identifier"}
    t0 = time.perf_counter()
    win = repo_pdf(path, pmid, doi)
    if win:
        return {"outcome": "ok", "reason": "ok_repo", "host": _host(win),
                "elapsed": round(time.perf_counter() - t0, 1)}
    return None

def resolve_content(ref):
    """No-PDF fallback (only run once the PDF paths are exhausted): OA full text ->
    abstract. Full text preferred over abstract. Returns result dict or None."""
    n, name, pmid, doi = ref
    if not (pmid or doi):
        return None
    pmcid = idconv(pmid, doi) or epmc(pmid, doi)[0]
    if pmcid:
        ft, ext = fulltext_api(pmcid)
        txt = fulltext_to_txt(ft, ext) if ft else ""
        if len(txt) >= 500:
            base = os.path.join(OUT, "%02d_%s" % (n, name))
            try:
                open(base + "." + ext, "wb").write(ft)
                open(base + ".txt", "w", encoding="utf-8").write(txt)
                return {"outcome": "ok", "reason": "ok_fulltext", "host": "fulltext-api",
                        "path": base + ".txt", "_note": "%s %d chars" % (ext, len(txt))}
            except Exception:
                pass
    ab = abstract_text(pmid, doi)
    if ab and len(ab) >= 200:
        p = os.path.join(OUT, "%02d_%s_abstract.txt" % (n, name))
        try:
            open(p, "w", encoding="utf-8").write(ab)
            return {"outcome": "ok", "reason": "ok_abstract", "host": "europepmc",
                    "path": p, "_note": "abstract %d chars" % len(ab)}
        except Exception:
            pass
    return None

def _path_of(r):
    return os.path.join(OUT, "%02d_%s.pdf" % (r[0], r[1]))

def write_report(results):
    p = os.path.join(OUT, "_run_report.csv")
    with open(p, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["n", "name", "pmid", "doi", "host", "outcome", "reason",
                    "title_match", "elapsed_s", "path"])
        for n in sorted(results):
            r = results[n]
            w.writerow([r["n"], r["name"], r.get("pmid") or "", r.get("doi") or "",
                        r.get("host", ""), r["outcome"], r.get("reason", ""),
                        r.get("title_match", ""),
                        r.get("elapsed", ""), r["path"] if r["outcome"] == "ok" else ""])
    return p

def _grab_links(pmid, doi, host):
    """Actionable links to grab a ref by hand, publisher-aware."""
    out = []
    if pmid:
        out.append("PubMed: https://pubmed.ncbi.nlm.nih.gov/%s/" % pmid)
    if doi:
        out.append("Article: https://doi.org/%s" % doi)
        dl, h = doi.lower(), (host or "").lower()
        if "tandfonline" in h or dl.startswith("10.1080/"):
            out.append("T&F ePDF (viewer works, has a download button): "
                       "https://www.tandfonline.com/doi/epdf/%s?needAccess=true" % doi)
        elif "sciencedirect" in h or "elsevier" in h or dl.startswith("10.1016/"):
            out.append("(Elsevier/ScienceDirect: open the Article link in a NORMAL tab -- on campus "
                       "the PDF opens, click 'Download PDF'/'View PDF')")
        elif "wiley" in h or dl.startswith(("10.1002/", "10.1111/")):
            out.append("(Wiley: open the Article link, click the PDF button)")
        elif "oup" in h or dl.startswith("10.1093/"):
            out.append("(OUP: open the Article link, click PDF)")
    if not out:
        out.append("(no PMID/DOI -- book / non-indexed; get it from the library)")
    return out

def _how(reason):
    return {
        "fail_recaptcha": "reCAPTCHA publisher: open the Article link in a NORMAL tab (you pass the "
                          "human-check AS a human), then download the PDF.",
        "fail_cloudflare": "Cloudflare publisher: open the Article link in a NORMAL tab and download.",
        "ok_abstract": "Only the abstract was auto-fetched -- for the PDF, open the Article link and download.",
        "ok_fulltext": "Full text was fetched (.txt/.xml) but not the PDF file -- open the Article link to download the PDF.",
        "fail_paywall_noaccess": "No open-access copy found; try the Article link on your campus network, "
                                 "else request via Interlibrary Loan.",
        "fail_no_identifier": "No PMID/DOI (book / non-indexed) -- get it from the library.",
    }.get(reason, "Open the Article link and download the PDF.")

def _chrome_binary():
    """Locate chrome.exe. Duplicated from launch_cdp_chrome.py on purpose -- that module
    LAUNCHES Chrome at import time, so importing it here would spawn a browser as a side effect."""
    for c in (r"C:\Program Files\Google\Chrome\Application\chrome.exe",
              r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
              os.path.expandvars(r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe"),
              shutil.which("google-chrome"), shutil.which("chrome"),
              "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"):
        if c and os.path.exists(c):
            return c
    return None


def open_human_window(results, limit=12):
    """Open a SEPARATE Chrome window, owned by the human, with each missing ref's article page.

    Why a separate window and not tabs in the automation's window (user correction, 2026-08-07):
    the CDP window is where Playwright is working -- it navigates, opens and closes pages. A human
    trying to read, click and download in that same window gets their page yanked out from under
    them. So the two must not share a window.

    They SHOULD share the profile: the same --user-data-dir carries the Cloudflare clearances and
    logins already warmed up, plus plugins.always_open_pdf_externally so a click SAVES the PDF
    instead of previewing it. Launching chrome.exe again with that user-data-dir makes the running
    instance open a new window in the same profile -- separate window, shared session.

    This exists because the fast-bail rule is correct but incomplete: automation must not loop a
    human through repeated Cloudflare checks, yet Elsevier/Wiley/OUP hand the PDF over the moment
    a *human* navigates. So hand them the pages, not a list of links to copy-paste, in a window
    that is theirs to work in at their own pace. watch_downloads.py files whatever they save.
    """
    todo = [results[n] for n in sorted(results)
            if results[n]["outcome"] != "ok"
            or results[n].get("reason") in ("ok_abstract", "ok_fulltext")]
    if not todo:
        return 0
    urls = []
    for r in todo[:limit]:
        if r.get("doi"):
            urls.append((r["name"], "https://doi.org/%s" % r["doi"]))
        elif r.get("pmid"):
            urls.append((r["name"], "https://pubmed.ncbi.nlm.nih.gov/%s/" % r["pmid"]))
    if not urls:
        return 0
    # Group by DOI prefix (= publisher) so same-publisher tabs sit next to each other.
    # Why it matters (observed 2026-08-07): Cloudflare clearances are NOT permanent -- ScienceDirect
    # re-challenges after a while. A human clears it with ONE click per tab, but only if the tabs
    # are adjacent; scattered, they hunt for which tab is blocked. Grouping turns "find the blocked
    # ones" into "click through the first few in a row".
    def _publisher_key(url):
        # DOI registrant prefix ("10.1016") identifies the publisher. Take it from the URL
        # directly -- a naive split("/")[-2] breaks on DOI suffixes that contain slashes.
        m = re.search(r"/(10\.\d{4,9})/", url)
        return m.group(1) if m else url
    urls.sort(key=lambda nu: _publisher_key(nu[1]))
    chrome = _chrome_binary()
    if not chrome:
        print("   (Chrome not found -- use _manual_grab.md instead)")
        return 0
    udd = os.path.join(os.environ.get("LOCALAPPDATA", os.path.expanduser("~")), "chrome_refdl_cdp")
    if len(todo) > limit:
        print("   (%d refs missing; loading the first %d so the window stays usable)"
              % (len(todo), limit))
    # --new-window makes the FIRST url a new window; the rest join it as tabs.
    cmd = [chrome, "--user-data-dir=" + udd, "--new-window"] + [u for _, u in urls]
    flags = 0x00000008 | 0x00000200 if os.name == "nt" else 0   # DETACHED|NEW_PROCESS_GROUP
    try:
        subprocess.Popen(cmd, creationflags=flags, close_fds=True)
    except Exception as e:
        print("   (could not open the window: %s -- use _manual_grab.md)" % e)
        return 0
    for name, url in urls:
        print("   loaded: %-24s %s" % (name, url))
    return len(urls)


def write_manual_worksheet(results):
    """List every ref with no PDF + the exact links/steps to grab it by hand. Pairs with
    watch_downloads.py, which auto-files what the user then downloads."""
    todo = [results[n] for n in sorted(results)
            if results[n]["outcome"] != "ok"
            or results[n].get("reason") in ("ok_abstract", "ok_fulltext")]  # any ref with no PDF
    if not todo:
        return None
    p = os.path.join(OUT, "_manual_grab.md")
    lines = ["# Grab these %d by hand" % len(todo), "",
             "Automation couldn't get the PDF for these. Open the link in a NORMAL browser tab (on your",
             "institution's network you have legitimate access and pass any human-check as a human),",
             "download the PDF, and run `python watch_downloads.py <refs.txt>` -- it auto-files each into",
             "ref_pdfs/ by title. (No paywall circumvention -- you just do the click a human must do.)", ""]
    for r in todo:
        tag = {"ok_abstract": "abstract only, no PDF",
               "ok_fulltext": "full text only, no PDF"}.get(r.get("reason"), r.get("reason", ""))
        lines.append("## [%02d] %s  _(%s)_" % (r["n"], r["name"], tag))
        lines += ["- " + L for L in _grab_links(r.get("pmid"), r.get("doi"), r.get("host"))]
        lines.append("- **how:** " + _how(r.get("reason", "")))
        lines.append("")
    open(p, "w", encoding="utf-8").write("\n".join(lines))
    return p

def main():
    from playwright.sync_api import sync_playwright
    refs = load_refs()
    results = {n: {"n": n, "name": name, "pmid": pmid, "doi": doi, "host": "",
                   "outcome": "fail",
                   "reason": ("fail_no_identifier" if not pmid and not doi else ""),
                   "elapsed": "", "path": os.path.join(OUT, "%02d_%s.pdf" % (n, name))}
               for n, name, pmid, doi in refs}

    # PASS 0+0b: no-browser resolution IN PARALLEL (repo PDF -> OA full-text) --
    # These are independent I/O-bound network lookups per ref, so a thread pool turns
    # minutes of sequential waiting into seconds. ex.map preserves input order.
    print("=== Pass 0: repository PDF (parallel, no browser) ===")
    todo = []
    with ThreadPoolExecutor(max_workers=WORKERS) as ex:
        for ref, res in zip(refs, ex.map(resolve_offline, refs)):
            n, name = ref[0], ref[1]
            if not res:
                todo.append(ref)
                continue
            note = res.pop("_note", "")
            if res.get("reason") == "ok_have":
                res["reason"] = results[n]["reason"] or "ok_have"
            results[n].update(res)
            tag = {"ok_repo": "repo OK", "ok_fulltext": "full-text OK",
                   "ok_have": "already have", "fail_no_identifier": "no PMID/DOI"}.get(res["reason"], res["reason"])
            detail = res.get("host") or note
            mark = "==" if res["outcome"] == "ok" else "--"
            print("%s %-22s %s%s" % (mark, name, tag, (" (%s)" % detail) if detail else ""))

    # REPO_ONLY: stop after the no-browser repository pass (measurement / off-campus)
    if os.environ.get("REPO_ONLY"):
        print("\n[REPO_ONLY] skipping browser passes (%d refs unresolved)." % len(todo))
        for n, name, pmid, doi in todo:
            if results[n]["outcome"] != "ok":
                results[n]["reason"] = "fail_repo_miss"
        todo = []

    # Browser passes ---------------------------------------------------------
    use_cdp = CDP and cdp_alive(CDP_PORT)
    if CDP and not use_cdp:
        print(CDP_HELP % (CDP_PORT, CDP_PORT))
    if todo:
        tag = "cdp" if use_cdp else "launch"
        print("\n=== Pass 1: browser (%s) for %d refs ===" % (tag, len(todo)))
        prewarm_hosts(todo)
        try:
            run_pass(sync_playwright, todo, force_dl=False, results=results,
                     pass_tag=tag, cdp_port=(CDP_PORT if use_cdp else None))
        except Exception as e:
            # e.g. the user closed the CDP Chrome mid-run (TargetClosedError). Keep the
            # progress already recorded and still write the report instead of dying.
            print("!! browser pass ended early: %s" % (str(e).splitlines()[0][:120]))
    # final try: force Chrome to DOWNLOAD pdfs, for whatever the viewer swallowed
    missing = [r for r in todo if not valid_pdf(_path_of(r))]
    if missing:
        print("\n=== Pass 2: %d not captured -> forcing Chrome to download PDFs ===" % len(missing))
        try:
            run_pass(sync_playwright, missing, force_dl=True, results=results, pass_tag="force")
        except Exception as e:
            print("!! force pass ended early: %s" % (str(e).splitlines()[0][:120]))

    # PASS N: content fallback (ONLY after the PDF paths are exhausted) -------
    # A .txt isn't the reference PDF, but for a paywalled miss its full text / abstract
    # Results/Conclusions still lets you check the citation. Full text preferred.
    unresolved = [(n, name, pmid, doi) for n, name, pmid, doi in refs
                  if results[n]["outcome"] != "ok" and (pmid or doi)]
    if unresolved:
        print("\n=== Content fallback (full-text / abstract, parallel) for %d refs with no PDF ===" % len(unresolved))
        with ThreadPoolExecutor(max_workers=WORKERS) as ex:
            for ref, res in zip(unresolved, ex.map(resolve_content, unresolved)):
                if res:
                    note = res.pop("_note", "")
                    results[ref[0]].update(res)
                    tag = "full-text" if res["reason"] == "ok_fulltext" else "abstract"
                    print("~~ %-22s %s only (%s)" % (ref[1], tag, note))

    # validate + summarise (delete anything that doesn't truly open) ----------
    good = []
    for f in sorted(os.listdir(OUT)):
        if not f.endswith(".pdf"):
            continue
        fp = os.path.join(OUT, f)
        if valid_pdf(fp):
            good.append(f)
        else:
            os.remove(fp)
    # a PDF ref whose file failed to open is no longer 'ok'. Full-text refs are exempt
    # (their artifact is a .txt/.xml, not a PDF, so valid_pdf() must not judge them).
    PDF_REASONS = {"ok_have", "ok_repo", "ok_publisher", "ok_pmc_oa", "ok_force_dl"}
    for n, name, pmid, doi in refs:
        if results[n].get("reason") in PDF_REASONS and not valid_pdf(results[n]["path"]):
            results[n].update(outcome="fail", reason="fail_unknown")
    # identity check: did we get the RIGHT paper? (title match) --------------
    ok_refs = [(n, name, pmid, doi) for n, name, pmid, doi in refs
               if results[n]["outcome"] == "ok" and (pmid or doi)]
    def _verify(ref):
        n, name, pmid, doi = ref
        r = results[n]
        # Full-text/abstract were fetched by the EXACT PMID/DOI (idconv/Europe PMC), so
        # their identity is guaranteed by construction -- and their body text doesn't
        # contain the title, which would false-positive a title match. Trust them.
        if r.get("reason") in ("ok_fulltext", "ok_abstract"):
            return "id-based"
        # A PDF that passed valid_pdf() but won't decode in any Python engine: could be a
        # corrupt download OR a publisher encoding hostile to the libs but fine in Adobe
        # (Taylor & Francis does this consistently). Flag as tool-unreadable, don't assert
        # corruption -- identity can't be checked, so the human must open it.
        if r["path"].lower().endswith(".pdf") and not pdf_decodes(r["path"]):
            return "unreadable"
        exp = expected_title(pmid, doi)
        found = fetched_title_text(r["path"], r.get("reason", ""))
        m = title_match(exp, found)
        return "match" if m else ("mismatch" if m is False else "unchecked")
    if ok_refs:
        print("\n=== identity check (title match) ===")
        with ThreadPoolExecutor(max_workers=WORKERS) as ex:
            for ref, tm in zip(ok_refs, ex.map(_verify, ok_refs)):
                results[ref[0]]["title_match"] = tm
                if tm == "mismatch":
                    print("!! %-22s TITLE MISMATCH -- may be the WRONG paper; check manually" % ref[1])

    rpt = write_report(results)
    n_mis = sum(1 for r in results.values() if r.get("title_match") == "mismatch")
    n_ft = sum(1 for r in results.values() if r.get("reason") == "ok_fulltext")
    n_abs = sum(1 for r in results.values() if r.get("reason") == "ok_abstract")
    print("\n=== PDFs: %d/%d%s in %s ==="
          % (len(good), len(refs),
             ("  (no-PDF fallback: %d full-text, %d abstract)" % (n_ft, n_abs)) if (n_ft or n_abs) else "",
             OUT))
    # reason breakdown
    from collections import Counter
    br = Counter(results[n].get("reason") or "(none)" for n in results)
    print("Outcome breakdown: " + ", ".join("%s=%d" % (k, v) for k, v in sorted(br.items())))
    print("Report: %s" % rpt)
    if n_mis:
        mis = [results[n]["name"] for n in sorted(results) if results[n].get("title_match") == "mismatch"]
        print("!! TITLE MISMATCH (verify these are the right paper): " + ", ".join(mis))
    unread = [results[n]["name"] for n in sorted(results) if results[n].get("title_match") == "unreadable"]
    if unread:
        print("!! TOOL-UNREADABLE PDF (no Python engine can decode it; open it yourself to confirm "
              "-- often a valid T&F-style file, occasionally a bad download): " + ", ".join(unread))
    print("Identity: %d match, %d mismatch, %d unreadable, %d unchecked (of %d obtained)"
          % (sum(1 for r in results.values() if r.get("title_match") == "match"), n_mis, len(unread),
             sum(1 for r in results.values() if r.get("title_match") == "unchecked"),
             sum(1 for r in results.values() if r["outcome"] == "ok")))
    no_pdf = [results[n]["name"] for n in sorted(results)
              if results[n].get("reason") in ("ok_fulltext", "ok_abstract")]
    if no_pdf:
        print("No PDF file (got text/abstract only -- grab the PDF by hand if you need the file): "
              + ", ".join(no_pdf))
    still = [results[n]["name"] for n in sorted(results) if results[n]["outcome"] != "ok"]
    if still:
        print("Nothing found (books / non-PubMed / bad id): " + ", ".join(still))
    manual = write_manual_worksheet(results)
    if manual:
        print("-> WHERE TO CLICK for everything without a PDF: %s" % manual)
        # Hand the user their OWN window with those pages already loaded -- separate from the
        # window Playwright drives, but on the same warmed profile.
        # Not under REPO_ONLY: that flag means "no browser at all" (off-campus measurement),
        # so popping one open would contradict what was asked for.
        if not os.environ.get("REPO_ONLY"):
            print("\n=== opening a SEPARATE window for you (same profile, so it stays warmed) ===")
            n_open = open_human_window(results)
        else:
            n_open = 0
        if n_open:
            print("   -> %d page(s) loaded in a window that is yours to work in.\n"
                  "      Click each publisher's PDF/Download button at your own pace; Chrome is set\n"
                  "      to SAVE (not preview) and watch_downloads.py files each one by title.\n"
                  "      Elsevier/Wiley/OUP refuse automation but serve a human normally -- that is\n"
                  "      why this last step is manual by design, not a limitation to fight." % n_open)

if __name__ == "__main__":
    preflight()
    main()
