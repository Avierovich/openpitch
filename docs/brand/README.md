# Brand

The OpenPitch mark is a blue verification tick on a near-black tile. The tick stands
for the one thing OpenPitch guarantees: every number carries its source. The wordmark
is set in Space Grotesk; Fraunces is the editorial face for press and decks.

## Files

- `openpitch-icon.svg` is the canonical mark. Render PNGs from it rather than editing a PNG.
- `openpitch-icon-{32,180,400,512}.png` are favicon and app-icon sizes (512 for stores, 180 for Apple touch, 32 for the browser tab, 400 for the Cline Marketplace).
- `social-preview.png` is the 1280x640 repo social card.
- `logo-options/` holds the earlier exploration and is kept for history, not for use.

## Colours

- Ink `#0B0D12` (tile and dark backgrounds)
- Signal blue `#2F6BFF` (the tick and the one accent)
- Paper `#F7F7F4`, grey `#9AA0A8`

## Regenerating

PNG sizes from the SVG:

```bash
qlmanage -t -s 1024 -o . openpitch-icon.svg
for s in 512 400 180 32; do magick openpitch-icon.svg.png -resize ${s}x${s} openpitch-icon-${s}.png; done
```

The social card embeds the font so it renders the same everywhere; rebuild it with headless
Chrome against an SVG that has Space Grotesk base64-embedded in an `@font-face` rule.
