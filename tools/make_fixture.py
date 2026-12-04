"""合成测试谱生成器 —— 数据工厂的雏形。

造一份"GP 导出风格"的矢量 TAB PDF：六条弦线是矢量线段，品位数字是真正的文字对象。
这正是 A 类（矢量 + 文字层）PDF 的内部结构，所以抽取器在它上面跑通，
换到真实的 Guitar Pro / MuseScore 打印稿上逻辑一致。

同时它是"数据工厂"的第一块砖：谱面由结构化 spec 生成，
因此每份 PDF 天然自带标注（`GROUND_TRUTH`），可以直接用来评测抽取器。
"""
from __future__ import annotations

from pathlib import Path

from reportlab.lib.pagesizes import A4
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas

# 休止符必须用**音乐字体**画，否则抽取器没有依据判断"这是休止符"。
# Windows 自带 Guitar Pro 5 的刻谱字体，正好是真实 GP 打印稿用的那一套：
# 0x50('P') 四分休止、0x51('Q') 八分休止、0x52('R') 十六分休止。
GP5_PATH = r"C:\Windows\Fonts\Guitar Pro 5.ttf"
try:
    pdfmetrics.registerFont(TTFont("GP5", GP5_PATH))
    HAS_GP5 = True
except Exception:  # 换机器没有这个字体时，休止符小节会退化成空白
    HAS_GP5 = False

W, H = A4
LEFT, RIGHT = 55.0, 545.0
BAR_W = (RIGHT - LEFT) / 4
STRING_GAP = 11.0
NUM_SIZE = 9.5
REST_SIZE = 24.0
REST_CHAR = {"q": "P", "e": "Q", "s": "R"}  # GP5 字体的私有布局
# 全休止 / 二分休止在没有文字层的谱面里是**实心矩形**，不是字形，按矢量图元画。
# 尺寸按实测的 Bravura 字形墨迹定：宽 282/250 = 1.13 个弦距，高 144/250 = 0.58。
# 之前这里取的是 0.58 x 0.33，只有真值的一半 —— 门限靠得宽才没露馅。
RECT_REST_W = 1.13 * STRING_GAP
RECT_REST_H = 0.58 * STRING_GAP
# GP5 的休止符字形整个挂在基线**下方**（yMax 都是负数），所以不能按"基线对齐"
# 直接摆。这三个数是 fontTools 从字体里读出来的「字形垂直中心（相对基线，
# 单位 em/2048）」，用它把字形中心对到谱表中线。
REST_CENTER_UNITS = {"q": -327.5, "e": -537.0, "s": -785.0}
GP5_UPEM = 2048.0

# ---- 谱面 spec -------------------------------------------------------------
# 每个 event: (pos_in_beats, notes, dur, flag)
#   notes: [(string, text)]  string 1 = 高音 E 弦（谱面最上面那条线）
#   dur:   "q" 四分 / "e" 八分（带符梁）/ "?" 无符干（无法判时值，故意留个坑）
#   flag:  "h" 勾弦 / "p" 击弦 / "/" 滑音 / "~" 揉弦 / None

