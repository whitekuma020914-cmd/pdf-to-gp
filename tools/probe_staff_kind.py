#!/usr/bin/env python
"""谱表类型判据的试验：这一组等距线到底该不该当成 TAB。

为什么要有这个脚本：`detect_staves` 原来只数"有几条等距横线"，而标准五线谱
正好也是 5 条。于是"标准谱在上、TAB 在下"这种最常见的吉他谱排版里，五线谱
会被当成五弦 TAB 抽进来 —— 小节数直接翻倍，而且不报错。合成页复现过：
3 小节变成 6 小节，前 3 个是空小节。

判据本身是"宁可漏，不可错"：判成五线谱只是少抽一行（会有 issue 报出来），
判成 TAB 则会把空小节混进时间轴，后面所有小节的位置都错。

用法：
    python tools/probe_staff_kind.py                # 跑合成用例（14 项）
    python tools/probe_staff_kind.py 真稿.pdf        # 审计真实 PDF：逐页列出判定与漏检证据
"""
from __future__ import annotations

import sys
from pathlib import Path

import pymupdf

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from extractor.layout import (  # noqa: E402
    TabStaff,
    analyse,
    classify_staff,
    collect_segments,
    detect_staves,
    inspect,
    staff_lines,
)
from extractor.text import DIGITS, Char, is_music_font, read_chars  # noqa: E402

SP = 12.0  # 五线谱线间距
YS5 = [100.0 + i * SP for i in range(5)]
STAFF5 = TabStaff(page=1, ys=YS5, x0=55.0, x1=545.0)


def ch(c: str, x: float, y: float, font: str = "Helvetica", size: float = 9.0) -> Char:
    """造一个字符，垂直中心大致落在 y 上。"""
    return Char(c=c, x0=x, y0=y - size * 0.7, x1=x + size * 0.55, y1=y + size * 0.2, size=size, font=font)


def run_classify() -> int:
    """判据层：直接喂字符列表，不经过 PDF。"""
    print("== 判据层（喂 Char 列表）==")
    # 数字贴着第 3 条弦线
    on3 = lambda x: ch("3", x, YS5[2])  # noqa: E731
    # 数字挂在谱表上方（像五线谱的指法标记）
    above = lambda x: ch("3", x, YS5[0] - SP * 0.8)  # noqa: E731

    cases = [
        ("五线谱：页面上没有任何文字", [], "notation", "no_fret_digits"),
        ("五线谱：谱号区写着 TAB", [ch("T", 58, YS5[1]), ch("A", 64, YS5[1]), ch("B", 70, YS5[1])],
         "tab", "tab_clef_text"),
        ("五线谱：三个贴线数字（其实是五弦 TAB）", [on3(200), on3(300), on3(400)],
         "tab", "fret_digits=3"),
        ("五线谱：只有一个贴线数字（指法，不是 TAB）", [on3(200)], "notation", "no_fret_digits"),
        ("五线谱：两个数字但都飘在谱表上方", [above(200), above(300)], "notation", "no_fret_digits"),
        ("五线谱：谱号区是高音谱号字形", [ch("\ue050", 58, YS5[1], font="Bravura", size=26)],
         "notation", "music_clef_glyph"),
        ("既是 TAB 文字又有谱号字形：文字优先",
         [ch("T", 58, YS5[1]), ch("A", 64, YS5[1]), ch("B", 70, YS5[1]),
          ch("\ue050", 100, YS5[1], font="Bravura", size=26)],
         "tab", "tab_clef_text"),
    ]

    bad = 0
    for desc, chars, want_kind, want_why in cases:
        kind, why = classify_staff(STAFF5, chars)
        ok = kind == want_kind and why == want_why
        bad += 0 if ok else 1
        print(f"  {'PASS' if ok else 'FAIL'}  {desc} -> {kind}/{why}（期望 {want_kind}/{want_why}）")
    return bad


# --------------------------------------------------------------------------- #
def _page(staves: list[tuple[float, float, int]], bars: int = 5) -> pymupdf.Page:
    """画一页：staves 是 [(y0, 弦距, 线数), ...]，每个谱表都带 bars 条小节线（bars-1 小节）。"""
    doc = pymupdf.open()
    page = doc.new_page(width=600, height=420)
    xs = [60 + i * 120 for i in range(bars)]  # 60,180,300,420,540 -> 4 小节
    for y0, gap, count in staves:
        ys = [y0 + i * gap for i in range(count)]
        for y in ys:
            page.draw_line((60, y), (540, y), color=(0, 0, 0), width=0.8)
        for x in xs:
            page.draw_line((x, ys[0]), (x, ys[-1]), color=(0, 0, 0), width=0.8)
    return page


