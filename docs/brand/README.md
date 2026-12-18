# Brand

OpenPitch reads as an editorial research desk, not a SaaS dashboard. The mark is an
"O." monogram: a cream Fraunces serif O with a blue full stop on a near-black tile. The
blue period is the one accent, a quiet nod to a sourced, finished fact. The wordmark is
set in Fraunces as "OpenPitch." with the same blue period.

## Files

- `openpitch-icon.svg` is the canonical mark. The Fraunces O is outlined to a path, so it
  renders without the font installed; render PNGs from it rather than editing a PNG.
- `openpitch-icon-{32,180,400,512}.png` are favicon and app-icon sizes (512 for stores, 180
  for Apple touch, 32 for the browser tab, 400 for the Cline Marketplace).
- `social-preview.png` is the 1280x640 repo social card (Fraunces wordmark).
- `logo-options/` holds the earlier exploration and is kept for history, not for use.

## Colours

- Ink `#15130F` (tile and dark backgrounds)
- Signal blue `#2F6BFF` (the period and the one accent)
- Cream `#F6F1E7`, paper `#F3EFE7`, grey `#5C5648` / `#8A8372`

## Type

Fraunces (variable, high optical size) is the brand face, for the wordmark and editorial
settings. Download it from Google Fonts.

## Regenerating

The icon's O is a Fraunces glyph outlined with `fonttools` (instantiate the variable font at
`wght 560, opsz 144, SOFT 0, WONK 0`, then extract the "O" outline with `SVGPathPen`), set in
cream on the ink tile with a blue circle for the period. PNG sizes from that SVG:

```bash
qlmanage -t -s 1024 -o . openpitch-icon.svg
for s in 512 400 180 32; do magick openpitch-icon.svg.png -resize ${s}x${s} openpitch-icon-${s}.png; done
```

The social card embeds Fraunces as base64 in an `@font-face` rule so it renders the same
everywhere; rebuild it by rendering that SVG with headless Chrome at 1280x640.