SYSTEMS = [
    [
        {"bar": 1, "events": [
            (0.0, [(1, "5")], "q", None),
            (1.0, [(2, "7")], "q", None),
            (2.0, [(3, "9")], "q", None),
            (3.0, [(4, "12")], "q", None),
        ]},
        {"bar": 2, "events": [
            (0.0, [(5, "3")], "e", None), (0.5, [(5, "5")], "e", None),
            (1.0, [(4, "7")], "e", None), (1.5, [(4, "9")], "e", None),
            (2.0, [(3, "5")], "e", None), (2.5, [(3, "7")], "e", None),
            (3.0, [(2, "8")], "e", None), (3.5, [(1, "10")], "e", None),
        ]},
        {"bar": 3, "events": [
            (0.0, [(1, "5"), (2, "5"), (3, "5")], "q", None),
            (1.0, [(6, "0")], "q", None),
            (2.0, [(5, "12")], "q", None),
            (3.0, [(3, "7")], "q", None),
        ]},
        {"bar": 4, "events": [
            (0.0, [(2, "5")], "e", "h"),
            (0.5, [(2, "7")], "e", None),
            (1.0, [(2, "7")], "e", "p"),
            (1.5, [(2, "5")], "e", None),
            (2.0, [(3, "7")], "e", "/"),
            (2.5, [(3, "9")], "e", None),
            (3.0, [(4, "12")], "e", "~"),
            (3.5, [(4, "14")], "e", None),
        ]},
    ],
    [
        {"bar": 5, "events": [
            (0.0, [(6, "x")], "q", None),
            (1.0, [(1, "15")], "q", None),
            (2.0, [(2, "17")], "q", None),
            (3.0, [(3, "19")], "q", None),
        ]},
        {"bar": 6, "events": [
            (0.0, [(1, "2")], "e", None), (0.5, [(1, "4")], "e", None),
            (1.0, [(2, "3")], "e", None), (1.5, [(2, "5")], "e", None),
            (2.0, [(3, "2")], "e", None), (2.5, [(3, "4")], "e", None),
            (3.0, [(4, "0")], "e", None), (3.5, [(4, "2")], "e", None),
        ]},
        {"bar": 7, "events": [
            (0.0, [(1, "8")], "?", None),
            (2.0, [(2, "10")], "?", None),
        ]},
        {"bar": 8, "events": [
            (0.0, [(1, "3")], "q", None),
            (1.0, [], "q", "rest"),
            (2.0, [(3, "4")], "q", None),
            (3.0, [], "q", "rest"),
        ]},
    ],
    [
        {"bar": 9, "events": [
            (0.0, [(1, "0")], "q", None),
            (1.0, [(1, "3")], "q", None),
            (2.0, [(1, "5")], "q", None),
            (3.0, [(1, "7")], "q", None),
        ]},
        {"bar": 10, "events": [
            (0.0, [(2, "5"), (3, "5")], "q", None),
            (1.0, [(2, "7"), (3, "7")], "q", None),
            (2.0, [(2, "9"), (3, "9")], "q", None),
            (3.0, [(2, "10"), (3, "10")], "q", None),
        ]},
        {"bar": 11, "events": [
            (0.0, [(6, "0")], "q", None),
            (1.0, [(5, "0")], "q", None),
            (2.0, [(4, "0")], "q", None),
            (3.0, [(3, "0")], "q", None),
        ]},
        {"bar": 12, "events": [
            (0.0, [(1, "12")], "q", None),
            (1.0, [], "e", "rest"),
            (1.5, [], "e", "rest"),
            (2.0, [(3, "12")], "q", None),
            (3.0, [(4, "12")], "q", None),
        ]},
    ],
    # 第 4 个系统专测矩形休止符：全休止（w）与二分休止（h）在 PDF 里是实心矩形，
    # 文字层里没有任何痕迹，只能从绘图指令认出来。
    [
        {"bar": 13, "events": [
            (0.0, [], "w", "rest"),
        ]},
        {"bar": 14, "events": [
            (0.0, [(1, "5")], "q", None),
            (1.0, [], "h", "rest"),
            (3.0, [(2, "7")], "q", None),
        ]},
        {"bar": 15, "events": [
            (0.0, [], "h", "rest"),
            (2.0, [(3, "5")], "q", None),
            (3.0, [(4, "7")], "q", None),
        ]},
        {"bar": 16, "events": [
            (0.0, [(5, "3")], "e", None), (0.5, [(5, "5")], "e", None),
            (1.0, [], "h", "rest"),
            (3.0, [(4, "9")], "q", None),
        ]},
    ],
]

SYSTEM_Y = [700.0, 540.0, 380.0, 220.0]  # reportlab 原点在左下，y 越大越靠上
NECK_LABELS = ["E", "B", "G", "D", "A", "E"]


def string_y(y_top: float, s: int) -> float:
    """第 s 弦（1 = 高音 E）的 y。string 1 在最上面。"""
    return y_top - (s - 1) * STRING_GAP


def _beat_x(bar_x: float, pos: float) -> float:
    """小节内第 pos 拍（可含小数）对应的 x 坐标。"""
    usable = BAR_W - 26
    return bar_x + 13 + pos * usable / 4.0


