"""Build thesis Figure 3.1 from the bench photograph and the annotation overlay.

Steps: open the upright photo (HEIC or any Pillow format) -> blur regions that
carry potentially legible identifiers -> add the key band -> composite the
overlay from fig3_1_overlay.py. Writes <out>.png and <out>.jpg at the
photo's full width.

The output is a new image with no EXIF. The source HEIC carries GPS
coordinates and must not be committed or published.

Usage: python3 fig3_1_build.py IMG_0477.HEIC fig3_1_overlay.svg "Figure 3.1.png"
Needs cairosvg and pillow-heif (figure tooling only, not part of the frozen
thesis-env -- see README.md in this directory).
"""
import io
import sys

import cairosvg
import pillow_heif
from PIL import Image, ImageFilter

pillow_heif.register_heif_opener()

photo, overlay_svg, out = sys.argv[1], sys.argv[2], sys.argv[3]

im = Image.open(photo).convert("RGB")
K = im.width / 1280  # overlay and blur boxes are in the 1280 x 960 frame
assert abs(im.height / K - 960) < 1, im.size

# Potentially legible serials / IDs (x0, y0, x1, y1), upright 1280 x 960 frame
BLUR = [
    (210, 736, 246, 762),   # board 3 flag sticker
    (216, 793, 260, 837),   # board 3 module label
    (218, 836, 257, 857),   # board 3 lower label
    (306, 724, 340, 748),   # board 4 flag sticker
    (308, 793, 354, 837),   # board 4 module label
    (356, 810, 412, 847),   # board 4 white sticker
    (310, 836, 350, 857),   # board 4 lower label
    (1098, 298, 1172, 347), # G1 concentrator card label
    (194, 254, 266, 344),   # G2 HAT module labels
    (680, 773, 718, 810),   # board 7 NUCLEO EUI sticker (00:80:E1 OUI)
    (825, 773, 863, 810),   # board 8 NUCLEO EUI sticker (00:80:E1 OUI)
]
for b in BLUR:
    b = tuple(round(v * K) for v in b)
    region = im.crop(b).filter(ImageFilter.GaussianBlur(6 * K)).filter(ImageFilter.GaussianBlur(6 * K))
    im.paste(region, b[:2])

W, H = im.width, round(1110 * K)
canvas = Image.new("RGB", (W, H), (17, 17, 17))
canvas.paste(im, (0, 0))
ov = Image.open(io.BytesIO(cairosvg.svg2png(url=overlay_svg, output_width=W, output_height=H))).convert("RGBA")
final = Image.alpha_composite(canvas.convert("RGBA"), ov).convert("RGB")
final.save(out, dpi=(600, 600))
final.save(out.rsplit(".", 1)[0] + ".jpg", quality=92, dpi=(600, 600))
print("written", final.size)
