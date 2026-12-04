"""拍号识别单测 + 端到端。

用法：
    python tools/probe_timesig.py                # 码位/配对/文字层/归属 21 项 + 4 个合成 PDF
    python tools/probe_timesig.py 某人.pdf        # 审计真稿：每页识别到哪些拍号、落在哪小节

端到端为什么用文字层"3/4"画拍号：真实稿用的是 SMuFL 字形（U+E080..），但本机没有
Bravura 字体文件，而 PDF 里内嵌的那份是 CID 子集（没有 cmap，无法拿去画别的码位）。
glyph 分支由 A 组用例覆盖；文字层分支要带斜杠（真实 TAB 的和弦就是同 x 竖排的
几个品位数字，少了斜杠这条会把和弦读成拍号 —— 见 README 坑 20）。
"""
from __future__ import annotations

import sys
from pathlib import Path

import pymupdf

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from extractor import extract  # noqa: E402
from extractor.layout import TabStaff  # noqa: E402
from extractor.text import Char  # noqa: E402
from extractor.timesig import (  # noqa: E402
    SMUFL_TIME_SIG,
    TimeSigMark,
    detect_time_sigs,
    pick_mark,
)
from scoreir.model import Beat, Measure, Rest, Score, Track  # noqa: E402
from extractor.repair import repair_whole_bar_rests  # noqa: E402

FAILS: list[str] = []


def check(name: str, got, want) -> None:
    ok = got == want
    print(f"  {'OK ' if ok else 'FAIL'} {name:<44} got={got!r} want={want!r}")
    if not ok:
        FAILS.append(name)


# --------------------------------------------------------------------------- #
# 构造
# --------------------------------------------------------------------------- #
STAFF = TabStaff(page=1, ys=[100.0, 109.0, 118.0, 127.0], x0=70.0, x1=505.0)
SPACING = STAFF.spacing  # 9.0


def glyph(cp: int, x: float, y: float, size: float = 17.0) -> Char:
    """音乐字体字形。真实稿里拍号的分子分母是同一 x、y 差 8.5（弦距 6.38）。"""
    w = size * 0.5
    return Char(
        c=chr(cp), x0=x - w / 2, y0=y - size / 2, x1=x + w / 2, y1=y + size / 2,
        size=size, font="GPBravuraRegular",
    )


def text_char(c: str, x: float, y: float, size: float = 17.0) -> Char:
    w = size * 0.5
    return Char(
        c=c, x0=x - w / 2, y0=y - size / 2, x1=x + w / 2, y1=y + size / 2,
        size=size, font="ArialRegular",
    )


def text_row(s: str, x: float, y: float, size: float = 17.0) -> list[Char]:
    """横排一串字符（同一个基线），返回每个字符，x 是左端。"""
    out: list[Char] = []
    cx = x
    for c in s:
        w = size * 0.55
        out.append(
            Char(c=c, x0=cx, y0=y - size / 2, x1=cx + w, y1=y + size / 2,
                 size=size, font="ArialRegular")
        )
        cx += w
    return out


def pair(num_cp: int, den_cp: int, x: float = 90.0, dy: float = 12.0) -> list[Char]:
    """拍号：分子在上（y 小），分母在下。"""
    return [glyph(num_cp, x, 70.0), glyph(den_cp, x, 70.0 + dy)]


