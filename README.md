# ref-pdf-downloader

Fetch the PDFs for a paper's reference list, then check that each source actually says what you
cited it for.

Built for the ordinary situation where a researcher has 40 references, legitimate journal access
through their institution, and no wish to spend an afternoon clicking.

## What it does

1. **Finds free copies without a browser.** Queries OpenAlex, Unpaywall, Semantic Scholar,
   Crossref and Europe PMC in parallel. Open-access papers and institutional-repository copies
   (Pure, IRIS, university handles) usually resolve in seconds. In practice this pass alone
   handles a large share of a typical reference list.
2. **Uses your own browser for the rest.** Attaches to a Chrome you are already signed into, so
   publisher access works exactly as it does when you browse normally.
3. **Hands the remainder to you.** Some publishers refuse automated clients no matter what. The
   tool stops trying, opens those article pages in a **separate window for you**, and files
   whatever you download.
4. **Checks identity.** Every fetched file's title is compared against the authoritative record,
   so a wrong-article download is flagged rather than silently filed as reference 12.
5. **Checks the citation, not just the file.** `verify_citations.py` pairs each in-text citation
   with that source's actual Results/Conclusions, so you can judge SUPPORTS / PARTIAL /
   CONTRADICTS. A downloaded PDF nobody reads has bought nothing.

## What it does not do

**This is not a paywall bypass.** It routes only through open-access hosts, institutional
repositories, publisher sites, and your own authenticated browser session. There is no
shadow-library lookup and none will be added.

The handoff in step 3 is **the design, not a limitation**. Some publishers challenge automated
clients repeatedly while serving a human immediately. Fighting that from automation wastes time
and, worse, tends to loop a person through the same check again and again. So the tool bails on
sight, and gives you the pages instead — one click each, in a window that is yours.

You need your own legitimate access. The tool does not create access you do not have.

## Requirements

- Python 3.9+, `pip install playwright && playwright install chromium`
- Google Chrome (for the browser passes)
- Journal access that works in your browser — typically IP-based on campus or via VPN

## Setup

macOS/Linux (bash/zsh):
```bash
export UNPAYWALL_EMAIL=you@university.edu
```

Windows (PowerShell — the default terminal in Windows Terminal/VS Code):
```powershell
$env:UNPAYWALL_EMAIL = "you@university.edu"
```

Windows (cmd.exe):
```
set UNPAYWALL_EMAIL=you@university.edu
```

Unpaywall and OpenAlex ask for a contact address so they can reach you if a script misbehaves.
There is no default; the tool exits until you set your own. The env var only lasts for that
terminal session — set it again next time, or add it to your shell profile / Windows user
environment variables if you don't want to repeat it.

## Use

Write a `refs.txt` — one PubMed ID or DOI per line, with an optional name for the filename:

```
25910392                            | HoltLunstad2015
10.1016/j.envres.2017.06.028        | Markevych2017
10.1177/0164027504268574            | Hughes2004
```

Then (same command on bash, PowerShell, or cmd.exe — this part isn't shell-specific):

```bash
python ref.py refs.txt
```

That brings up a dedicated Chrome, downloads everything it can, opens the stragglers in a
separate window for you, and files each PDF you save. PDFs land in `ref_pdfs/`, with a
`_run_report.csv` giving the outcome and reason for every reference.

### The other tools

| Command | Purpose |
|---|---|
| `python check_dois.py <file>` | Flags references whose DOI/PMID points at a *different* paper than the citation describes. Exits non-zero, so it works as a submission gate. |
| `python verify_citations.py <manuscript.md> <refs_dir>` | Builds a worksheet pairing each in-text citation with that source's Results/Conclusions. |
| `python watch_downloads.py <refs.txt>` | Watches your Downloads folder and files PDFs by title match. Run on its own if you are grabbing papers by hand. |

## How the browser passes work

A dedicated Chrome profile (`launch_cdp_chrome.py`) does two things that are easy to get wrong:

- **A separate `--user-data-dir`.** Chrome ≥136 ignores `--remote-debugging-port` on the default
  profile, so the port silently never opens.
- **PDFs set to download, not preview.** Otherwise Chrome shows the PDF inline, no download event
  fires, and a file you could have saved by hand is missed.

The profile persists, so publisher sessions stay warm between runs.

Three separate things can swallow the click that finally saves a PDF: the cookie-consent banner
(page content — the tool clicks it), Chrome's "Translate this page?" bubble and its "Restore
pages?" bubble (both browser UI, invisible to automation — both disabled via profile
preferences). All three land on top of the page, which is where publishers put the download
button.

## Using this with an AI coding agent (Claude Code, Cursor, etc.)

There's nothing special to install — every command above is a plain CLI call, so an agent that
can run shell commands can drive this directly. A typical way to use it:

1. Point the agent at this repo (or clone it into your project) and ask it to build `refs.txt`
   from your manuscript's reference list.
2. Ask it to set `UNPAYWALL_EMAIL` (see Setup above — PowerShell and cmd.exe need different
   syntax from bash, an agent running on Windows should already know which one it's in) and run
   `python ref.py refs.txt`.
3. When the console output or `_run_report.csv` shows references still missing, ask the agent to
   check `_manual_grab.md` and tell you what to click — the human-check step described above
   genuinely needs a person; no agent can do that part.

If your agent supports reusable skill/prompt files (Claude Code's Skills, for example), you can
turn this README into one directly — the "What it does" section near the top is close to a
ready-made system prompt, and the "The other tools" table is the tool inventory.

## Known limits

- Windows-first. Chrome discovery and the profile-restart helper use Windows paths; the rest is
  portable but untested elsewhere.
- Some old publisher PDFs cannot be parsed by any Python engine. These are flagged `unreadable`
  rather than silently accepted — the file is usually fine, just opaque to the identity check.
- `check_dois.py` catches a wrong identifier in your source list. The downloader's own identity
  check cannot: if the ID is wrong, the expected title and the fetched paper share that same
  wrong ID. Run both.

## Licence

MIT — see [LICENSE](LICENSE).
