"""Emit the annotation overlay for thesis Figure 3.1 (testbed bench photograph).

Writes fig3_1_overlay.svg: a transparent 1280 x 1110 layer for the upright
bench photograph (1280 x 960 frame) plus a 150 px key band below it.
Box and marker coordinates are in that frame; fig3_1_build.py scales them to
the full-resolution photo.

Board roles were confirmed by the 2026-10-20 USB unplug test, not by
position (vault: Lab State Index, section 2026-10-20; DEC-077). The RAK and
LILYGO pairs are reversed against naive left-to-right order, and the blue ST
boards are the B-L072Z nodes, the white ones the NUCLEO-WL55JC1s.

Usage: python3 fig3_1_overlay.py [out.svg]
"""
import sys

OUT = sys.argv[1] if len(sys.argv) > 1 else "fig3_1_overlay.svg"
W, PH, BAND = 1280, 960, 150
H = PH + BAND
FONT = "Arial, Helvetica, sans-serif"

ROLES = {  # Okabe-Ito palette; spare/none/excluded also differ by dash pattern (greyscale-safe)
    "on":    ("#0072B2", "", "Benign, ADR enabled"),
    "off":   ("#009E73", "", "Benign, ADR disabled"),
    "atk":   ("#D55E00", "", "Attack node (Mechanism B)"),
    "exc":   ("#9A9A9A", "10 6", "Transmitting, excluded from dataset"),
    "none":  ("#FFFFFF", "4 5", "Present, not provisioned (no data)"),
    "gw":    ("#CC79A7", "", "Gateway, received all data"),
    "spare": ("#CC79A7", "4 5", "Spare gateway, forwarder disabled (no data)"),
}

# label, role, box (x, y, w, h), marker (cx, cy) -- Table 3.2 in Methodology 3.2.2
MARK_Y = PH + 30
ITEMS = [
    ("1",  "on",    (4,    696, 102, 186), (52,   MARK_Y)),  # HELTEC-V3-Node1
    ("2",  "off",   (100,  700, 104, 192), (155,  MARK_Y)),  # HELTEC-V3-Node2
    ("3",  "exc",   (202,  730, 86,  172), (245,  MARK_Y)),  # RAK4631-Node3
    ("4",  "on",    (292,  726, 86,  172), (335,  MARK_Y)),  # RAK4631-Node2
    ("5",  "on",    (480,  700, 84,  134), (520,  MARK_Y)),  # LILYGO-T3v16-Node2
    ("6",  "off",   (570,  756, 76,  152), (608,  MARK_Y)),  # LILYGO-T3v16-Node1
    ("7",  "none",  (652,  748, 150, 144), (727,  MARK_Y)),  # NUCLEO-WL55JC1
    ("8",  "none",  (802,  748, 150, 144), (877,  MARK_Y)),  # NUCLEO-WL55JC1
    ("9",  "off",   (962,  716, 156, 216), (1040, MARK_Y)),  # STM32-BL072Z-Node1 (control)
    ("10", "atk",   (1120, 716, 156, 216), (1198, MARK_Y)),  # STM32-BL072Z-Node2 (attack)
    ("11", "exc",   (610,  278, 146, 182), (683,  492)),     # T1000A-Node1
    ("G1", "gw",    (1042, 158, 214, 256), (1128, 448)),     # RAK5146 gateway (live)
    ("G2", "spare", (168,  162, 184, 238), (318,  432)),     # LR1302 gateway (spare)
]
HUBS = [("USB hub A — boards 1–4", 386, 282),
        ("USB hub B — boards 5–10", 746, 288)]
R = 19


def da(d):
    return f' stroke-dasharray="{d}"' if d else ""


def overlay():
    o = [f'<rect x="0" y="{PH}" width="{W}" height="{BAND}" fill="#111111"/>']
    for lab, role, (x, y, w, h), (mx, my) in ITEMS:
        c, d, _ = ROLES[role]
        o.append(f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="8" fill="none" '
                 f'stroke="#000" stroke-opacity="0.55" stroke-width="7"{da(d)}/>')
        o.append(f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="8" fill="none" '
                 f'stroke="{c}" stroke-width="4"{da(d)}/>')
        if my - R > y + h:  # leader from box bottom to marker
            o.append(f'<line x1="{mx}" y1="{y + h}" x2="{mx}" y2="{my - R}" stroke="{c}" stroke-width="3"/>')
        fill, txt = (c, "#FFFFFF") if role not in ("none", "spare") else ("#FFFFFF", "#111111")
        o.append(f'<circle cx="{mx}" cy="{my}" r="{R}" fill="{fill}" stroke="#111" stroke-width="2.5"/>')
        o.append(f'<text x="{mx}" y="{my + 7}" text-anchor="middle" font-family="{FONT}" '
                 f'font-size="{19 if len(lab) < 2 else 16}" font-weight="bold" fill="{txt}">{lab}</text>')
    for t, x, y in HUBS:
        o.append(f'<rect x="{x}" y="{y - 20}" width="{len(t) * 9.2 + 18:.0f}" height="28" rx="5" '
                 f'fill="#111" fill-opacity="0.82" stroke="#FFF" stroke-width="1.5"/>')
        o.append(f'<text x="{x + 9}" y="{y}" font-family="{FONT}" font-size="16" fill="#FFF">{t}</text>')
    # key band: two rows of role swatches
    rows = [list(ROLES)[:4], list(ROLES)[4:]]
    for r, keys in enumerate(rows):
        y = PH + 84 + 36 * r
        x = 24
        for k in keys:
            c, d, label = ROLES[k]
            o.append(f'<rect x="{x}" y="{y - 13}" width="30" height="18" rx="3" fill="none" '
                     f'stroke="{c}" stroke-width="4"{da(d)}/>')
            o.append(f'<text x="{x + 40}" y="{y + 2}" font-family="{FONT}" font-size="15" fill="#FFF">{label}</text>')
            x += 40 + int(len(label) * 7.6) + 34
    return "\n".join(o)


svg = (f'<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{H}" viewBox="0 0 {W} {H}">\n'
       f'{overlay()}\n</svg>\n')
with open(OUT, "w", encoding="utf-8") as f:
    f.write(svg)
print("written", OUT)
