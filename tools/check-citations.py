#!/usr/bin/env python3
"""Citation gate for thesis drafts (T-0067). Companion to tools/check-secrets.sh.

    tools/check-citations.py --refs REFLIST [--refs REFLIST ...] DRAFT [DRAFT ...]

REFLIST and DRAFT may be .md, .txt or .docx. Exit 0 = clean, 1 = something to fix.

Two checks:

1. QUARANTINE (fail). The 'Phase 2- Comprehensive Audit and Technical Evaluation' note
   stamped "Verified" on figures and sources that trace to no real work (Bibliography,
   "Quarantined -- never cite"). Any of them in a draft fails. Only the UNTRACEABLE
   material is listed: that note also names real papers (Zahoor 2025, Asulba 2024,
   Senol 2024, Hou 2021, Ingham 2020, ...), which are on the reference list and are
   checked like any other citation. A figure attributed to a real paper still needs
   verifying from full text -- this gate cannot do that.

2. AUTHOR-YEAR (fail). Every narrative or parenthetical author-year citation must match
   a reference-list entry that contains BOTH the surname and the year.

A line may opt out with a trailing  <!-- cite-ok: reason -->  (reason required), for
text that quotes a quarantined source in order to say it is quarantined.

NOT checked: bare numeric claims with no citation. On results chapters every number
comes from the run record, and a pattern gate over all numbers cries wolf.
"""
import argparse, io, re, sys, zipfile

QUARANTINE = [
    (r"Mordor\s+Intelligence|\bMordor\b", "Mordor Intelligence (market size)"),
    (r"SecurityMetrics", "SecurityMetrics (per-incident cost)"),
    (r"Water\s+Security\s+Board", "Water Security Board"),
    (r"AgTech\s+Analytics", "AgTech Analytics"),
    (r"FDA\s+Medical\s+Device\s+Reports?", "FDA Medical Device Reports (14 fatalities)"),
    (r"Maritime\s+Security\s+Agency|Port\s+of\s+Rotterdam", "Maritime Security Agency / Rotterdam"),
    (r"Mikhailov\s+et\s+al\.?,?\s*\(?2024", "Mikhailov et al. 2024 (not Mikhaylov 2019)"),
    (r"Wilson\s+(and|&)\s+Thompson", "Wilson & Thompson 2024 (quantum)"),
    (r"Kumar\s+et\s+al\.?,?\s*\(?2023", "Kumar et al. 2023 (ADR capacity)"),
    (r"Garcia\s+et\s+al\.?,?\s*\(?2023", "Garcia et al. 2023"),
    (r"Anderson\s+(and|&)\s+Mitchell", "Anderson & Mitchell 2024"),
    (r"Martinez\s+(and|&)\s+Lopez", "Martinez & Lopez 2023"),
    (r"Thompson\s+et\s+al\.?,?\s*\(?2024", "Thompson et al. 2024"),
    (r"Hassan\s+(and|&)\s+Kumar", "Hassan & Kumar 2024"),
    (r"Park\s+et\s+al\.?,?\s*\(?2023", "Park et al. 2023"),
    (r"Rodriguez\s+et\s+al\.?,?\s*\(?2024", "Rodriguez et al. 2024 (96.8% zero-day)"),
    (r"\$?\s?65\.3\s*(billion|bn|B\b)", "$65.3B LPWAN market"),
    (r"34\.9\s*%", "34.9% CAGR"),
    (r"225\s*million\s+(connected\s+)?devices", "225M devices"),
    (r"\$\s?142,?000|\$142\s?k", "$142k per incident"),
    (r"23\s*%\s+of\s+production", "23% of production deployments"),
    (r"4\.7\s+attacks", "4.7 attacks/day"),
    (r"890,?000\s+residents", "890,000 residents"),
    (r"1\.2\s+million\s+sensors|\$\s?106\.8", "1.2M sensors / $106.8M"),
    (r"14\s+preventable", "14 preventable fatalities"),
    (r"42,?000\s+sensors|890\s+shipments|\$\s?234\s+million", "Rotterdam 42k sensors / 890 shipments / $234M"),
    (r"2,?048[- ]qubit|AES(-128)?\s+by\s+2030", "2048-qubit / AES by 2030"),
    (r"94\s*%\s+packet\s+loss", "94% packet loss @ 10 mW"),
    (r"8\s+years\s+to\s+22\s+months", "8 years -> 22 months"),
    (r"78\s*%\s+(reduction\s+in\s+)?(network\s+)?capacity", "78% capacity reduction"),
    (r"96\.8\s*%", "96.8% zero-day accuracy"),
    (r"\$\s?12\s?k\s+(per|/)\s*site|\$12,000\s+per\s+site", "$12k/site gateway upgrade"),
    (r"743\s*MB|3\.2\s*W\b.*autoencoder|autoencoder.*3\.2\s*W\b", "743 MB / 3.2 W autoencoder"),
    (r"\$\s?340\b|100\s*Wh\b|50\s*W\s+(solar\s+)?panel", "solar panel / $340"),
    (r"76\s*%\s+success", "76% downgrade success"),
    (r"73\s*%\s+of\s+(papers|studies)", "73% of papers use clean data"),
]
QRX = [(re.compile(p, re.I), label) for p, label in QUARANTINE]

