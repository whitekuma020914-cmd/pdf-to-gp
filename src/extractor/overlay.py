"""把抽取结果画回原 PDF 页上，用来肉眼验收每一步有没有跑偏。

这张图不只是"好看"：它就是复核界面的原型。
左边的原图和右边的谱面要能互相对上，靠的正是每个音符身上的 bbox。
"""
from __future__ import annotations

from pathlib import Path

import pymupdf

from scoreir.model import Score
from .layout import analyse

GREEN = (0.10, 0.60, 0.30)
AMBER = (0.85, 0.55, 0.00)
RED = (0.85, 0.10, 0.10)
BLUE = (0.15, 0.45, 0.85)
GREY = (0.55, 0.55, 0.55)
ORANGE = (0.90, 0.45, 0.10)
MAGENTA = (0.75, 0.15, 0.55)


def _conf_color(c: float) -> tuple[float, float, float]:
    if c >= 0.85:
        return GREEN
    if c >= 0.6:
        return AMBER
    return RED


def render(pdf_path: str | Path, score: Score, out_png: str | Path, zoom: float = 2.6) -> Path:
    doc = pymupdf.open(str(pdf_path))
    out = Path(out_png)
    out.parent.mkdir(parents=True, exist_ok=True)

    for page_no, page in enumerate(doc, start=1):
        geos, skipped = analyse(page, page_no)
        # 被判成五线谱而跳过的线组画灰框：让"为什么这页少了内容"一眼可见，
        # 而不是靠翻 issues 才知道。
        for st, why in skipped:
            page.draw_rect(
                pymupdf.Rect(st.x0, st.y_top - 2, st.x1, st.y_bottom + 2),
                color=GREY,
                width=0.6,
                dashes="[1 3] 0",
            )
            page.insert_text(
                (st.x0 + 3, st.y_top - 4),
                f"skipped: {why}",
                fontsize=4.5,
                color=GREY,
            )
        for g in geos:
            st = g.staff
            page.draw_rect(
                pymupdf.Rect(st.x0, st.y_top - 2, st.x1, st.y_bottom + 2),
                color=BLUE,
                width=0.7,
                dashes="[2 2] 0",
            )
            for x in g.barlines:
                page.draw_line((x, st.y_top - 3), (x, st.y_bottom + 3), color=BLUE, width=1.0)
            for s in g.stems:
                page.draw_line((s.x0, s.y0), (s.x1, s.y1), color=ORANGE, width=0.9)
            for b in g.beams:
                page.draw_line((b.x0, b.y0), (b.x1, b.y1), color=(0.55, 0.25, 0.75), width=1.4)

    track = score.tracks[0] if score.tracks else None
    for page_no, page in enumerate(doc, start=1):
        if track is None:
            break
        for m in track.measures:
            if not m.bbox:
                continue
            page.insert_text(
                (m.bbox[0] + 2, m.bbox[1] - 5),
                f"m{m.index}",
                fontsize=5.5,
                color=GREY,
                fontname="helv",
            )
            page.draw_rect(pymupdf.Rect(*m.bbox), color=(0.85, 0.85, 0.85), width=0.4)
            for b in m.beats:
                for n in b.notes:
                    if not n.bbox or n.page != page_no:
                        continue
                    r = pymupdf.Rect(*n.bbox)
                    r = pymupdf.Rect(r.x0 - 1.2, r.y0 - 1.2, r.x1 + 1.2, r.y1 + 1.2)
                    page.draw_rect(r, color=_conf_color(n.confidence), width=0.9)
                    label = f"{n.string}/{'x' if n.fret is None else n.fret}"
                    page.insert_text(
                        (r.x0, r.y0 - 1.6),
                        label,
                        fontsize=4.6,
                        color=_conf_color(n.confidence),
                        fontname="helv",
                    )
                # 休止符也标出来：字形和矩形用不同颜色，一眼能看出走的是哪条识别路径
                rest = b.rest
                if rest is None or not rest.bbox or rest.page != page_no:
                    continue
                rr = pymupdf.Rect(*rest.bbox)
                color = BLUE if rest.source == "glyph" else MAGENTA
                rr = pymupdf.Rect(rr.x0 - 1.4, rr.y0 - 1.4, rr.x1 + 1.4, rr.y1 + 1.4)
                page.draw_rect(rr, color=color, width=0.9)
                page.insert_text(
                    (rr.x0, rr.y0 - 1.6),
                    f"R{rest.ticks // 480}",
                    fontsize=4.6,
                    color=color,
                    fontname="helv",
                )

    zoom_mat = pymupdf.Matrix(zoom, zoom)
    pages = []
    for page in doc:
        pix = page.get_pixmap(matrix=zoom_mat, alpha=False)
        pages.append(pix)
    if len(pages) == 1:
        pages[0].save(str(out))
    else:
        for i, pix in enumerate(pages, start=1):
            pix.save(str(out.with_name(f"{out.stem}_p{i}{out.suffix}")))
    doc.close()
    return out