def _draw_rect_rest(c: canvas.Canvas, x: float, y_top: float, dur: str) -> None:
    """画矩形休止符：全休止"挂在线的下沿"，二分休止"坐在线的上沿"。

    这个"贴线的哪一侧"是全休止与二分休止**唯一的**形状差异（两个矩形
    本身一模一样），也是抽取器唯一的判据。
    """
    if dur == "w":  # 全休止：顶边贴第 3 弦线，往下落
        y_line = string_y(y_top, 3)
        y_bottom = y_line - RECT_REST_H
    else:  # 二分休止：底边贴第 4 弦线，往上长
        y_line = string_y(y_top, 4)
        y_bottom = y_line
    c.rect(x - RECT_REST_W / 2, y_bottom, RECT_REST_W, RECT_REST_H, fill=1, stroke=0)


def _draw_rest(c: canvas.Canvas, x: float, y_top: float, dur: str) -> None:
    """画休止符。字形本身要**竖直居中在谱表中线**，和 GP 排版一致。"""
    if dur in ("w", "h"):
        _draw_rect_rest(c, x, y_top, dur)
        return
    if not HAS_GP5:
        return
    ch = REST_CHAR.get(dur, "P")
    y_mid = string_y(y_top, 3.5)  # 第 3、4 弦之间 = 谱表正中
    center = REST_CENTER_UNITS.get(dur, -327.5) * REST_SIZE / GP5_UPEM
    c.setFont("GP5", REST_SIZE)
    c.drawCentredString(x, y_mid - center, ch)


def _draw_system(c: canvas.Canvas, y_top: float, bars: list[dict], first_of_page: bool) -> None:
    y_bottom = y_top - 5 * STRING_GAP

    # 六条弦线
    c.setLineWidth(0.6)
    for i in range(6):
        y = string_y(y_top, i + 1)
        c.line(LEFT, y, RIGHT, y)

    # 左侧弦名 + TAB 谱号
    c.setFont("Helvetica", 7)
    for i, lab in enumerate(NECK_LABELS):
        c.drawRightString(LEFT - 6, string_y(y_top, i + 1) - 2.2, lab)
    c.setFont("Helvetica-Bold", 7.5)
    c.drawString(LEFT + 4, string_y(y_top, 3) - 2.5, "TAB")
    c.setFont("Helvetica", NUM_SIZE)

    # 小节线
    c.setLineWidth(0.8)
    for b in range(5):
        x = LEFT + b * BAR_W
        c.line(x, y_top + 4, x, y_bottom - 4)

    for bi, bar in enumerate(bars):
        bar_x = LEFT + bi * BAR_W
        for pos, notes, dur, flag in bar["events"]:
            x = _beat_x(bar_x, pos)
            if flag == "rest":
                # 整小节全休止符在 GP 里是**居中**画的，不是放在第 1 拍上
                # （放第 1 拍会压到左边的 TAB 谱号上）
                _draw_rest(c, bar_x + BAR_W / 2 if dur == "w" else x, y_top, dur)
                continue
            for s, text in notes:
                y = string_y(y_top, s)
                c.setFont("Helvetica-Bold" if text == "x" else "Helvetica", NUM_SIZE)
                c.drawCentredString(x, y - 3.4, text)
            # 符干：从数字向上伸出
            if dur in ("q", "e"):
                ny = string_y(y_top, notes[0][0])
                c.setLineWidth(0.7)
                c.line(x + 5.2, ny + 8, x + 5.2, ny + 30)
            # 技巧标记（画在数字右侧）
            if flag:
                c.setFont("Helvetica-Oblique", 7.0)
                c.drawString(x + 5.5, string_y(y_top, notes[0][0]) - 3.4, flag)
                c.setFont("Helvetica", NUM_SIZE)

        # 八分音符的符梁：同一拍内的两个八分连成一组（真实刻谱就是这样分组的）
        evs = bar["events"]
        for i in range(len(evs) - 1):
            p1, n1, d1, _ = evs[i]
            p2, n2, d2, _ = evs[i + 1]
            if not n1 or not n2:  # 休止符没有符头，也就没有符梁
                continue
            same_beat = abs(p1 - round(p1)) < 1e-6
            if d1 == "e" and d2 == "e" and same_beat and abs(p2 - p1 - 0.5) < 1e-6:
                x1 = _beat_x(bar_x, p1) + 5.2
                x2 = _beat_x(bar_x, p2) + 5.2
                y1 = string_y(y_top, n1[0][0]) + 30
                y2 = string_y(y_top, n2[0][0]) + 30
                c.setLineWidth(2.6)
                c.line(x1, y1, x2, y2)
                c.setLineWidth(0.7)


