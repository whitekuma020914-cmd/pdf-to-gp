"""文字层的最底层事实：字符对象、音乐字体判定、谱号区。

为什么单独一层：这组东西有两个下游，而它们的依赖方向是单向的 ——
  - `symbols`（品位数字、技巧标记）要用字体判定；
  - `layout`（谱表类型判定：这一组线是 TAB 还是标准五线谱）也要用。
`symbols` 已经依赖 `layout` 的 `Blob`/`Seg`/`TabStaff`，所以 `layout` 不能反过来
导入 `symbols`。把两边都要的东西沉到这里，依赖图才是无环的。
"""
from __future__ import annotations

import re
from dataclasses import dataclass

import pymupdf

DIGITS = re.compile(r"^[0-9]$")
# 谱号 "TAB" / 谱表左侧弦名所在的区域宽度。必须排除，否则会被当成音符，
# 但也不能一刀切整段 x 区间 —— 那会把第一拍的品位数字一起砍掉。
CLEF_ZONE = 30.0

# 音乐字体名（用于区分"谱面符号"与"歌词/标题"）。
# 有些导出器把休止符放在 ASCII 区（Guitar Pro 5 的 0x50='P' 就是四分休止符），
# 所以必须连字体名一起判断：单看码位会把歌词当休止符。
MUSIC_FONT_HINTS = (
    "bravura",
    "leland",
    "maestro",
    "petaluma",
    "emmentaler",
    "feta",
    "opus",
    "sonata",
    "guitar pro",
    "gp5",
)


def _canon(name: str) -> str:
    """压成纯字母数字："Guitar-Pro-5" / "GuitarPro5" / "ABCDEF+GuitarPro5" 都变成 guitarpro5。"""
    return "".join(c for c in name.lower() if c.isalnum())


MUSIC_FONT_HINTS_CANON = tuple(_canon(h) for h in MUSIC_FONT_HINTS)


def is_music_font(font: str) -> bool:
    """字体名是否是音乐字体。

    PDF 里同一个字体可能写成 "Guitar-Pro-5"、"GuitarPro5"、"Guitar_Pro_5"，
    子集化之后还会带 "ABCDEF+" 前缀。所以不能只把分隔符换成空格再比 ——
    那样 "GuitarPro5" 反而匹配不上 "guitar pro"。两边都压成纯字母数字再比。
    """
    f = "".join(c for c in font.lower() if c.isalnum())
    return any(h in f for h in MUSIC_FONT_HINTS_CANON)


@dataclass
class Char:
    c: str
    x0: float
    y0: float
    x1: float
    y1: float
    size: float
    font: str

    @property
    def cx(self) -> float:
        return (self.x0 + self.x1) / 2

    @property
    def cy(self) -> float:
        return (self.y0 + self.y1) / 2

    @property
    def width(self) -> float:
        return self.x1 - self.x0


def read_chars(page: pymupdf.Page) -> list[Char]:
    out: list[Char] = []
    for block in page.get_text("rawdict")["blocks"]:
        if block.get("type") != 0:
            continue
        for line in block["lines"]:
            for span in line["spans"]:
                for ch in span["chars"]:
                    b = ch["bbox"]
                    out.append(
                        Char(
                            c=ch["c"],
                            x0=b[0],
                            y0=b[1],
                            x1=b[2],
                            y1=b[3],
                            size=span["size"],
                            font=span.get("font", ""),
                        )
                    )
    return out
