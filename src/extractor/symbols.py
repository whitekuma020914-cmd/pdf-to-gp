"""符号识别：把文字层里的字符绑定成"第几弦第几品"。

这一步是整个 A 类方案的核心。因为品位数字是真正的文字对象，
我们拿到的不只是"这里有个 7"，而是"这里有个 7，用的是 Helvetica-Bold 9.5pt，
基线在 (x, y)，外框是 (x0,y0,x1,y1)" —— 比任何 OMR 都确定。

真正需要动脑子的只有三件事：
  1. 两位数品位是两个字符，要按间距判断能不能合并
  2. 同一 x 上的多个数字构成和弦
  3. 数字之间的 h / p / / / ~ 是技巧标记，要挂到正确的音上
"""
from __future__ import annotations

from dataclasses import dataclass

from scoreir.model import DUR_TICKS

from .layout import Blob, Seg, TabStaff
# 字符 / 字体判定 / 谱号区都沉到了 text.py：layout 判"是不是 TAB 谱表"也要用，
# 而 symbols 依赖 layout，若留在这一层就会形成循环导入。
from .text import CLEF_ZONE, DIGITS, Char, is_music_font

# 品位值上限：任何常见弦乐器（电吉他 24、贝斯 24、尤克里里 12）的品位都不会
# 超过这个数，超过说明两个紧贴的数字是相邻两个音，被误并成了两位数。
MAX_FRET = 30

# 谱面里出现在弦线区域的普通字母，基本都是技巧标记
TECH_CHARS = {
    "h": "hammer_on",
    "p": "pull_off",
    "s": "slide",
    "/": "slide_up",
    "\\": "slide_down",
    "~": "vibrato",
    "b": "bend",
    "r": "release",
    "t": "tap",
    "v": "vibrato",
    "x": "dead_note",
}

# --------------------------------------------------------------------------- #
# 休止符
# --------------------------------------------------------------------------- #
# 休止符在 PDF 里几乎不会以"数字"形式出现，只有两种可能：
#   a) 音乐字体（Bravura / Maestro / Leland …）的 SMuFL 码位，MuseScore、
#      LilyPond、Dorico 导出的 PDF 都是这种；
#   b) 刻谱软件自带字体的私有 ASCII 布局，Guitar Pro 5 就是典型：0x50='P'
#      画的是四分休止符。所以**必须连字体名一起判断** —— 0x50 在普通字体里
#      是字母 P，单看码位会把歌词当休止符。
# SMuFL 私有区码位（U+E4E3..）——Bravura / Leland / Petaluma 这一系都用这个布局，
# MuseScore 4、Dorico、以及 alphaTab 渲染的谱面都在这里。
# 尺寸来自对 Bravura.otf 的实测（见 README「门限依据」）：
#   restWhole  U+E4E3  282×144（1.13 sp × 0.58 sp，挂在弦线下沿）
#   restHalf   U+E4E4  282×144（坐在弦线上沿）
#   restQuarter U+E4E5 269×748（1.08 sp × 2.99 sp）
SMUFL_PUA_RESTS = {
    0xE4E3: "whole",
    0xE4E4: "half",
    0xE4E5: "quarter",
    0xE4E6: "eighth",
    0xE4E7: "16th",
    0xE4E8: "32nd",
    0xE4E9: "64th",
    0xE4EA: "128th",
}
# Unicode「音乐符号」区的码位（U+1D13B..）——老一些的导出器（LilyPond 系、
# 某些 MuseScore 3 版本）走这一路。两套都要认，缺一套就会整份谱漏休止符。
SMUFL_UC_RESTS = {
    0x1D13B: "whole",
    0x1D13C: "half",
    0x1D13D: "quarter",
    0x1D13E: "eighth",
    0x1D13F: "16th",
    0x1D140: "32nd",
}
SMUFL_RESTS = {**SMUFL_PUA_RESTS, **SMUFL_UC_RESTS}
# Guitar Pro 5 私有 ASCII 布局：只有四分及更短的休止符，
# 全休止/二分休止在 GP 里是**矩形**而不是字形（下一步走几何路径识别）。
GP5_RESTS = {
    0x50: "quarter",  # 'P'
    0x51: "eighth",  # 'Q'
    0x52: "16th",  # 'R'
    0x53: "32nd",  # 'S'
    0x54: "64th",  # 'T'  (IR 无 64 分，会落到下面的过滤)
}