def _draw_header(c: canvas.Canvas, page_no: int, page_count: int) -> None:
    c.setFont("Helvetica-Bold", 13)
    c.drawString(LEFT, H - 46, "Prototype Fixture")
    c.setFont("Helvetica", 8.5)
    c.setFillGray(0.35)
    c.drawString(
        LEFT, H - 60, f"Tuning: Standard  |  4/4  |  vector text layer + vector rules  |  p{page_no}/{page_count}"
    )
    c.setFillGray(0)


def draw(c: canvas.Canvas, systems_per_page: int = 3) -> None:
    """把 SYSTEMS 按每页若干系统切开，用来测多页合并。"""
    if systems_per_page < 1 or systems_per_page > len(SYSTEM_Y):
        raise ValueError(f"systems_per_page 必须在 1..{len(SYSTEM_Y)} 之间")
    pages = [SYSTEMS[i : i + systems_per_page] for i in range(0, len(SYSTEMS), systems_per_page)]

    c.setTitle("Prototype Fixture - Tab Only (vector)")
    c.setAuthor("synthetic data factory")

    for pi, page_systems in enumerate(pages, start=1):
        _draw_header(c, pi, len(pages))
        for si, bars in enumerate(page_systems):
            _draw_system(c, SYSTEM_Y[si], bars, first_of_page=si == 0)
        c.showPage()
    c.save()


def build(out_path: str | Path = "fixtures/fixture_tab.pdf", systems_per_page: int = 3) -> Path:
    p = Path(out_path)
    p.parent.mkdir(parents=True, exist_ok=True)
    c = canvas.Canvas(str(p), pagesize=A4)
    draw(c, systems_per_page)
    return p


def ground_truth() -> dict:
    """从同一份 spec 直接导出标准答案，用于评测抽取器。"""
    bars = []
    for sys_bars in SYSTEMS:
        for bar in sys_bars:
            by_pos = {}
            for pos, notes, dur, flag in bar["events"]:
                if pos not in by_pos:
                    by_pos[pos] = {"pos": pos, "notes": [], "tech": flag}
                if flag == "rest":
                    by_pos[pos]["rest"] = {
                        "w": "whole",
                        "h": "half",
                        "q": "quarter",
                        "e": "eighth",
                        "s": "16th",
                    }.get(dur, "quarter")
                for s, text in notes:
                    by_pos[pos]["notes"].append(
                        {"string": s, "fret": None if text == "x" else int(text)}
                    )
            bars.append({"bar": bar["bar"], "events": sorted(by_pos.values(), key=lambda e: e["pos"])})
    return {"bars": bars}


if __name__ == "__main__":
    import argparse
    import json

    ap = argparse.ArgumentParser(description="生成合成 TAB 矢量 PDF（数据工厂）")
    ap.add_argument("--out", default="fixtures/fixture_tab.pdf")
    ap.add_argument("--systems-per-page", type=int, default=4, help="每页放几个谱表系统（默认 4）")
    ap.add_argument("--all", action="store_true", help="同时生成单页版与多页版")
    args = ap.parse_args()

    if args.all:
        for name, spp in [("fixtures/fixture_tab.pdf", 4), ("fixtures/fixture_tab_2p.pdf", 2)]:
            p = build(name, spp)
            print(f"wrote {p}  ({p.stat().st_size} bytes, {spp} systems/page)")
    else:
        path = build(args.out, args.systems_per_page)
        print(f"wrote {path}  ({path.stat().st_size} bytes)")
    print(json.dumps(ground_truth()["bars"][:2], ensure_ascii=False, indent=2))
