"""拍号识别与传递。

为什么单列一个模块：拍号在真实导出稿里**不是文本 "4/4"**，而是两个上下叠放的
SMuFL 字形（U+E080..U+E089 = timeSig0..9，U+E08A = C，U+E08B = ¢）。并且只在
**全曲开头**和**每次变拍号处**画，其余小节沿用；变拍号处**每条谱表各画一次**
（总谱里 Gtr I / Gtr II / Bass / 鼓各一个），所以按谱表独立识别即可，不需要跨
谱表传递。所以"识别出一个标记"本身没有意义 —— 必须把"识别"和"沿阅读顺序传递"
放在一起做。

三道判据（都是量出来的，见 README）：

1. 分子与分母必须几乎同一个 x（拍号是**竖着叠**的，不是横着写的 "4/4"）
2. 上下间距 1–3.5 个弦距（实测 18pt 拍号 / 弦距 6.76 → 间距 9.0pt = 1.33）
3. 字号接近谱面正文（小节号、指法数字都明显更小 —— 这是排除小节号的关键，
   而小节号恰好也画在"小节左端"，只靠位置分不开）

文字层额外一条硬判据：**必须有斜杠**，理由见 `_slash_between()`。
"""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass

from scoreir.model import Issue, Score

from .layout import TabStaff
from .text import Char, is_music_font

# SMuFL 的 timeSig 码位：U+E080..U+E089 对应 0..9（Bravura / Leland / Petaluma 一致）
SMUFL_TIME_SIG = {0xE080 + i: i for i in range(10)}
# C（common time）/ ¢（cut time）是单字符，不配对
SMUFL_TIME_SIG_SYMBOL = {
    0xE08A: (4, 4),
    0xE08B: (2, 2),
}

Y_BAND_ABOVE = 50.0  # 拍号画在上方那条五线谱行里（实测距 TAB 首弦 21pt）
Y_BAND_BELOW = 10.0
X_TOL = 1.5  # 分子分母的 x 容差（实测同一 x）
SIZE_RATIO = 0.8  # 拍号字号 >= 正文 * 0.8

# 斜杠的几种写法：/ 全角／ 除号∕ 分数斜线⁄
SLASH_CHARS = {"/", "\u2215", "\u2044", "\uff0f"}


@dataclass
class TimeSigMark:
    """谱面上画出的一个拍号。x/y 是标记中心（用于归到某个小节的左端）。"""

    x: float
    y: float
    sig: tuple[int, int]
    source: str  # glyph（SMuFL 字形）| text（文字层数字）| symbol（C/¢）
    confidence: float

    def __str__(self) -> str:
        return f"{self.sig[0]}/{self.sig[1]}"


def body_size(chars: list[Char], staff: TabStaff) -> float:
    """谱表附近出现最多的字号 —— 用来区分"正文"和"注记"。

    真实稿里符头/谱号是 17pt，小节号 6pt、品位数字 7pt。拍号的字号必然跟谱号同级
    （排版上就是同一号字），所以拿众数当基准，比按弦距推一个阈值稳：弦距 6 的谱
    和 12 的谱，注记与正文的字号差是一样的，但绝对阈值会各自飘。
    """
    lo = staff.y_top - Y_BAND_ABOVE
    hi = staff.y_bottom + Y_BAND_BELOW
    sizes = [round(c.size, 1) for c in chars if lo <= c.cy <= hi and c.c.strip()]
    if not sizes:
        return staff.spacing * 1.5
    mode = Counter(sizes).most_common(1)[0][0]
    # 众数在"字符很少的页"上会退化成候选自己（比如整页只有两个拍号数字），
    # 那样任何字号都能通过。补一条排版下限：拍号的字号不可能比 1.5 个弦距还小 ——
    # 真实稿 17 / 弦距 6.38 = 2.66，而小节号只有 6（0.94 弦距）。
    return max(mode, staff.spacing * 1.5)


def _glyph_digit(ch: Char) -> int | None:
    """音乐字体里的 SMuFL timeSig 码位 -> 数字。

    同一字体里的 '0'..'9' 也可能是别的记号（指法、弦号），不认。
    """
    if not is_music_font(ch.font):
        return None
    return SMUFL_TIME_SIG.get(ord(ch.c))


