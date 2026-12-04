"""临时工具：把指定区域放大截图，用来看清谱面细节。

用法: python tools/crop.py <pdf> <页码> <x0,y0,x1,y1> <输出名> [zoom]
"""
from __future__ import annotations

import sys
from pathlib import Path

import pymupdf


def main(argv: list[str]) -> int:
    path, pno, box, out = argv[0], int(argv[1]), argv[2], argv[3]
    zoom = float(argv[4]) if len(argv) > 4 else 4.0
    x0, y0, x1, y1 = (float(v) for v in box.split(","))
    doc = pymupdf.open(path)
    page = doc[pno - 1]
    pix = page.get_pixmap(
        matrix=pymupdf.Matrix(zoom, zoom),
        clip=pymupdf.Rect(x0, y0, x1, y1),
    )
    out_path = Path(out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    pix.save(str(out_path))
    print(f"{out_path}  {pix.width}x{pix.height}")
    doc.close()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
