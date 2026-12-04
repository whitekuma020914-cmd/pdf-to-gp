"""三连音识别判据 + 端到端探针。

纯 TAB 里三连音 = 3 个等时值音被符梁连起来 + 梁上方一个「3」连音标记。
这里锁两件事：

1. `detect_triplets` 判据：只认「谱表上方、字号不大于品位数字」的「3」，
   不认贴弦线的品位、不认谱表内/下方的杂散数字。
2. 端到端：合成一页带三连音的 TAB，extract 后 3 个音必须标 tuplet (3,2)、
   时值 160、时间轴连续（总 480 = 1 拍）。

用法: python tools/probe_triplet.py
"""
from __future__ import annotations

import sys
from pathlib import Path

import pymupdf

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from extractor import extract  # noqa: E402
from extractor.symbols import TripletMark, detect_triplets  # noqa: E402
from extractor.text import Char  # noqa: E402
from extractor.layout import TabStaff  # noqa: E402

FAILS: list[str] = []


def check(name: str, got, want) -> None:
    ok = got == want
    print(f"  {'PASS' if ok else 'FAIL'} {name:<40} 期望 {want!r} 实得 {got!r}")
    if not ok:
        FAILS.append(name)


def staff() -> TabStaff:
    return TabStaff(page=1, x0=70.0, x1=180.0, ys=[100.0 + i * 9.0 for i in range(6)])


def ch(c: str, cx: float, cy: float, size: float, font: str = "helv") -> Char:
    return Char(c=c, x0=cx - size * 0.3, y0=cy - size * 0.5, x1=cx + size * 0.3,
                y1=cy + size * 0.5, size=size, font=font)


def run_cases() -> int:
    print("== detect_triplets 判据 ==")
    st = staff()  # ys 100..145，y_top=100，spacing=9
    # 品位数字（贴弦线，第 3 弦 cy=118）
    fret_digits = [
        ch("3", 90, 118, 7.5),
        ch("5", 110, 118, 7.5),
        ch("7", 130, 118, 7.5),
    ]
    # 三连音标记：谱表上方（cy=88，离首弦 12 > 0.5*9=4.5），斜体
    triplet = ch("3", 110, 88, 9.0, font="TimesNewRomanItalic")
    # 反例 1：贴弦线的「3」是品位不是标记
    fret3 = ch("3", 90, 118, 7.5)
    # 反例 2：谱表内的「3」（弦间）
    inside3 = ch("3", 110, 104, 9.0, font="TimesNewRomanItalic")
    # 反例 3：正体「3」在谱表上方 —— 是小节号/拍号，不是连音标记
    upright3 = ch("3", 110, 88, 8.5, font="TimesNewRomanRegular")

    cases = [
        ("正例：谱表上方斜体「3」", fret_digits + [triplet], 1),
        ("反例：只有品位（贴线）无标记", fret_digits, 0),
        ("反例：谱表内（弦间）不算", fret_digits + [inside3], 0),
        ("反例：正体「3」= 小节号不算", fret_digits + [upright3], 0),
    ]
    for desc, chars, want in cases:
        got = len(detect_triplets(chars, st))
        check(desc, got, want)
    print()
    return len(FAILS)


def make_triplet_pdf(path: Path, *, with_mark: bool = True) -> Path:
    """画一页 4 线 TAB，第 1 小节是八分三连音（3 个音 + 一条梁 + 可选「3」标记）。"""
    x0, y0, gap, bar_w = 70.0, 100.0, 9.0, 110.0
    ys = [y0 + i * gap for i in range(4)]
    doc = pymupdf.open()
    page = doc.new_page(width=x0 * 2 + bar_w, height=200)
    for y in ys:
        page.draw_line((x0, y), (x0 + bar_w, y), width=0.8)
    page.draw_line((x0, ys[0]), (x0, ys[-1]), width=0.8)
    page.draw_line((x0 + bar_w, ys[0]), (x0 + bar_w, ys[-1]), width=0.8)
    # 三个八分音符，落在第 3 弦（ys[2]）
    nx = [115.0, 145.0, 175.0]
    for x in nx:
        page.insert_text((x, ys[2] + 2.5), "5", fontsize=7.5, fontname="helv")
    # 一条符梁（八分）
    page.draw_rect(pymupdf.Rect(112.0, ys[3] + 8, 178.0, ys[3] + 10.2), color=None, fill=(0, 0, 0))
    if with_mark:
        # 三连音「3」标记，画在谱表上方（梁上方），斜体（Times-Italic 会在
        # rawdict 里产出含 "Italic" 的字体名，命中 detect_triplets 的斜体判据）
        page.insert_text((143.0, ys[0] - 18), "3", fontsize=9.0, fontname="Times-Italic")
    doc.save(str(path))
    doc.close()
    return path


def run_e2e() -> int:
    print("== 端到端：带三连音的 TAB ==")
    tmp = ROOT / "out"
    tmp.mkdir(exist_ok=True)

    # 有三连音标记
    p = make_triplet_pdf(tmp / "_triplet_on.pdf", with_mark=True)
    sc = extract(p)
    beats = sc.tracks[0].measures[0].beats
    note_beats = [b for b in beats if b.rest is None]
    ticks = [b.ticks for b in note_beats]
    tuplets = [b.tuplet for b in note_beats]
    check("三连音 3 音时值 160", ticks, [160, 160, 160])
    check("三连音标记 tuplet (3,2)", tuplets, [(3, 2), (3, 2), (3, 2)])
    p.unlink()

    # 无标记 → 保持八分 240（不误标）
    p2 = make_triplet_pdf(tmp / "_triplet_off.pdf", with_mark=False)
    sc2 = extract(p2)
    beats2 = [b for b in sc2.tracks[0].measures[0].beats if b.rest is None]
    check("无标记保持八分 240", [b.ticks for b in beats2], [240, 240, 240])
    check("无标记不标 tuplet", [b.tuplet for b in beats2], [None, None, None])
    p2.unlink()

    print()
    return len(FAILS)


def main() -> int:
    bad = run_cases() + run_e2e()
    if bad:
        print(f"{bad} 项失败")
        return 1
    print("全部通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
