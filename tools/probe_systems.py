"""多轨成轨探针 —— 锁住 systems.py 的三条判据。

为什么必须单独一个探针：多轨装配错了**不会报错**，只会让小节号整体错位
（实测《帽子戏法》第 49 小节的变拍号在 IR 里成了第 197 小节）。这种错在
"音符都对、小节数也对"的统计里完全看不出来，只能用结构断言锁。

覆盖：
  A. 轨名归一（判据 2）：真稿的四种写法 + 四种必须拒绝的写法
  B. 系统分组（判据 1）：真实间隙分布 / 单谱表系统 / x 不齐
  C. 端到端：2 系统 × 2 轨、缺谱表补位、单谱表系统不误并轨（判据 3）

用法: python tools/probe_systems.py
"""
from __future__ import annotations

import sys
from pathlib import Path

import pymupdf

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from extractor import extract  # noqa: E402
from extractor.layout import StaffGeometry, TabStaff  # noqa: E402
from extractor.systems import (  # noqa: E402
    group_systems,
    normalize_label,
)

FAILS: list[str] = []


def check(name: str, got, want) -> None:
    ok = got == want
    print(f"  {'OK ' if ok else 'FAIL'} {name:<46} got={got!r} want={want!r}")
    if not ok:
        FAILS.append(name)


# --------------------------------------------------------------------------- #
# 合成谱
# --------------------------------------------------------------------------- #
def make_pdf(path: Path, layout: list[list[tuple[int, str | None]]]) -> Path:
    """按 `layout` 画一页多系统谱表。

    layout = [[(6, "L. Gtr."), (4, "B. Guit.")], [(6, "L. Gtr."), (4, None)]]
    每个系统一个子列表，子项是 (弦数, 轨名或 None)。
    """
    x0, width = 90.0, 420.0
    gap = 9.0
    doc = pymupdf.open()
    page = doc.new_page(width=600, height=760)
    y = 80.0
    for system in layout:
        top = y
        bottom = y
        for n, label in system:
            ys = [y + i * gap for i in range(n)]
            for ly in ys:
                page.draw_line((x0, ly), (x0 + width, ly), width=0.8)
            # 两小节：三条小节线（两端 + 中间）
            for bx in (x0, x0 + width / 2, x0 + width):
                page.draw_line((bx, ys[0]), (bx, ys[-1]), width=0.8)
            # 每小节四个四分音符：第 1/3 弦各两个，够填满 4/4
            for bar, bx in enumerate((x0, x0 + width / 2)):
                for k in range(2):
                    page.insert_text(
                        (bx + 18 + k * 60, ys[-1] + 2.5), "3",
                        fontsize=7.5, fontname="helv",
                    )
                    page.insert_text(
                        (bx + 18 + k * 60, ys[0] + 2.5), "5",
                        fontsize=7.5, fontname="helv",
                    )
            if label:
                # 真实 Guitar Pro 的轨名是竖排（rotate=90）
                page.insert_text(
                    (x0 - 22, ys[-1]), label, fontsize=10, fontname="helv",
                    rotate=90,
                )
            bottom = ys[-1]
            y = ys[-1] + 24.0
        # 系统之间留出比系统内大一倍以上的空白
        y = bottom + 90.0
    doc.save(str(path))
    doc.close()
    return path


def _geo(
    ys_top: float, n: int, x0: float = 30.0, x1: float = 550.0, spacing: float = 6.76
) -> StaffGeometry:
    """造一条谱表：弦距用真稿实测的 6.76（六弦高 33.8、四弦高 20.3）。"""
    ys = [ys_top + i * spacing for i in range(n)]
    return StaffGeometry(staff=TabStaff(page=1, ys=ys, x0=x0, x1=x1))


# --------------------------------------------------------------------------- #
# A. 轨名归一
# --------------------------------------------------------------------------- #
def run_labels() -> None:
    print("\nA. 轨名归一（判据 2）")
    cases = [
        ("L. Gtr.", ("gtr1", "Guitar I")),
        ("R. Gtr.", ("gtr2", "Guitar II")),
        ("B. Guit.", ("bass", "Bass")),
        ("Drs.", ("drums", "Drums")),
        ("Guitar II", ("gtr2", "Guitar II")),
        ("Guitar I", ("gtr1", "Guitar I")),
        ("Bass", ("bass", "Bass")),
        # 退化标签：导出器只把首字母写进文字层（实测 `B. ...`）
        ("B. ...", ("bass", "Bass")),
        ("L....", ("gtr1", "Guitar I")),
    ]
    for text, want in cases:
        check(f"{text!r}", normalize_label(text), want)

    rejects = [
        "E",        # 弦名（合成谱左侧竖排 E B G D A E）
        "B",        # 光秃秃一个字母 + 小写/无点，都不能认
        "b",
        "Intro",
        "F",
        "1/4",
        "Standard tuning",
        "",
    ]
    for text in rejects:
        check(f"拒绝 {text!r}", normalize_label(text), None)