def run_end_to_end() -> int:
    """端到端：造页 -> detect_staves / analyse，看认了几组、切了几小节。"""
    print("\n== 端到端（合成 PDF 页）==")
    bad = 0

    def check(desc: str, page, want_staves: int, want_measures: int) -> None:
        nonlocal bad
        staves = detect_staves(page, 1)
        geos, skipped = analyse(page, 1)
        measures = sum(len(g.measures) for g in geos)
        ok = len(staves) == want_staves and measures == want_measures
        bad += 0 if ok else 1
        print(
            f"  {'PASS' if ok else 'FAIL'}  {desc} -> 认出 {len(staves)} 组、"
            f"{measures} 小节、跳过 {len(skipped)} 组"
            f"（期望 {want_staves} 组 / {want_measures} 小节）"
        )

    # 1) 单条六弦 TAB：三小节
    check("六弦 TAB", _page([(100, 9, 6)]), 1, 4)

    # 2) 五线谱在上 + 六弦 TAB 在下：只能认 TAB 那一条，小节数不能翻倍
    check("五线谱 + 六弦 TAB", _page([(60, 12, 5), (200, 9, 6)]), 1, 4)

    # 3) 一整页都是五线谱（比如钢琴谱）：一组都不该认
    check("两行五线谱", _page([(60, 12, 5), (200, 12, 5)]), 0, 0)

    # 4) 两个系统的 TAB：两组都要留下
    check("两行六弦 TAB", _page([(60, 9, 6), (200, 9, 6)]), 2, 8)

    # 5) 四线贝斯 TAB
    check("四线贝斯 TAB", _page([(100, 10, 4)]), 1, 4)

    # 6) 五弦贝斯 TAB（线数 5，必须有文字证据才认）：谱号区写 TAB
    page = _page([(100, 10, 5)])
    for i, c in enumerate("TAB"):
        page.insert_text((62 + i * 7, 118), c, fontsize=9, fontname="helv")
    check("五弦 TAB（有 TAB 谱号文字）", page, 1, 4)

    return bad


def run_extract() -> int:
    """整条链路：双谱表 PDF -> extract，看小节数和音数对不对。"""
    import tempfile

    from extractor import extract

    print("\n== 完整抽取（五线谱在上 + TAB 在下）==")
    doc = pymupdf.open()
    page = doc.new_page(width=600, height=420)
    xs = [60, 180, 300, 420, 540]
    ys5 = [60 + i * 12 for i in range(5)]
    ys6 = [210 + i * 9 for i in range(6)]
    for ys in (ys5, ys6):
        for y in ys:
            page.draw_line((60, y), (540, y), color=(0, 0, 0), width=0.8)
        for x in xs:
            page.draw_line((x, ys[0]), (x, ys[-1]), color=(0, 0, 0), width=0.8)
    page.insert_text((60, 40), "dual staff probe page for tab detection", fontsize=8)
    # TAB 上四个品位数字：第 1 小节两个、第 2 小节两个（贴在第 3 / 5 弦上）
    for x, line, fret in [(80, 2, "3"), (100, 4, "5"), (200, 2, "7"), (220, 5, "0")]:
        page.insert_text((x, ys6[line] + 2.5), fret, fontsize=9, fontname="helv")

    path = Path(tempfile.mkdtemp()) / "dual_staff.pdf"
    doc.save(path)
    doc.close()

    score = extract(path)
    measures = len(score.tracks[0].measures) if score.tracks else 0
    notes = sum(len(b.notes) for t in score.tracks for m in t.measures for b in m.beats)
    skipped = [i for i in score.issues if i.code == "staff_skipped_not_tab"]
    ok = measures == 4 and notes == 4 and len(skipped) == 1
    print(
        f"  {'PASS' if ok else 'FAIL'}  4 小节 / 4 音 / 跳过 1 组"
        f" -> 实得 {measures} 小节 / {notes} 音 / 跳过 {len(skipped)} 组"
    )
    return 0 if ok else 1


# --------------------------------------------------------------------------- #
# 审计真实 PDF
# --------------------------------------------------------------------------- #
def _fret_digits(chars: list[Char], staff: TabStaff) -> list[Char]:
    """落在这条谱表上、且贴着某条弦线的阿拉伯数字 —— TAB 的音符。"""
    sp = staff.spacing
    out = []
    for c in chars:
        if not DIGITS.match(c.c.strip()) or is_music_font(c.font) or c.size > 16:
            continue
        if not (staff.x0 <= c.cx <= staff.x1):
            continue
        if not (staff.y_top - sp * 0.55 <= c.cy <= staff.y_bottom + sp * 0.55):
            continue
        if abs(c.cy - min(staff.ys, key=lambda y: abs(y - c.cy))) > sp * 0.35:
            continue
        out.append(c)
    return out