NAME = r"[A-Z][A-Za-zÀ-ſ'\-]+"
YEAR = r"(?:19|20)\d{2}[a-z]?"
NARRATIVE = re.compile(r"\b(%s)(?:\s+et\s+al\.?|\s+(?:and|&)\s+%s)?,?\s+\((%s)" % (NAME, NAME, YEAR))
PAREN = re.compile(r"\(([^()]*?\b%s[^()]*)\)" % YEAR)
PAREN_ITEM = re.compile(r"(%s)(?:\s+et\s+al\.?|\s+(?:and|&)\s+%s)?,\s*(%s)" % (NAME, NAME, YEAR))
NOT_AUTHORS = {"Run", "Phase", "Table", "Figure", "Section", "Chapter", "Appendix", "DEC", "OPEN",
               "January", "February", "March", "April", "May", "June", "July", "August",
               "September", "October", "November", "December", "Note", "See", "Since", "In", "The"}
OPT_OUT = re.compile(r"<!--\s*cite-ok:\s*\S.*?-->")


def read(p):
    if p.lower().endswith(".docx"):
        with zipfile.ZipFile(p) as z:
            x = z.read("word/document.xml").decode("utf-8", "ignore")
        return re.sub(r"<[^>]+>", "", re.sub(r"</w:p>", "\n", x))
    return io.open(p, encoding="utf-8", errors="ignore").read()


def ref_entries(paths):
    out = []
    for p in paths:
        t = read(p)
        out.extend(e.strip() for e in re.split(r"\n\s*\n|\n(?=[A-Z][^\n]{0,80}\(\d{4})", t) if e.strip())
    return out


def matched(surname, year, entries):
    y = year[:4]
    return any(surname in e and y in e for e in entries)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--refs", action="append", required=True)
    ap.add_argument("drafts", nargs="+")
    a = ap.parse_args()
    entries = ref_entries(a.refs)
    print("reference list: %d entries from %d file(s)" % (len(entries), len(a.refs)))
    fail = 0
    for d in a.drafts:
        text = read(d)
        infence = False
        q, u, n = [], [], 0
        for i, line in enumerate(text.splitlines(), 1):
            if line.strip().startswith("```"):
                infence = not infence
                continue
            if infence or OPT_OUT.search(line):
                continue
            for rx, label in QRX:
                if rx.search(line):
                    q.append((i, label, line.strip()[:140]))
            cites = [(m.group(1), m.group(2)) for m in NARRATIVE.finditer(line)]
            for pm in PAREN.finditer(line):
                cites += [(m.group(1), m.group(2)) for m in PAREN_ITEM.finditer(pm.group(1))]
            for s, y in cites:
                if s in NOT_AUTHORS:
                    continue
                n += 1
                if not matched(s, y, entries):
                    u.append((i, "%s %s" % (s, y), line.strip()[:140]))
        status = "FAIL" if (q or u) else "ok"
        print("%-4s  %s  (%d citations checked)" % (status, d, n))
        for i, label, t in q:
            print("        QUARANTINED  line %d  %s\n                     %s" % (i, label, t))
        for i, c, t in u:
            print("        NO REF MATCH line %d  %s\n                     %s" % (i, c, t))
        fail |= bool(q or u)
    sys.exit(1 if fail else 0)


if __name__ == "__main__":
    main()
