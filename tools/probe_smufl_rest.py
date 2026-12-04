#!/usr/bin/env python
"""休止符「字形码位」识别的单元试验。

来历：拿 alphaTab 渲染真实 .gp 时发现，谱面上的休止符是**字形文本**，
码位是 Bravura 的私有区 `U+E4E3..`（restWhole / restHalf / ...），
而我们原来只认 Unicode「音乐符号」区 `U+1D13B..` —— 也就是说
MuseScore 4 / Dorico / alphaTab 这一路的 PDF，整份谱的休止符都会被漏掉。
这个脚本把两套码位都钉住，顺便钉住字体名判据（GP5 的 ASCII 布局）。

字形尺寸取 Bravura.otf 的实测墨迹（upem=1000、1 弦距=250 单位）：
    restWhole  U+E4E3  282 x 144  ->  1.13 x 0.58 弦距
    restHalf   U+E4E4  282 x 144
    restQuarter U+E4E5 269 x 748  ->  1.08 x 2.99 弦距
    rest8th    U+E4E6  247 x 425

用法： python tools/probe_smufl_rest.py
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from extractor.layout import TabStaff  # noqa: E402
from extractor.symbols import Char, detect_rests  # noqa: E402

SPACING = 11.0
YS = [100.0 + i * SPACING for i in range(6)]
STAFF = TabStaff(page=1, ys=YS, x0=55.0, x1=545.0)


def char(code: int, w_sp: float, h_sp: float, font: str, cy: float | None = None) -> Char:
    """按「弦距」造一个字符框，竖直居中在谱表中线。"""
    w, h = w_sp * SPACING, h_sp * SPACING
    cx = 200.0
    cy = (YS[0] + YS[-1]) / 2 if cy is None else cy
    return Char(
        c=chr(code),
        x0=cx - w / 2,
        y0=cy - h / 2,
        x1=cx + w / 2,
        y1=cy + h / 2,
        size=h,
        font=font,
    )


CASES: list[tuple[str, list[Char], list[str]]] = [
    # (说明, 字符, 期望识别出的时值序列)
    # ---- Bravura / SMuFL 私有区（MuseScore 4、Dorico、alphaTab 走这一路）----
    ("SMuFL 全休止符 U+E4E3", [char(0xE4E3, 1.13, 0.58, "Bravura")], ["whole"]),
    ("SMuFL 二分休止符 U+E4E4", [char(0xE4E4, 1.13, 0.58, "Bravura")], ["half"]),
    ("SMuFL 四分休止符 U+E4E5", [char(0xE4E5, 1.08, 2.99, "Bravura")], ["quarter"]),
    ("SMuFL 八分休止符 U+E4E6", [char(0xE4E6, 0.99, 1.70, "Bravura")], ["eighth"]),
    ("SMuFL 十六分休止符 U+E4E7", [char(0xE4E7, 1.28, 2.72, "Bravura")], ["16th"]),
    ("字重不同但码位相同（Leland）", [char(0xE4E4, 1.13, 0.58, "Leland")], ["half"]),
    # 字体名被导出器改名/加子集前缀时，PUA 码位本身就是证据
    ("字体名认不出、但码位是 PUA", [char(0xE4E3, 1.13, 0.58, "ABCDEF+Songti")], ["whole"]),
    # ---- Unicode 音乐符号区（老导出器）----
    ("Unicode 全休止符 U+1D13B", [char(0x1D13B, 1.13, 0.58, "Bravura")], ["whole"]),
    ("Unicode 四分休止符 U+1D13D", [char(0x1D13D, 1.08, 2.99, "Emmentaler")], ["quarter"]),
    # ---- Guitar Pro 5 的私有 ASCII 布局 ----
    ("GP5 四分休止符 'P'", [char(0x50, 1.08, 2.99, "Guitar-Pro-5")], ["quarter"]),
    ("GP5 八分休止符 'Q'", [char(0x51, 0.99, 1.70, "GuitarPro5")], ["eighth"]),
    # ---- 反例 ----
    ("普通字体的字母 P 不是休止符", [char(0x50, 1.08, 2.99, "Helvetica")], []),
    ("普通字体的字母 Q 不是休止符", [char(0x51, 0.99, 1.70, "Arial")], []),
    ("音乐字体里的数字 5 不是休止符", [char(0x35, 0.7, 1.4, "Guitar-Pro-5")], []),
    ("太宽的字形（不是休止符）", [char(0xE4E3, 2.4, 0.58, "Bravura")], []),
    ("太薄的字形（谱线/连音线）", [char(0xE4E4, 1.13, 0.30, "Bravura")], []),
    ("跑到谱表外很远的字形", [char(0xE4E3, 1.13, 0.58, "Bravura", cy=YS[-1] + 4 * SPACING)], []),
]


def main() -> int:
    print("== 休止符字形码位 ==")
    bad = 0
    for desc, chars, want in CASES:
        got = [g.duration for g in detect_rests(chars, STAFF)]
        ok = got == want
        bad += 0 if ok else 1
        print(f"  {'PASS' if ok else 'FAIL'}  {desc:<34} 期望 {want} 实得 {got}")
    print()
    if bad:
        print(f"{bad} 项失败")
        return 1
    print(f"全部通过（{len(CASES)} 用例）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