def audit(path: Path) -> int:
    """逐页列出谱表判定，并把"漏"的两个来源量化出来。

    漏有两种，审计要能分开报：
      A. 判据层漏：TAB 被判成五线谱 -> 该谱表上有贴线数字，却被 skip 了；
      B. 检出层漏：整组线根本没被当成候选 -> 页面上留下"孤立线"（没被任何
         候选谱表吸收的水平长线）。
    只有分开看，才知道该改判据还是改窗口参数。
    """
    doc = pymupdf.open(str(path))
    print(f"=== 审计 {path}（{doc.page_count} 页）===")

    tab_n = skip_n = digit_n = 0
    suspicious: list[str] = []

    for page_no, page in enumerate(doc, start=1):
        w, h = page.rect.width, page.rect.height
        chars = read_chars(page)
        if not chars:
            print(f"\npage {page_no}  {w:.0f}x{h:.0f}  没有文字层（扫描件？）—— 判据无法工作")
            suspicious.append(f"p{page_no} 无文字层")
            continue

        cands = inspect(page, page_no, chars)
        lines = staff_lines(collect_segments(page))
        geos, _ = analyse(page, page_no, chars=chars)
        measures = sum(len(g.measures) for g in geos)

        print(f"\npage {page_no}  {w:.0f}x{h:.0f}  字符 {len(chars)}  候选 {len(cands)} 组  小节 {measures}")
        for k, c in enumerate(cands, start=1):
            st = c.staff
            mark = "TAB " if c.is_tab else "跳过"
            print(
                f"  {k}. {mark}  {st.string_count} 线  弦距 {st.spacing:5.2f}  "
                f"y {st.y_top:6.1f}–{st.y_bottom:6.1f}  x {st.x0:5.1f}–{st.x1:5.1f}  依据 {c.evidence}"
            )

        # 数字归属：只统计**纵向落在某个谱表带里**的数字（标题/页码里的年份不算）
        assigned = {id(c.staff): 0 for c in cands}
        orphan_digits = 0
        for ch_ in chars:
            if not DIGITS.match(ch_.c.strip()) or is_music_font(ch_.font) or ch_.size > 16:
                continue
            if not any(
                c.staff.y_top - c.staff.spacing * 0.55
                <= ch_.cy
                <= c.staff.y_bottom + c.staff.spacing * 0.55
                for c in cands
            ):
                continue
            owner = next((c for c in cands if _fret_digits([ch_], c.staff)), None)
            if owner is None:
                orphan_digits += 1
            else:
                assigned[id(owner.staff)] += 1

        on_skipped = sum(assigned[id(c.staff)] for c in cands if not c.is_tab)
        on_tab = sum(assigned[id(c.staff)] for c in cands if c.is_tab)
        digit_n += on_tab + on_skipped
        tab_n += sum(1 for c in cands if c.is_tab)
        skip_n += sum(1 for c in cands if not c.is_tab)

        print(f"  贴线数字字符 {on_tab + on_skipped}：归 TAB {on_tab}，归跳过谱表 {on_skipped}，谱表外 {orphan_digits}")
        if on_skipped:
            suspicious.append(f"p{page_no} 有 {on_skipped} 个贴线数字落在被判为五线谱的谱表上（疑似误判，少抽一行）")

        # 孤立线：没被任何候选谱表吸收的水平长线。要按间距分组看 ——
        # 5 条密集线（间距 <5）几乎一定是标准五线谱，本来就是"按预期跳过"，
        # 报成可疑只会制造噪声；只有间距落在 TAB 范围（5–22）的等距线组
        # 才说明"有一组谱表整体没被检出"。
        used = [y for c in cands for y in c.staff.ys]
        orphan_lines = [l for l in lines if not any(abs(l["y"] - y) <= 1.5 for y in used)]
        if orphan_lines:
            groups: list[list[dict]] = [[orphan_lines[0]]]
            for a, b in zip(orphan_lines, orphan_lines[1:]):
                if b["y"] - a["y"] <= 8:
                    groups[-1].append(b)
                else:
                    groups.append([b])

            for g in groups:
                ys_txt = ", ".join(f"{l['y']:.0f}" for l in g[:6])
                if len(g) < 4:
                    print(f"  孤立线 {len(g)} 条（y = {ys_txt}）—— 零星，通常是歌词/表格线")
                    continue
                dy = [g[i + 1]["y"] - g[i]["y"] for i in range(len(g) - 1)]
                avg = sum(dy) / len(dy)
                if max(dy) - min(dy) > 0.8:
                    print(f"  孤立线 {len(g)} 条（y = {ys_txt}）—— 不等距，忽略")
                    continue
                if avg < 5:
                    print(f"  五线谱组 {len(g)} 线，间距 {avg:.2f} —— 按预期跳过（不抽）")
                    continue
                print(f"  孤立线 {len(g)} 条等距，间距 {avg:.2f}（y = {ys_txt}）")
                suspicious.append(
                    f"p{page_no} 有 {len(g)} 条等距孤立线（间距 {avg:.2f}）"
                    "—— 可能整组谱表没被检出"
                )

    print(f"\n合计：TAB {tab_n} 组，跳过 {skip_n} 组，贴线数字字符 {digit_n}")
    if suspicious:
        print(f"可疑 {len(suspicious)} 处：")
        for s in suspicious:
            print(f"  ! {s}")
        print("\n结论：这份稿子有需要人工确认的地方，别直接信抽取结果。")
        return 1
    print("未发现漏判迹象（贴线数字都落在被认下的 TAB 谱表上，没有孤立线）。")
    return 0


def main() -> int:
    if len(sys.argv) > 1:
        return audit(Path(sys.argv[1]))
    bad = run_classify() + run_end_to_end() + run_extract()
    print()
    if bad:
        print(f"{bad} 项失败")
        return 1
    print("全部通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