# SMuFL 符头码位 —— 这是"这个音多长"的**直接答案**，不用从符干符梁猜。
#   U+E0A2 noteheadWhole（全音符，空心）
#   U+E0A3 noteheadHalf （二分，空心）
#   U+E0A4 noteheadBlack（四分及更短；黑符头在八分/十六分里也照用，
#                        所以只能确认"至少是四分"，更短要靠符梁数）
# 只读空心那两个就能解决一大类错：TAB 行只有数字时，二分音符和四分音符
# 在 TAB 上长得一模一样（都没符干），只能去上方五线谱看符头是不是空心的。
NOTEHEAD_TICKS = {
    0xE0A2: ("whole", 4),
    0xE0A3: ("half", 2),
    0xE0A4: ("black", 1),
}


@dataclass
class FretToken:
    """一个完整品位数字（可能由 1~2 个字符组成）。"""

    text: str
    x0: float
    x1: float
    y0: float
    y1: float
    chars: list[Char]

    @property
    def cx(self) -> float:
        return (self.x0 + self.x1) / 2

    @property
    def cy(self) -> float:
        return (self.y0 + self.y1) / 2


def chars_in_staff(chars: list[Char], staff: TabStaff) -> list[Char]:
    """只保留落在谱表内的字符。

    谱号 "TAB" 和左侧弦名必须排除，但它们恰好占据第一拍附近的空间。
    所以不能用"整段 x 区间一刀切"——那会把第一拍的品位数字一起砍掉。
    正确的判据是：**谱号区里的字母是谱号，数字是音符**。
    """
    lo = staff.x0 + 4
    clef_edge = staff.x0 + CLEF_ZONE
    keep: list[Char] = []
    for ch in chars:
        c = ch.c.strip()
        if not c:
            continue
        if not (lo <= ch.cx <= staff.x1 + 2):
            continue
        if ch.cx < clef_edge and not DIGITS.match(c) and c.lower() != "x":
            continue
        if not (staff.y_top - staff.spacing * 0.7 <= ch.cy <= staff.y_bottom + staff.spacing * 0.7):
            continue
        keep.append(ch)
    return keep


