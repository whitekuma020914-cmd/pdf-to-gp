"""按谱表打印左侧文字标签（轨名判据的证据）。"""
import sys, pathlib
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "src"))
import pymupdf
from extractor.layout import inspect
from extractor.text import read_chars

pdf, pages = sys.argv[1], [int(x) for x in sys.argv[2:]] or [1]
doc = pymupdf.open(pdf)
for pno in pages:
    page = doc[pno - 1]
    cands = inspect(page, pno, read_chars(page))
    spans = []
    for b in page.get_text("rawdict")["blocks"]:
        if b.get("type") != 0: continue
        for l in b["lines"]:
            for s in l["spans"]:
                t = "".join(c["c"] for c in s["chars"]).strip()
                if t: spans.append((s["bbox"], t, s["size"]))
    print(f"===== page {pno}")
    for i, c in enumerate(cands):
        st = c.staff
        near = [(round(bb[0],1), round(bb[1],1), t, round(sz,1)) for bb, t, sz in spans
                if bb[0] < 120 and st.y_top - 25 <= (bb[1]+bb[3])/2 <= st.y_bottom + 25]
        print(f"  {i}: {c.kind:8s} n={len(st.ys)} y={st.y_top:6.1f} label={near[:6]}")
