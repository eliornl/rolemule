# Extension Icons

This folder contains the PNG icons required by the Chrome extension manifest:

- `icon16.png` (16×16 px) — toolbar / favicon-style face mark
- `icon48.png` (48×48 px)
- `icon128.png` (128×128 px)
- `brand-icon.png` — full mule + pack mark for the popup header (same as the app navbar)

## Generating Icons

### Recommended — Python script (requires Pillow):

```bash
cd extension/icons
pip install Pillow
python generate_icons.py
```

Builds a thicker master for the navbar, plus size-aware favicons and `icon16` / `icon48` / `icon128`. Thin line-art is hard to read at 16–36px — the script dilates strokes from `docs/rolemule-icon.original.png`.

## Icon Design Guidelines

- Primary gradient: `#00d4ff` → `#7c3aed` (cyan to purple)
- Simple, recognizable at 16×16