def merge_digits(chars: list[Char]) -> list[FretToken]:
    """把水平相邻的数字字符合并成多位数（例：1 与 2 -> 12）。

    判定：间隙 <= 0.32 * 字号，且两个字符的纵向重叠 > 60%。
    后者能防止把上下相邻两弦的数字误并。
    """
    digits = sorted([c for c in chars if DIGITS.match(c.c)], key=lambda c: (c.y0, c.x0))
    # 滑音的起点品位会额外画一个**小号数字**（例：《飞鱼转身》Bass m116 的
    # `4↗5`，起点 4 是 size 5、终点 5 是 size 7）。它不是独立的音，只说明
    # 从哪一品滑过来；当成音会让小节凭空多出 240 tick。用本谱表字号的中位数
    # 做基准滤掉偏小的标注（整条谱表都是小字号时中位数也小，不会误杀）。
    if len(digits) >= 4:
        sizes = sorted(c.size for c in digits)
        ref_size = sizes[len(sizes) // 2]
        digits = [c for c in digits if c.size >= ref_size * 0.8]
    # 非数字字符（h / p / ~ 等技巧标记）如果夹在两个数字中间，
    # 说明它们属于两个不同的音，绝不能被合并成一个"品位"。
    # 音乐字体的字符不算：它们画的是符号（例如 GP5 里 'P' 是四分休止符），
    # 当成"中间夹了东西"会白白切断合法的两位数品位。
    blockers = [
        c
        for c in chars
        if not DIGITS.match(c.c) and c.c.strip() and not is_music_font(c.font)
    ]
    used = [False] * len(digits)
    tokens: list[FretToken] = []

    for i, base in enumerate(digits):
        if used[i]:
            continue
        group = [base]
        used[i] = True
        cur = base
        while len(group) < 2:  # 品位最多两位数，这条硬约束能挡掉大量误合并
            nxt = None
            for j, cand in enumerate(digits):
                if used[j]:
                    continue
                gap = cand.x0 - cur.x1
                # 合并阈值必须极窄：真正的两位数品位，两个数字是**紧贴**排的
                # （字距 ≈ 0，gap/size ≤ 0.08，实测 Lovesong/帽子戏法/狗尿馆三份谱
                # 都是 gap≈0 或轻微重叠）；而两个**相邻的独立品位**（尤其十六分
                # 三连音那种密集段落）数字间 gap 小到 0.15~0.30 倍字号，旧阈值
                # 0.36 会把它们误并成两位数（实测狗尿馆 m33 爬音阶 8/7 被并成
                # "87"、9/10 被并成 "91"）。收紧到 0.12，落在「真两位数 0.08」和
                # 「独立品位 0.15」之间的安全空隙里。
                if gap > 0.12 * max(cur.size, cand.size) or gap < -1.0:
                    continue
                # 纵向必须基本同一行
                overlap = min(cur.y1, cand.y1) - max(cur.y0, cand.y0)
                h = min(cur.y1 - cur.y0, cand.y1 - cand.y0)
                if h <= 0 or overlap / h < 0.6:
                    continue
                # 中间夹了别的字形 -> 不是同一个数
                if any(cur.x1 - 0.5 <= b.cx <= cand.x0 + 0.5 for b in blockers):
                    continue
                # 品位值合理性兜底：两个数字即使紧贴（gap≈0），若拼出的值超过
                # 任何弦乐器品位上限（电吉他 24、贝斯 24、无品可更高但记谱罕超 30），
                # 就说明它们其实是**相邻两个音**的数字恰好挤在一起，不是同一个
                # 两位数品位。实测狗尿馆 m33 爬音阶到 9→10 时，"9" 和 "10" 的十位
                # "1" 紧贴（gap=0），不挡就会被并成不存在的品位 "91"，连锁把
                # "10" 拆成孤儿 "0"+"1"。这里拒绝 > 上限的合并，让 "9" 独立、
                # "1" 去和后面的 "0" 拼成合法的 "10"。
                if int("".join(c.c for c in group) + cand.c) > MAX_FRET:
                    continue
                nxt = (j, cand)
                break
            if not nxt:
                break
            j, cand = nxt
            group.append(cand)
            used[j] = True
            cur = cand
        tokens.append(
            FretToken(
                text="".join(c.c for c in group),
                x0=min(c.x0 for c in group),
                x1=max(c.x1 for c in group),
                y0=min(c.y0 for c in group),
                y1=max(c.y1 for c in group),
                chars=group,
            )
        )

    # 独立的 x = 闷音/死音，本身就是一个"音"，坐标和品位数字同等对待。
    #
    # 注意：x **永远**是独立音，没有「数字 + x 技巧」这种记法需要排除 ——
    # ① `attach_techniques` 里 `sym == "x"` 已经 `continue`（x 不作为技巧挂载）；
    # ② Guitar Pro 的「闷音 + 非零品位」（dead note with fret，如「X14」按 14 品
    #    闷掉）在 PDF 里记成「X 记号 + 品位数字」，X 和数字紧邻是**常态**（闷音
    #    和弦的一列），不是技巧后缀。
    # 旧代码的 `glued` 判据（x 紧贴数字右侧 = 技巧）会把闷音和弦里的 X 全部
    # 误杀（实测守门员 Bass「5 X 5」、电动少女 Clean Guitar 的 56 个闷音和弦）。
    for ch in [c for c in chars if c.c.strip().lower() == "x"]:
        tokens.append(FretToken(text="x", x0=ch.x0, x1=ch.x1, y0=ch.y0, y1=ch.y1, chars=[ch]))
    return tokens


def assign_strings(tokens: list[FretToken], staff: TabStaff) -> list[tuple[int, FretToken, float]]:
    """按 y 坐标把记号挂到最近的弦线上，返回 (弦号, token, 偏离量)。

    品位数字是**贴弦线**的：数字中心落在弦线上（实测距首弦 +0.44~+0.60pt），
    绝不会飘到首弦线**上方**。而小节号（TimesNewRoman 正体，画在首弦上方约
    0.6 个弦距）恰好落在首弦上方 3.7pt —— 当弦距较小时（飞鱼转身 spacing 6.38、
    tol=3.96），这个「上方偏移」会落进 `tol` 里，小节号被误绑成「弦 1 品位」，
    整小节凭空多一个音（实测飞鱼转身 200 小节几乎全溢出 2400/1920）。

    所以加一条硬边界：token 中心不得高于首弦线超过 0.3 个弦距。物理上品位
    数字贴弦线，首弦品位数字中心最差也只略低于首弦线；首弦上方的数字一律是
    元数据（小节号/连音标记），不可能是品位。
    """
    tol = staff.spacing * 0.62
    min_y = staff.y_top - staff.spacing * 0.3
    out = []
    for t in tokens:
        if t.cy < min_y:
            continue
        best_s, best_d = 0, 1e9
        for idx, y in enumerate(staff.ys):
            d = abs(t.cy - y)
            if d < best_d:
                best_s, best_d = idx + 1, d
        if best_d <= tol:
            out.append((best_s, t, best_d))
    return out


def cluster_columns(items: list[tuple[int, FretToken, float]], tol_ratio: float = 0.55) -> list[dict]:
    """按 x 聚成"拍列"。同一列内不同弦 = 和弦。"""
    if not items:
        return []
    sized = sorted(items, key=lambda it: it[1].cx)
    cols: list[dict] = []
    for s, t, d in sized:
        tol = tol_ratio * max(c.size for c in t.chars)
        if cols and abs(t.cx - cols[-1]["x"]) <= tol:
            cols[-1]["notes"].append((s, t, d))
            cols[-1]["x"] = sum(n[1].cx for n in cols[-1]["notes"]) / len(cols[-1]["notes"])
        else:
            cols.append({"x": t.cx, "notes": [(s, t, d)]})
    return cols


# 记法约定决定标记归谁：h/p/s 写在"来源音"后面、作用于"目标音"，
# 与 Guitar Pro 的 h/p 字段语义一致；而 ~ 揉弦就写在被揉的那个音后面，归属左侧。
ATTACH_LEFT = {"vibrato", "dead_note"}


def _nearest(columns: list[dict], x: float, to_right: bool, span: float = 30.0) -> int | None:
    best, best_dx = None, span
    for i, col in enumerate(columns):
        dx = (col["x"] - x) if to_right else (x - col["x"])
        if 0 < dx < best_dx:
            best, best_dx = i, dx
    return best


def attach_techniques(chars: list[Char], columns: list[dict], staff: TabStaff) -> dict[int, list[str]]:
    """把 h / p / s / ~ 挂到正确的音上。"""
    res: dict[int, list[str]] = {}
    if not columns:
        return res
    for tc in chars:
        # 音乐字体的字符是**符号**，不是字母：GP5 里 'P' 是四分休止符，
        # 'Q' 是八分休止符。不排掉就会把休止符当成 p（勾弦）挂到旁边的音上。
        if is_music_font(tc.font):
            continue
        sym = tc.c.strip().lower()
        if sym not in TECH_CHARS or sym == "x":
            continue
        name = TECH_CHARS[sym]
        prefer_right = name not in ATTACH_LEFT
        idx = _nearest(columns, tc.cx, to_right=prefer_right) if prefer_right else _nearest(
            columns, tc.cx, to_right=False
        )
        if idx is None:  # 主方向没有邻居就退到另一侧，避免标记丢失
            idx = _nearest(columns, tc.cx, to_right=not prefer_right)
        if idx is None:
            continue
        res.setdefault(idx, []).append(name)
    return res


@dataclass
class RestGlyph:
    """谱面上真实画出来的一个休止符。"""

    duration: str
    ticks: int
    x0: float
    y0: float
    x1: float
    y1: float
    confidence: float
    font: str = ""
    origin: str = "glyph"  # glyph=音乐字体字形 | rect=矢量矩形

    @property
    def cx(self) -> float:
        return (self.x0 + self.x1) / 2

    @property
    def cy(self) -> float:
        return (self.y0 + self.y1) / 2


@dataclass
class TripletMark:
    """谱面上一个三连音「3」连音标记。

    三连音在纯 TAB 里的记法：3 个等时值的音被符梁连起来，梁上方（或下方）
    画一个「3」，表示这 3 个音占 2 个单位时值。这个标记的 x 位置落在 3 个音
    的正中间，y 位置在谱表**上方**（品位数字是贴弦线的，绝不会飘到谱表上方）。
    """

    cx: float
    cy: float
    confidence: float = 0.8


def _is_italic(font: str) -> bool:
    """字体名是否斜体（italic / oblique）。

    三连音 tuplet 数字在 Guitar Pro / MuseScore 导出里是**斜体**；而小节号、
    品位数字、拍号这些「谱面元数据」都是正体。斜体是区分「连音标记 vs 小节号」
    最可靠的信号 —— 真稿（グッドバイ）里三连音「3」全是 TimesNewRomanItalic，
    误报源（帽子戏法小节号）全是 TimesNewRomanRegular。
    """
    f = font.lower()
    return "italic" in f or "oblique" in f


def detect_triplets(chars: list[Char], staff: TabStaff) -> list[TripletMark]:
    """识别三连音「3」标记。

    判据（都指向「这不是品位数字、也不是小节号，而是连音标记」）：
    1. 是独立的「3」数字（DIGITS 匹配且 c == '3'）；
    2. 落在谱表**上方**（cy < staff.y_top，且离首弦线至少 0.5 弦距）—— 品位
       数字贴弦线，连音标记飘在梁上方，两者 y 差出一个量级；
    3. 字体是**斜体**（italic/oblique）—— 这是核心信号。小节号、品位、拍号
       都是正体，只有连音标记用斜体（Guitar Pro / MuseScore 导出惯例）。

    真稿标定（グッドバイ.pdf p3）：三连音「3」= TimesNewRomanItalic size 9.0，
    比品位数字（7.0）**大**；而帽子戏法里误报的小节号「3」= TimesNewRomanRegular
    size 8.5。所以「字号更小」这条旧假设是错的、已删除；斜体 + 谱表上方两条
    足够把小节号（正体）和品位（贴弦线）都挡掉。

    另一个关键：标记离所属谱表 y_top 的距离稳定在 6×spacing 左右（真稿实测
    5.9~6.6×），而相邻一行谱表的 y_top 间隔约 13×spacing。所以「谱表上方」
    不能是「无限远的上方」—— 不加上界，下方谱表会把**上方所有行**的三连音
    标记都收进来（`cy < y_top` 对更靠下的谱表天然成立）。加 `cy > y_top - 8*spacing`
    上界，只收「紧邻本谱表上方」的标记。
    """
    marks: list[TripletMark] = []
    for c in chars:
        if c.c != "3":
            continue
        # 在谱表上方一段有限距离内：至少离首弦线 0.5 弦距（排除贴线品位），
        # 且不超过 8 弦距（排除更上方别的谱表的标记）。
        if not (staff.y_top - 8 * staff.spacing < c.cy < staff.y_top - 0.5 * staff.spacing):
            continue
        # 连音标记是斜体；小节号/品位/拍号都是正体，直接排除
        if not _is_italic(c.font):
            continue
        marks.append(TripletMark(cx=c.cx, cy=c.cy, confidence=0.85))
    return marks


def detect_rests(chars: list[Char], staff: TabStaff) -> list[RestGlyph]:
    """从文字层里挑出休止符字形。

    判据是「字体 + 码位」，不是形状 —— 休止符的轮廓随字体千变万化，
    但"哪种字体、哪个码位是休止符"是确定的。再做一道几何体检挡住误判：
    休止符一定是**窄而高、落在谱表中线附近**的字形。
    """
    out: list[RestGlyph] = []
    for ch in chars:
        s = ch.c.strip()
        if not s:
            continue
        cp = ord(s[0])
        is_music_font_char = is_music_font(ch.font)

        dur = SMUFL_RESTS.get(cp)
        if dur is None and is_music_font_char:
            dur = GP5_RESTS.get(cp)
        if dur is None or dur not in DUR_TICKS:
            continue

        w = ch.width
        h = ch.y1 - ch.y0
        if w > staff.spacing * 1.8 or h < staff.spacing * 0.5:
            continue
        if not (staff.y_top - staff.spacing <= ch.cy <= staff.y_bottom + staff.spacing):
            continue

        out.append(
            RestGlyph(
                duration=dur,
                ticks=DUR_TICKS[dur],
                x0=ch.x0,
                y0=ch.y0,
                x1=ch.x1,
                y1=ch.y1,
                # SMuFL 码位是标准答案，可信度高；字体私有布局留一点余地
                confidence=0.96 if cp in SMUFL_RESTS else 0.9,
                font=ch.font,
                origin="glyph",
            )
        )
    return out


@dataclass
class NoteHead:
    """五线谱上的一个符头（只用来定时值，不参与音高识别）。

    x 是符头中心 —— 实测它和 TAB 数字的中心对齐到 1pt 以内，所以靠 x 就能
    把"这个数字对应哪个符头"对上，不需要再做纵向匹配。
    """

    x: float
    y: float
    kind: str  # whole / half / black
    quarters: int  # 1 / 2 / 4 个四分音符
    page: int = 0


def detect_noteheads(chars: list[Char], page_no: int = 0) -> list[NoteHead]:
    """从音乐字体字形里认符头。

    只认 SMuFL 符头码位。空心的两个（全音符/二分）直接给出时值，这是
    纯数字 TAB 里唯一能区分"四分还是二分"的证据 —— TAB 上两者都没有符干。
    """
    out: list[NoteHead] = []
    for ch in chars:
        if not is_music_font(ch.font):
            continue
        s = ch.c.strip()
        if not s:
            continue
        hit = NOTEHEAD_TICKS.get(ord(s[0]))
        if hit is None:
            continue
        kind, quarters = hit
        out.append(
            NoteHead(x=ch.cx, y=ch.cy, kind=kind, quarters=quarters, page=page_no)
        )
    return out


# --------------------------------------------------------------------------- #
# 附点（augmentation dot）
# --------------------------------------------------------------------------- #
# SMuFL U+E1E7 augmentationDot。附点加在音符右侧，把时值 ×1.5：
#   附点八分 = 240 × 1.5 = 360，附点四分 = 480 × 1.5 = 720 ……
# 纯数字 TAB 里，附点会画在**谱表内音符右侧**或**谱表下方符梁附近**
# （实测《帽子戏法》Guitar I m31 的附点八分画在 TAB 末弦下方 12pt 处），
# 位置比五线谱里的附点低得多 —— 五线谱附点挂在符头右侧（符头在谱表上方），
# TAB 附点则跟着符干朝下落到末弦下方。所以判据要**按谱表**过滤：只收落在
# 「谱表内（上下 0.8 弦距）或末弦下方（0~30pt，符梁带）」的附点，别把上方
# 五线谱的附点算进来（那会同时把五线谱和 TAB 的音都 ×1.5，时值翻倍）。
DOT_CP = 0xE1E7  # SMuFL augmentationDot
DOT_BAND_BELOW = 30.0  # 谱表末弦下方允许的附点距离（pt，跟着符干朝下的附点）


def detect_dots(chars: list[Char], staff: TabStaff) -> list[float]:
    """识别附点，返回每个附点的 x（用于把时值 ×1.5）。

    附点只跟「它右侧贴着的那根符干/符头」对应，但 TAB 数字在谱表内、附点
    可能落在谱表下方符梁带 —— 所以这里只按 x 返回，纵向归属交给调用方按
    「离哪个音符 x 最近」来对。判据收窄到「音乐字体 + U+E1E7 + 落在谱表附近
    垂直带内」，排除上方五线谱的附点。
    """
    out: list[float] = []
    for ch in chars:
        if not is_music_font(ch.font):
            continue
        s = ch.c.strip()
        if not s or ord(s[0]) != DOT_CP:
            continue
        # 纵向：谱表内（上 0.8 弦距）或末弦下方 0~30pt（符梁带）。上方五线谱的
        # 附点在首弦上方很远（几十到上百 pt），直接被挡掉。
        if not (
            staff.y_top - staff.spacing * 0.8
            <= ch.cy
            <= staff.y_bottom + DOT_BAND_BELOW
        ):
            continue
        out.append(ch.cx)
    return sorted(out)


# 图形附点（augmentation dot 画成填充小圆，而非 SMuFL U+E1E7 字形）
# --------------------------------------------------------------------------- #
# 有些谱（如《01 狗尿馆》）的附点是**填充小圆 blob**（w≈2.57、h≈2.57、curved），
# 不是音乐字体字形 —— `detect_dots` 走字符那条路一条都收不到。附点画在五线谱
# 符头右侧（符干朝上时），纵向落在「TAB 上方符梁带」内。判据：小圆（宽高都
# 在 1.5~4pt 且近方形）、curved、落在谱表上方的五线谱符头带内。
DOT_BLOB_WH = (1.5, 4.0)  # 图形附点的外接框宽/高（pt），符头是 7.6×6.4，靠尺寸区分


def detect_dot_blobs(blobs: list[Blob], staff: TabStaff) -> list[float]:
    """识别画成填充小圆的附点，返回每个附点的 x。

    附点是小圆（w≈h≈2.5），符头是大椭圆（w≈7.6、h≈6.4），两者都 curved，但尺寸
    差一倍以上，用 `DOT_BLOB_WH` 上限 4pt 干净分开。纵向只收「TAB 上方符梁带」
    （五线谱符头带），和符梁的 BEAM_BAND 一致 —— 附点跟着符头走，符头在哪附点
    就在哪。x 归属到哪个音符（附点在音符右侧 0~1.2 弦距内才 ×1.5）交给调用方，
    与字符附点同一套逻辑。
    """
    out: list[float] = []
    lo = staff.y_top - 72.0  # 与 BEAM_BAND[1] 一致（五线谱符头带下界）
    hi = staff.y_top - 3.0   # 与 BEAM_BAND[0] 一致
    for b in blobs:
        if not b.curved:
            continue
        if not (DOT_BLOB_WH[0] <= b.width <= DOT_BLOB_WH[1]):
            continue
        if not (DOT_BLOB_WH[0] <= b.height <= DOT_BLOB_WH[1]):
            continue
        if not (lo <= b.cy <= hi):
            continue
        out.append(b.cx)
    return sorted(out)


# 图形符尾（flag：八分/十六分单音的弯曲旗，画成填充块而非符梁）
# --------------------------------------------------------------------------- #
# 有些谱（如《01 狗尿馆》奇数小节）的「附点八分单音」不是用符梁连的，而是
# 符干末端挂一个**弯曲符尾旗**（flag）。它在 blob 里是「符干 + 旗」的竖长曲线块
# （w≈6.8、h≈21），和符头（w≈7.6、h≈6.4，扁椭圆）比，高度差 3 倍。`beam_levels`
# 只认符梁、`detect_dot_blobs` 只认附点，都漏掉它 → 符尾八分被读成「无梁 = 四分」。
FLAG_BLOB_H = (14.0, 26.0)  # 符尾块高（pt），符头 6.4 / 符尾 18~23，取中间分界
FLAG_BLOB_W = (4.0, 10.0)   # 符尾块宽（pt），排除谱号区 w≈17.7 的高弧
# 单符尾（八分）vs 双符尾（十六分）的**宽度**分界。实测《01 狗尿馆》：单符尾
# w≈6.41~6.80（两种刻谱风格），双符尾 w≈7.18~7.65 —— 双旗是两根弯曲旗横向错开
# 叠放，外接框比单旗宽约 0.4~1.2pt。7.0 落在 6.80 和 7.18 之间，干净分开。
# 不能用高度区分：符尾 blob 是「符干 + 旗」合并块，高度受符干长度（音高）影响，
# 八分低音（符干朝上、旗离符头远）也能测出 h≈21，和双旗 h≈21 撞在一起。
FLAG_DOUBLE_W = 7.0


# SMuFL 符尾字形：GP（GPBravura）把单音八分/十六分的旗画成字符而非空心 blob。
# 实测《飞鱼转身》的八分单音是 U+E241（flag8thDown，size 17，画在符干末端），
# 现有 detect_flags 只认填充 blob，整类音全退化成四分（小节溢出 240）。
# Up/Down 成对列出：符干朝下用 Down、朝上用 Up，levels=1 八分 / 2 十六分。
FLAG_CHARS = {
    0xE240: 1,  # flag8thUp
    0xE241: 1,  # flag8thDown
    0xE242: 2,  # flag16thUp
    0xE243: 2,  # flag16thDown
}
# 字符符尾的纵向带：上方与 layout.BEAM_BAND(72) 对齐；下方给到末弦下 30pt
# （实测《飞鱼转身》八分旗在 y_bottom+16.8，宽 30 足够且不会碰到下一行谱表）。
FLAG_BAND_ABOVE = (3.0, 72.0)
FLAG_BAND_BELOW = 30.0


def detect_flag_chars(chars: list[Char], staff: TabStaff) -> list[tuple[float, int]]:
    """识别画成 SMuFL 字形的符尾，返回 (cx, levels)。

    纵向收两条带：符干朝上时的「TAB 上方带」和符干朝下时的「末弦下方带」。
    跨轨歧义（同一个 y 落在相邻谱表带内）交给调用方按「x 最近的音列」唯一
    分配解决，与附点同一套逻辑 —— 这里只管把候选符尾按码位/尺寸筛出来。
    """
    out: list[tuple[float, int]] = []
    for ch in chars:
        if not is_music_font(ch.font):
            continue
        cp = ord(ch.c)
        levels = FLAG_CHARS.get(cp)
        if levels is None:
            continue
        # GP 符尾字形是 17pt 左右；普通文字/技巧标记不会用这个码位，尺寸仅作
        # 宽松下限排除异常小字（避免把缩略谱的装饰符尾当正文）。
        if ch.size < 10.0:
            continue
        above = staff.y_top - FLAG_BAND_ABOVE[1] <= ch.cy <= staff.y_top - FLAG_BAND_ABOVE[0]
        below = staff.y_bottom + 3.0 <= ch.cy <= staff.y_bottom + FLAG_BAND_BELOW
        if not (above or below):
            continue
        out.append((ch.cx, levels))
    out.sort(key=lambda t: t[0])
    return out


def detect_flags(blobs: list[Blob], staff: TabStaff) -> list[tuple[float, int]]:
    """识别画成填充块的符尾（flag），返回 (x, levels)。

    levels = 1 单符尾（八分 240），2 双符尾（十六分 120）。符尾是「符干 + 弯曲旗」
    的竖长曲线块，符头是扁椭圆（h≈6.4），用高度 `FLAG_BLOB_H` 下界 14pt 干净分开。
    纵向只收「TAB 上方符梁带」（五线谱符头带）。返回的 x 是符尾块中心，调用方按
    「离哪个音符列最近」归属；双符尾宽度 ≥ FLAG_DOUBLE_W，判十六分。
    """
    out: list[tuple[float, int]] = []
    lo = staff.y_top - 72.0
    hi = staff.y_top - 3.0
    for b in blobs:
        if not b.curved:
            continue
        if not (FLAG_BLOB_W[0] <= b.width <= FLAG_BLOB_W[1]):
            continue
        if not (FLAG_BLOB_H[0] <= b.height <= FLAG_BLOB_H[1]):
            continue
        if not (lo <= b.cy <= hi):
            continue
        levels = 2 if b.width >= FLAG_DOUBLE_W else 1
        out.append((b.cx, levels))
    out.sort(key=lambda t: t[0])
    return out


# --------------------------------------------------------------------------- #
# 矩形休止符（全休止符 / 二分休止符）
# --------------------------------------------------------------------------- #
# 这两个在谱面上是**两个一模一样的实心小矩形**：
#   全休止符：矩形**挂在**某条弦线的下沿（顶边贴着线，往下落）
#   二分休止符：矩形**坐在**某条弦线的上沿（底边贴着线，往上长）
# 全谱唯一的形状差异就是"贴在线的哪一侧"，所以判据是「贴边方向」，不是形状，
# 也不依赖具体贴在第几条线上 —— 各家软件选的线不一样，但贴法是一致的。
#
# 这条路走的是**没有文字层**的情况（GP5 系打印稿、被转成轮廓的 PDF）。
# 有文字层时同一个符号通常是音乐字体的字形（SMuFL U+E4E3/E4E4），
# 走上面 detect_rests 的码位那一支更可靠 —— 两条路都留着，互不冲突。
REST_RECT_WIDTH = (0.6, 1.9)  # 单位：弦距。实测真值是 1.13（见下）
REST_RECT_HEIGHT = (0.20, 0.82)  # 实测真值是 0.58
REST_RECT_ASPECT = (1.5, 3.0)  # 实测真值是 1.96；符梁/连音线 1.93~3.97，靠这条挡掉一部分
REST_RECT_FLUSH = 0.12  # 贴线容差（单位：弦距）。实测真值 ≤0.04，留 3 倍余量
REST_RECT_AMBIGUOUS = 0.12  # 两种解释差不到这个量，判为歧义，宁可不认


def _stem_crosses(stem: Seg, blob: Blob) -> bool:
    """符干是否穿进这个色块。

    这是排除**符梁**的辅助判据。主判据是宽度：实测符梁/连音线宽 2.0~3.0 弦距，
    休止符矩形只有 1.13；宽高比能再挡掉一部分（符梁 1.93~3.97，休止符 1.96）。

    横向容差只有 0.3pt，别放大：真实休止符矩形的左边缘**紧挨着**前一个音的符干，
    实测只隔 0.6pt。容差给到 1.0 就会把这个符干算成"穿过"，把正确的休止符丢掉 ——
    表现为某个小节的休止符凭空消失、后面的音全部提前。
    """
    sx = (stem.x0 + stem.x1) / 2
    if not (blob.x0 - 0.3 <= sx <= blob.x1 + 0.3):
        return False
    lo, hi = min(stem.y0, stem.y1), max(stem.y0, stem.y1)
    return lo <= blob.y1 + 1.0 and hi >= blob.y0 - 1.0


def detect_rect_rests(blobs: list[Blob], staff: TabStaff, stems: list[Seg] | None = None) -> list[RestGlyph]:
    """从填充色块里认全休止符 / 二分休止符。"""
    spacing = staff.spacing
    out: list[RestGlyph] = []
    for b in blobs:
        if not b.axis_aligned:
            continue  # 斜的填充四边形 = 斜符梁
        if b.fill_ratio < 0.8:
            continue  # 多边形远没填满外接框：形状根本不是矩形
        w, h = b.width, b.height
        if not (REST_RECT_WIDTH[0] * spacing <= w <= REST_RECT_WIDTH[1] * spacing):
            continue
        if not (REST_RECT_HEIGHT[0] * spacing <= h <= REST_RECT_HEIGHT[1] * spacing):
            continue
        if not (REST_RECT_ASPECT[0] <= w / max(h, 1e-6) <= REST_RECT_ASPECT[1]):
            continue
        if not (staff.y_top - 0.8 * spacing <= b.cy <= staff.y_bottom + 0.8 * spacing):
            continue
        if stems and any(_stem_crosses(s, b) for s in stems):
            continue

        hang = min(abs(b.y0 - y) for y in staff.ys)  # 顶边贴线 -> 全休止
        sit = min(abs(b.y1 - y) for y in staff.ys)  # 底边贴线 -> 二分休止
        tol = REST_RECT_FLUSH * spacing
        if min(hang, sit) > tol:
            continue  # 谁的边都不贴线：不是休止符

        kind: str | None
        if abs(hang - sit) < REST_RECT_AMBIGUOUS * spacing:
            kind = None  # 两种解释同时成立（薄片正好压在中线上），不猜
        else:
            kind = "whole" if hang < sit else "half"
        if kind is None:
            continue

        dur = kind
        dist = min(hang, sit)
        out.append(
            RestGlyph(
                duration=dur,
                ticks=DUR_TICKS[dur],
                x0=b.x0,
                y0=b.y0,
                x1=b.x1,
                y1=b.y1,
                # 几何判据不比码位判定：贴得越正越可信，但天花板压到 0.88
                confidence=0.88 if dist <= 0.10 * spacing else 0.78,
                font="",
                origin="rect",
            )
        )
    return out
