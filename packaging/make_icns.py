#!/usr/bin/env python3
"""Generate packaging/icon.icns (macOS app icon) matching brand.svg."""
from pathlib import Path

from make_icon import render_icon

OUT = Path(__file__).resolve().parent / "icon.icns"


def main() -> None:
    sizes = [16, 32, 64, 128, 256, 512, 1024]
    imgs = [render_icon(s) for s in sizes]
    imgs[0].save(OUT, format="ICNS", append_images=imgs[1:])
    print(f"Generated {OUT}")


if __name__ == "__main__":
    main()
