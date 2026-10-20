# Figure tooling

Scripts that build thesis figures from photographs. They are **not** part of the
frozen `thesis-env` (`DEC-015`) and touch no dataset or pipeline code.

## Figure 3.1 — testbed bench photograph (`DEC-077`)

```bash
python3 fig3_1_overlay.py                    # -> fig3_1_overlay.svg
python3 fig3_1_build.py IMG_0477.HEIC fig3_1_overlay.svg "Figure 3.1.png"
```

- **Extra packages:** `cairosvg` and `pillow-heif`, in a throwaway venv, not
  `thesis-env`.
- **Source photo:** `IMG_0477.HEIC`, 2026-10-20 10:33 CDT, 4032 × 3024, upright.
  It carries **GPS coordinates** in its EXIF, so **never commit it**. The built
  figure is a fresh image with no metadata.
- **Board roles** in the overlay were confirmed by the 2026-10-20 USB unplug test
  (vault: *Lab State Index* § 2026-10-20), not inferred from position.
- **Blur boxes** cover every potentially legible identifier found at full
  resolution: board labels, the G1 concentrator card label, the G2 HAT labels,
  and the NUCLEO EUI stickers.
- **Expected output** from the source above: `Figure 3.1.png`, 4032 × 3496,
  sha256 `a3f17db866357c2ee4ce0f1feb72bf60b0e86ec34efd5e2bd234a5999a73fba0`.
  That is the export recorded in the vault's *Chapter Status*.
