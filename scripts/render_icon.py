"""Render the plugin icon and the README banners to PNG.

.claude-plugin/icon.svg -> icon.png (1024 px), docs/banner.svg -> banner.png
(1280 x 400) and docs/social.svg -> social.png (1280 x 640, the GitHub social
preview), and docs/pipeline.svg -> pipeline.png (1280 x 330), the README's
pipeline diagram. The banners set text in Avenir Next and Menlo, which macOS ships.

uv run --no-project --with resvg-py python scripts/render_icon.py
"""

from pathlib import Path

import resvg_py

ROOT = Path(__file__).resolve().parent.parent
FONTS = ["/System/Library/Fonts"]
TARGETS = [
    (ROOT / ".claude-plugin" / "icon.svg", 1024, 1024),
    (ROOT / "docs" / "banner.svg", 1280, 400),
    (ROOT / "docs" / "social.svg", 1280, 640),
    (ROOT / "docs" / "pipeline.svg", 1280, 330),
]

for svg, width, height in TARGETS:
    png = resvg_py.svg_to_bytes(
        svg_path=str(svg), width=width, height=height, font_dirs=FONTS
    )
    out = svg.with_suffix(".png")
    out.write_bytes(bytes(png))
    print(f"wrote {out}")
