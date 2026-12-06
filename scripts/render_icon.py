"""Render the plugin icon, .claude-plugin/icon.svg, to icon.png (1024 px).

uv run --no-project --with resvg-py python scripts/render_icon.py
"""

from pathlib import Path

import resvg_py

HERE = Path(__file__).resolve().parent.parent / ".claude-plugin"

png = resvg_py.svg_to_bytes(svg_path=str(HERE / "icon.svg"), width=1024, height=1024)
(HERE / "icon.png").write_bytes(bytes(png))
print(f"wrote {HERE / 'icon.png'}")