def _text_digit(ch: Char, min_size: float) -> int | None:
    """文字层的数字。字号不够大的一律不当拍号：小节号、品位、弦号都在这条线下面。"""
    if is_music_font(ch.font):
        return None
    s = ch.c.strip()
    if not s.isdigit() or not 1 <= int(s) <= 9:
        return None
    if ch.size < min_size:
        return None
    return int(s)


def _horizontal_text_sigs(
    slashes: list[Char], digits: list[tuple[Char, int]]
) -> list[TimeSigMark]:
    """文字层写成横排 "n/m" 的拍号 —— 必须有斜杠，见 `SLASH_CHARS` 上方的说明。

    为什么非要斜杠：TAB 的一个和弦就是**同一 x 竖排几个品位数字**（真稿第 33
    小节第一个和弦是 2/1/2/0），x 相同、间距 1–2 个弦距、字号一致，跟"竖叠
    拍号"在几何上完全分不开。少了斜杠这条，整份总谱会读出成百上千个 9/9、7/9。
    """
    marks: list[TimeSigMark] = []
    for s in slashes:
        left: tuple[Char, int] | None = None
        right: tuple[Char, int] | None = None
        for ch, d in digits:
            if abs(ch.cy - s.cy) > max(s.size, ch.size) * 0.5:
                continue
            gap = s.cx - ch.cx  # 左数字为正，右数字为负
            if 0 < gap <= max(s.size, ch.size) * 1.2:
                if left is None or ch.cx > left[0].cx:
                    left = (ch, d)
            elif -max(s.size, ch.size) * 1.2 <= gap < 0:
                if right is None or ch.cx < right[0].cx:
                    right = (ch, d)
        if left is None or right is None:
            continue
        num, den = left[1], right[1]
        if not (1 <= num <= 32 and 1 <= den <= 16):
            continue
        marks.append(
            TimeSigMark(x=s.cx, y=s.cy, sig=(num, den), source="text", confidence=0.8)
        )
    return marks


def detect_time_sigs(chars: list[Char], staff: TabStaff) -> list[TimeSigMark]:
    """找出这一行谱表范围内所有拍号标记（不判断归属哪个小节）。

    两条路互不干扰：
      * 音乐字体 -> 竖叠的字形配对（真实稿唯一出现过的形式）
      * 文字层   -> 横排 "n/m"，必须带斜杠
    """
    lo = staff.y_top - Y_BAND_ABOVE
    hi = staff.y_bottom + Y_BAND_BELOW
    min_size = body_size(chars, staff) * SIZE_RATIO

    marks: list[TimeSigMark] = []
    glyphs: list[tuple[Char, int]] = []
    text_digits: list[tuple[Char, int]] = []
    slashes: list[Char] = []

    for ch in chars:
        if not (lo <= ch.cy <= hi):
            continue
        if not (staff.x0 - 4 <= ch.cx <= staff.x1 + 4):
            continue
        if not ch.c.strip():
            continue
        if is_music_font(ch.font) and ord(ch.c) in SMUFL_TIME_SIG_SYMBOL:
            marks.append(
                TimeSigMark(
                    x=ch.cx,
                    y=ch.cy,
                    sig=SMUFL_TIME_SIG_SYMBOL[ord(ch.c)],
                    source="symbol",
                    confidence=0.95,
                )
            )
            continue
        g = _glyph_digit(ch)
        if g is not None:
            glyphs.append((ch, g))
            continue
        t = _text_digit(ch, min_size)
        if t is not None:
            text_digits.append((ch, t))
            continue
        if ch.c.strip() in SLASH_CHARS:
            slashes.append(ch)

    # 上下配对：x 几乎相同、间距在 1–3.5 弦距、字号一致
    used: set[int] = set()
    for i, (a, na) in enumerate(glyphs):
        if i in used:
            continue
        best: tuple[float, int, int] | None = None
        for j, (b, nb) in enumerate(glyphs):
            if j == i or j in used:
                continue
            if abs(a.cx - b.cx) > X_TOL:
                continue
            dy = b.cy - a.cy
            if not (staff.spacing * 1.0 <= abs(dy) <= staff.spacing * 3.5):
                continue
            if abs(a.size - b.size) > 1.0:
                continue
            if best is None or abs(dy) < abs(best[0]):
                best = (dy, j, nb)
        if best is None:
            continue
        dy, j, nb = best
        b = glyphs[j][0]
        # y 小的是分子
        num, den = (na, nb) if dy > 0 else (nb, na)
        # 分母超过 16、分子超过 32 基本是误配（真实谱里没有）；0 更不可能
        if not (1 <= num <= 32 and 1 <= den <= 16):
            continue
        used.add(i)
        used.add(j)
        marks.append(
            TimeSigMark(
                x=(a.cx + b.cx) / 2,
                y=(a.cy + b.cy) / 2,
                sig=(num, den),
                source="glyph",
                confidence=0.95,
            )
        )

    text_mark = _horizontal_text_sigs(slashes, text_digits)
    marks.extend(text_mark)

    marks.sort(key=lambda m: m.x)
    return marks