# --------------------------------------------------------------------------- #
# A. 码位与配对
# --------------------------------------------------------------------------- #
def run_glyph() -> None:
    print("\nA. SMuFL 码位 -> 拍号")
    check("timeSig4 / timeSig4", [str(m) for m in detect_time_sigs(pair(0xE084, 0xE084), STAFF)], ["4/4"])
    check("timeSig3 / timeSig4", [str(m) for m in detect_time_sigs(pair(0xE083, 0xE084), STAFF)], ["3/4"])
    check("timeSig6 / timeSig8", [str(m) for m in detect_time_sigs(pair(0xE086, 0xE088), STAFF)], ["6/8"])
    check("timeSig2 / timeSig2", [str(m) for m in detect_time_sigs(pair(0xE082, 0xE082), STAFF)], ["2/2"])
    # 输入顺序反了也要按 y 分上下
    rev = list(reversed(pair(0xE083, 0xE084)))
    check("顺序颠倒", [str(m) for m in detect_time_sigs(rev, STAFF)], ["3/4"])
    check("码位表 0..9", [SMUFL_TIME_SIG[0xE080 + i] for i in range(10)], list(range(10)))

    print("\nB. 单符号")
    check("C（common time）", [str(m) for m in detect_time_sigs([glyph(0xE08A, 90, 76)], STAFF)], ["4/4"])
    check("¢（cut time）", [str(m) for m in detect_time_sigs([glyph(0xE08B, 90, 76)], STAFF)], ["2/2"])

    print("\nC. 反例：不成对的一律不认")
    check("只有分子", detect_time_sigs([glyph(0xE083, 90, 70)], STAFF), [])
    check("x 错开 5pt（横排 3 4）", detect_time_sigs([glyph(0xE083, 85, 70), glyph(0xE084, 90, 70)], STAFF), [])
    check("dy 太小（0.7 弦距）", detect_time_sigs(pair(0xE083, 0xE084, dy=6.0), STAFF), [])
    check("dy 太大（4 弦距）", detect_time_sigs(pair(0xE083, 0xE084, dy=36.0), STAFF), [])
    check("字号差 6pt", detect_time_sigs([glyph(0xE083, 90, 70, 17), glyph(0xE084, 90, 82, 11)], STAFF), [])
    check("分母 0（timeSig0）", detect_time_sigs([glyph(0xE082, 90, 70), glyph(0xE080, 90, 82)], STAFF), [])
    check("音乐字体里的普通 '0'", detect_time_sigs([text_char("0", 90, 70, 17)], STAFF), [])


# --------------------------------------------------------------------------- #
# D. 文本层路径
# --------------------------------------------------------------------------- #
def run_text() -> None:
    print("\nD. 文字层（横排 'n/m'，必须带斜杠）")
    row = text_row("3/4", 80, 70)
    check("横排 '3/4'", [str(m) for m in detect_time_sigs(row, STAFF)], ["3/4"])
    check("来源记为 text", [m.source for m in detect_time_sigs(row, STAFF)], ["text"])

    # 真稿教训：TAB 和弦就是同一 x 竖排几个品位数字，不带斜杠
    chord = [text_char("2", 90, 66), text_char("1", 90, 75), text_char("2", 90, 84),
             text_char("0", 90, 93)]
    check("反例：和弦竖排 2/1/2/0（无斜杠）", detect_time_sigs(chord, STAFF), [])

    # 不带斜杠的竖叠（就算位置、字号、间距都像拍号）也不认
    stacked = [text_char("3", 90, 70), text_char("4", 90, 82)]
    check("反例：竖叠 3 上 4 下但无斜杠", detect_time_sigs(stacked, STAFF), [])

    # 页脚页码也是横排 "1/4"，靠字号挡住（8pt vs 正文 17pt）
    footer = text_row("1/4", 80, 70, 8)
    check("反例：8pt 页脚页码 '1/4'", detect_time_sigs(footer, STAFF), [])

    # 混排：正文 17pt 的拍号 + 一堆 6pt 小节号，不能被小节号拆散
    chars = row + [text_char(str(i), 120 + i * 40, 60, 6) for i in range(1, 5)]
    check("混着小节号仍认得出", [str(m) for m in detect_time_sigs(chars, STAFF)], ["3/4"])


# --------------------------------------------------------------------------- #
# E. 归属哪个小节
# --------------------------------------------------------------------------- #
def run_pick() -> None:
    print("\nE. 拍号归属小节（只可能画在小节左端）")
    marks = [TimeSigMark(86.0, 76.0, (3, 4), "glyph", 0.95)]
    check("小节 70–180 的拍号", pick_mark(marks, 70, 180) is not None, True)
    check("归错小节（240–350）", pick_mark(marks, 240, 350), None)
    # 窄小节：拍号在 30% 宽度之外
    check("窄小节里拍号太靠后", pick_mark(marks, 70, 110), None)

    two = [
        TimeSigMark(86.0, 76.0, (4, 4), "glyph", 0.95),
        TimeSigMark(196.0, 76.0, (3, 4), "glyph", 0.95),
    ]
    check("两个拍号各归各（左）", pick_mark(two, 70, 180).sig, (4, 4))
    check("两个拍号各归各（右）", pick_mark(two, 180, 290).sig, (3, 4))