# --------------------------------------------------------------------------- #
# B. 系统分组
# --------------------------------------------------------------------------- #
def run_grouping() -> None:
    print("\nB. 系统分组（判据 1）")
    # 真稿实测：系统内 17/26.1/24.8/26.1，系统间 73.8（弦距 6.76，谱表高 33.8）
    staves = [
        _geo(167.6, 6), _geo(218.4, 6), _geo(278.3, 4),
        _geo(372.4, 6), _geo(431.0, 6), _geo(491.0, 4),
    ]
    systems = group_systems(1, staves)
    check("6 条谱表 -> 2 个系统", [len(s.staves) for s in systems], [3, 3])

    # Lovesong 形态：每行一条谱表、间距均匀 63.5（谱表高只有 19.1）
    single = [_geo(100 + i * 82.6, 4) for i in range(8)]
    check(
        "单谱表系统（间距均匀）不合并",
        [len(s.staves) for s in group_systems(1, single)],
        [1] * 8,
    )

    # x 不齐 = 换栏/换系统（间距还略大于系统内的常态，但不是夸张的大）
    a = _geo(100, 6, x0=30, x1=300)
    b = _geo(100 + 33.8 + 46.2, 6, x0=330, x1=600)
    check("x 不齐 -> 两个系统", len(group_systems(1, [a, b])), 2)

    # 4 线贝斯（高 20.3）+ 六弦（高 33.8）混排：系统内间距 41.9 也不能拆
    mixed = [_geo(100, 6), _geo(100 + 33.8 + 41.9, 6)]
    check("系统内大间距（41.9）仍同系统", len(group_systems(1, mixed)), 1)


# --------------------------------------------------------------------------- #
# C. 端到端
# --------------------------------------------------------------------------- #
def run_end_to_end(tmp: Path) -> None:
    print("\nC. 端到端")

    # C1 2 系统 × 2 轨，标签只在第一个系统上
    p = make_pdf(
        tmp / "two_by_two.pdf",
        [
            [(6, "L. Gtr."), (4, "B. Guit.")],
            [(6, None), (4, None)],
        ],
    )
    sc = extract(p)
    check("C1 轨数", len(sc.tracks), 2)
    check("C1 轨名", [t.name for t in sc.tracks], ["Guitar I", "Bass"])
    check("C1 弦数", [len(t.tuning) for t in sc.tracks], [6, 4])
    # 2 系统 × 2 小节
    check("C1 每轨小节数", [len(t.measures) for t in sc.tracks], [4, 4])
    check(
        "C1 各轨小节号一致",
        [[m.index for m in t.measures] for t in sc.tracks],
        [[1, 2, 3, 4], [1, 2, 3, 4]],
    )
    check(
        "C1 无占位小节",
        [sum(1 for m in t.measures if m.placeholder) for t in sc.tracks],
        [0, 0],
    )

    # C2 第二个系统缺贝斯谱表 -> 贝斯补两个占位小节，吉他照常
    p = make_pdf(
        tmp / "missing_staff.pdf",
        [
            [(6, "L. Gtr."), (4, "B. Guit.")],
            [(6, None)],
        ],
    )
    sc = extract(p)
    check("C2 轨数", len(sc.tracks), 2)
    check("C2 每轨小节数仍一致", [len(t.measures) for t in sc.tracks], [4, 4])
    check(
        "C2 贝斯后两小节是占位",
        [m.placeholder for m in sc.tracks[1].measures],
        [False, False, True, True],
    )
    check(
        "C2 报了占位警告",
        any(i.code == "track_measures_placeholder" for i in sc.issues),
        True,
    )

    # C3 单谱表系统 × 3：不能变成 3 轨（Lovesong 形态）
    p = make_pdf(
        tmp / "single_staff.pdf",
        [
            [(4, None)],
            [(4, None)],
            [(4, None)],
        ],
    )
    sc = extract(p)
    check("C3 仍是 1 轨", len(sc.tracks), 1)
    check("C3 小节按阅读顺序累加", len(sc.tracks[0].measures), 6)

    # C4 单谱表 + 标签：一条轨也要认得名字
    p = make_pdf(tmp / "single_label.pdf", [[(4, "B. Guit.")], [(4, None)]])
    sc = extract(p)
    check("C4 轨数", len(sc.tracks), 1)
    check("C4 轨名", [t.name for t in sc.tracks], ["Bass"])


def main() -> int:
    import tempfile

    run_labels()
    run_grouping()
    with tempfile.TemporaryDirectory() as td:
        run_end_to_end(Path(td))

    print()
    if FAILS:
        print(f"失败 {len(FAILS)} 项：" + "、".join(FAILS))
        return 1
    print("全部通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