def pick_mark(
    marks: list[TimeSigMark], mx0: float, mx1: float
) -> TimeSigMark | None:
    """在某个小节的**左端**找拍号。

    拍号只可能画在小节开头（右边界之前不会有）。范围同时用"绝对 40pt"和
    "小节宽度的 30%"两个上限：宽小节里 40pt 足够，窄小节里不会被下一个
    小节的标记误伤。
    """
    limit = min(0.3 * (mx1 - mx0), 40.0)
    cands = [m for m in marks if mx0 - 4 <= m.x <= mx0 + limit]
    if not cands:
        return None
    return min(cands, key=lambda m: abs(m.x - mx0))


def fill_time_signatures(score: Score) -> list[Issue]:
    """把识别到的拍号沿小节顺序传递下去，并重算整条时间轴。

    真实稿只在每页第一个系统画拍号，所以**没画的小节必须继承**。继承完之后
    `expected_ticks` 会变，`start_tick` 必须重算 —— 否则第一页 3/4、第二页
    4/4 的谱，第二页每个音都错位。
    """
    issues: list[Issue] = []
    cur: tuple[int, int] | None = None
    changes: list[str] = []
    sources: set[str] = set()

    for track in score.tracks:
        for m in track.measures:
            if m.time_sig_source != "default":
                if m.time_sig != cur:
                    changes.append(f"第 {m.index} 小节 {m.time_sig[0]}/{m.time_sig[1]}")
                    sources.add(m.time_sig_source)
                cur = m.time_sig
            elif cur is not None:
                m.time_sig = cur
                m.time_sig_source = "carried"

    # 时间轴重算：expected_ticks 已经跟着拍号变了
    for track in score.tracks:
        tick = 0
        for m in track.measures:
            m.start_tick = tick
            tick += m.expected_ticks

    if not changes:
        issues.append(
            Issue(
                code="time_signature_default",
                severity="warning",
                message=(
                    "谱面上没读到任何拍号标记，全曲按 4/4 处理；"
                    "若原谱是 3/4、6/8，所有小节的时值与时间轴都会错"
                ),
            )
        )
    else:
        issues.append(
            Issue(
                code="time_signature_detected",
                severity="info",
                message=(
                    f"识别到拍号变化 {len(changes)} 处（依据：{'/'.join(sorted(sources))}）："
                    + "，".join(changes[:8])
                    + ("…" if len(changes) > 8 else "")
                    + "；其余小节沿用前一拍号"
                ),
            )
        )

    # 一致性体检：拍号读错会立刻表现为"内容装不下"。这是唯一能在没有真稿
    # 对照时抓住误读的信号，所以不当 warning 静默掉。
    overflow: list[str] = []
    for track in score.tracks:
        for m in track.measures:
            if m.filled_ticks > m.expected_ticks:
                overflow.append(
                    f"第 {m.index} 小节 {m.filled_ticks}/{m.expected_ticks}"
                )
    if overflow:
        issues.append(
            Issue(
                code="measure_overflow",
                severity="warning",
                message=(
                    f"有 {len(overflow)} 个小节的内容超出拍号所允许的长度"
                    f"（{'，'.join(overflow[:6])}{'…' if len(overflow) > 6 else ''}）"
                    "—— 优先怀疑拍号识别错误"
                ),
            )
        )

    return issues