# --------------------------------------------------------------------------- #
# F. 合成 PDF 端到端
# --------------------------------------------------------------------------- #
def make_pdf(bars: list[tuple[tuple[int, int] | None, int]], path: Path) -> Path:
    """画一页 4 线 TAB。

    bars 每项 = (该小节是否画拍号及拍号, 该小节的音符数)。
    gap=9 让 4 线谱表高 27（< 30，走"两头必须顶到弦线"的小节线判据）。
    """
    x0, y0, gap, bar_w = 70.0, 100.0, 9.0, 110.0
    ys = [y0 + i * gap for i in range(4)]
    width = x0 * 2 + bar_w * len(bars)

    doc = pymupdf.open()
    page = doc.new_page(width=width, height=200)
    for y in ys:
        page.draw_line((x0, y), (x0 + bar_w * len(bars), y), width=0.8)
    for i in range(len(bars) + 1):
        x = x0 + bar_w * i
        page.draw_line((x, ys[0]), (x, ys[-1]), width=0.8)

    for i, (sig, n) in enumerate(bars):
        mx0 = x0 + bar_w * i
        if sig:
            # 文字层写成横排 "3/4"（17pt，与正文同号），画在谱表上方 —— 落到弦线
            # 之间会被当成品位数字读进去（真实文字层拍号也有这个坑，记在 README）。
            page.insert_text((mx0 + 12, 78), f"{sig[0]}/{sig[1]}",
                             fontsize=17, fontname="helv")
        # 音符均匀铺在拍号右边
        left, right = mx0 + 45, mx0 + bar_w - 14
        step = (right - left) / max(1, n - 1) if n > 1 else 0
        for k in range(n):
            x = left + step * k
            page.insert_text((x, ys[2] + 2.5), "5", fontsize=7.5, fontname="helv")

    doc.save(str(path))
    doc.close()
    return path


def _tick_report(score: Score) -> list[tuple[int, int, int, str]]:
    t = score.tracks[0]
    return [(m.index, m.expected_ticks, m.start_tick, f"{m.time_sig[0]}/{m.time_sig[1]}") for m in t.measures]


def run_end_to_end() -> None:
    print("\nF. 合成 PDF 端到端")
    tmp = ROOT / "out"
    tmp.mkdir(exist_ok=True)

    # 1) 纯 3/4：每小节 3 个四分
    p = make_pdf([((3, 4), 3), (None, 3), (None, 3), (None, 3)], tmp / "_ts_34.pdf")
    sc = extract(p)
    got = _tick_report(sc)
    check("3/4 每小节 1440", [g[1] for g in got], [1440] * 4)
    check("3/4 时间轴连续", [g[2] for g in got], [0, 1440, 2880, 4320])
    check("3/4 首小节 glyph/text", got[0][3], "3/4")
    check("3/4 后续小节继承", [m.time_sig_source for m in sc.tracks[0].measures],
          ["text", "carried", "carried", "carried"])
    check("3/4 无溢出", [i.code for i in sc.issues if i.code == "measure_overflow"], [])
    p.unlink()

    # 2) 纯 4/4（每小节 4 个四分）—— 和 3/4 只差一个字符，防止"永远返回 3/4"
    p = make_pdf([((4, 4), 4), (None, 4)], tmp / "_ts_44.pdf")
    got = _tick_report(extract(p))
    check("4/4 每小节 1920", [g[1] for g in got], [1920, 1920])
    p.unlink()

    # 3) 中途变拍号：1–2 小节 4/4，3 小节起 3/4
    p = make_pdf([((4, 4), 4), (None, 4), ((3, 4), 3), (None, 3)], tmp / "_ts_mix.pdf")
    sc = extract(p)
    got = _tick_report(sc)
    check("变拍号 expected", [g[1] for g in got], [1920, 1920, 1440, 1440])
    check("变拍号时间轴", [g[2] for g in got], [0, 1920, 3840, 5280])
    check("变拍号各小节拍号", [g[3] for g in got], ["4/4", "4/4", "3/4", "3/4"])
    det = next((i for i in sc.issues if i.code == "time_signature_detected"), None)
    check("变拍号记 issue", "2 处" in (det.message if det else ""), True)
    p.unlink()

    # 4) 整份没画拍号 -> 全部 4/4 且必须报出来（不能静默假设）
    p = make_pdf([(None, 4), (None, 4)], tmp / "_ts_none.pdf")
    sc = extract(p)
    check("无拍号时按 4/4", [g[1] for g in _tick_report(sc)], [1920, 1920])
    check("无拍号时 sources", [m.time_sig_source for m in sc.tracks[0].measures], ["default", "default"])
    codes = [i.code for i in sc.issues]
    check("无拍号时必须报 issue", "time_signature_default" in codes, True)
    p.unlink()

    # 5) 拍号与内容不符：画 3/4 但一小节塞了 4 个四分 -> 必须报溢出
    #    这是唯一能在没有真稿对照时抓住"读错拍号"的信号，不能静默。
    p = make_pdf([((3, 4), 4), (None, 3)], tmp / "_ts_over.pdf")
    sc = extract(p)
    codes = [i.code for i in sc.issues]
    check("拍号与内容不符时报溢出", "measure_overflow" in codes, True)
    p.unlink()


# --------------------------------------------------------------------------- #
# G. 拍号能一路传到 repair 层（3/4 里的全休止符）
# --------------------------------------------------------------------------- #
def run_whole_bar() -> None:
    print("\nG. 拍号 -> repair 层（3/4 里的全休止符）")
    sc = Score()
    tr = Track()
    m = Measure(index=1, start_tick=0, time_sig=(3, 4), time_sig_source="text")
    m.beats.append(Beat(start_tick=0, ticks=1920, rest=Rest(ticks=1920, source="rect")))
    tr.measures.append(m)
    sc.tracks = [tr]
    issues = repair_whole_bar_rests(sc)
    check("3/4 expected", m.expected_ticks, 1440)
    check("全休止符改成 1440", m.beats[0].rest.ticks, 1440)
    check("计入拍长", m.beats[0].ticks, 1440)
    check("source=whole_bar", m.beats[0].rest.source, "whole_bar")
    check("记 whole_bar_rest", [i.code for i in issues], ["whole_bar_rest"])


# --------------------------------------------------------------------------- #
# H. 真稿审计
# --------------------------------------------------------------------------- #
def audit(path: str) -> int:
    doc = pymupdf.open(path)
    print(f"\n=== 审计 {Path(path).name}（{doc.page_count} 页）")
    score = extract(path)
    marks = 0
    for pno, page in enumerate(doc, 1):
        from extractor.layout import analyse

        geos, _ = analyse(page, pno)
        from extractor.text import read_chars

        chars = read_chars(page)
        for gi, g in enumerate(geos, 1):
            ms = detect_time_sigs(chars, g.staff)
            marks += len(ms)
            if ms:
                print(f"  p{pno} 系统{gi}: " + "，".join(
                    f"{m}@{m.x:.0f}({m.source})" for m in ms))
    by_src: dict[str, int] = {}
    for t in score.tracks:
        for m in t.measures:
            by_src[m.time_sig_source] = by_src.get(m.time_sig_source, 0) + 1
    sigs = sorted({f"{m.time_sig[0]}/{m.time_sig[1]}" for t in score.tracks for m in t.measures})
    overflow = [m.index for t in score.tracks for m in t.measures if m.filled_ticks > m.expected_ticks]
    print(f"\n  谱面标记 {marks} 个；小节拍号来源 {by_src}；拍的拍号 {sigs}")
    print(f"  溢出小节 {len(overflow)} 个{('：' + str(overflow[:8])) if overflow else ''}")
    for i in score.issues:
        if i.code.startswith(("time_signature", "measure_overflow")):
            print(f"  [{i.severity}] {i.code}: {i.message}")
    if "default" in by_src:
        print("  ! 有小节属于 default（没读到拍号也没得继承）")
        return 1
    return 0


def main(argv: list[str]) -> int:
    if argv:
        return audit(argv[0])

    run_glyph()
    run_text()
    run_pick()
    run_end_to_end()
    run_whole_bar()

    print()
    if FAILS:
        print(f"{len(FAILS)} 项失败：" + "，".join(FAILS))
        return 1
    print("全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
