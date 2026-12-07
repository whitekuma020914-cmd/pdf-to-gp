"""版式分析：从 PDF 的矢量绘图指令里还原谱表骨架。

关键发现（也是这类 PDF 好处理的原因）：TAB 谱的六根弦线在 PDF 里就是 6 条
矢量线段（有时是高度为 0 的填充矩形），小节线和符干是竖直线段，符梁是加粗线段。
都不需要图像识别，直接读绘图指令即可，坐标精度是亚像素级。
"""
from __future__ import annotations

from dataclasses import dataclass, field

import pymupdf

from .text import CLEF_ZONE, DIGITS, Char, is_music_font, read_chars

H_TOL = 0.8  # 判定"水平"的斜率容差（pt）
MIN_LINE_LEN = 40.0  # 弦线/小节线的最短长度
TAB_LINE_COUNTS = (6, 5, 4)  # 必须 6 在前：先试 4 会把六弦谱切成"四弦贝斯谱"


@dataclass
class Seg:
    x0: float
    y0: float
    x1: float
    y1: float
    width: float = 0.0
    is_fill: bool = False  # True = 填充图元（符梁等实心块），staff_lines 要排除

    @property
    def horizontal(self) -> bool:
        return abs(self.y1 - self.y0) <= H_TOL

    @property
    def vertical(self) -> bool:
        return abs(self.x1 - self.x0) <= H_TOL

    @property
    def length(self) -> float:
        return max(abs(self.x1 - self.x0), abs(self.y1 - self.y0))


@dataclass
class TabStaff:
    page: int
    ys: list[float]  # 六条弦线的 y，从上到下
    x0: float
    x1: float

    @property
    def string_count(self) -> int:
        return len(self.ys)

    @property
    def spacing(self) -> float:
        return (self.ys[-1] - self.ys[0]) / (len(self.ys) - 1)

    @property
    def height(self) -> float:
        return self.ys[-1] - self.ys[0]

    @property
    def y_top(self) -> float:
        return self.ys[0]

    @property
    def y_bottom(self) -> float:
        return self.ys[-1]


@dataclass
class Blob:
    """一个实心填充的色块（矩形，或填充成矩形外观的多边形）。

    为什么单独收集：全休止符和二分休止符在 Guitar Pro / SMuFL 的记谱体系里
    **不是字形，是两个实心小矩形**，文字层里没有任何痕迹。它们只能从绘图指令
    里认出来，而 `collect_segments` 会把它们当"既不是横线也不是竖线"丢掉。
    """

    x0: float
    y0: float
    x1: float
    y1: float
    axis_aligned: bool = True  # 四条边都水平/垂直（斜的符梁直接排除）
    fill_ratio: float = 1.0  # 多边形面积 / 外接框面积，矩形为 1
    # 由曲线段围成（连音弧 / 圆滑线 / 连谱号）。这是**结构性**差异，不是尺寸差异：
    # 符梁是实心直边多边形，连音弧是两条贝塞尔曲线围出的细长闭合带。
    # 两者的外接框可以一模一样（实测都是 15.8×2.1），只看宽高永远分不开。
    curved: bool = False
    # 多边形原始顶点（可选）。斜梁（音高下降造成）两端 y 不同，`beam_levels` 要
    # 在音符 x 处取梁的真 y，光有 bbox 推不出斜率方向 —— 存下顶点才能插值。
    pts: tuple[tuple[float, float], ...] = ()

    @property
    def width(self) -> float:
        return self.x1 - self.x0

    @property
    def height(self) -> float:
        return self.y1 - self.y0

    @property
    def cx(self) -> float:
        return (self.x0 + self.x1) / 2

    @property
    def cy(self) -> float:
        return (self.y0 + self.y1) / 2


def _poly_points(items) -> list:
    pts = []
    for it in items:
        op = it[0]
        if op == "l":
            pts.extend([it[1], it[2]])
        elif op == "qu":
            pts.extend([p for p in it[1] if hasattr(p, "x")])
        elif op == "c":
            pts.extend([it[1], it[2], it[3], it[4]])
    return pts


def _poly_area(pts) -> float:
    if len(pts) < 3:
        return 0.0
    s = 0.0
    for a, b in zip(pts, pts[1:] + pts[:1]):
        s += a.x * b.y - b.x * a.y
    return abs(s) / 2.0


def collect_blobs(page: pymupdf.Page) -> list[Blob]:
    """把"填充"类绘图指令统一成色块。

    只收**填充**（type 含 'f'）：纯描边的矩形是框线，不是色块。
    另外要求四条边对齐坐标轴 —— 斜符梁同样是被填充的四边形，不排掉就会
    被当成休止符（它的外接框也是"宽扁"的，光看宽高比区分不出来）。
    """
    out: list[Blob] = []
    for d in page.get_drawings():
        if "f" not in (d.get("type") or ""):
            continue
        items = d.get("items", [])
        for it in items:
            if it[0] == "re":
                r = it[1]
                out.append(Blob(r.x0, r.y0, r.x1, r.y1))
        if any(it[0] == "re" for it in items):
            continue
        pts = _poly_points(items)
        if len(pts) < 3:
            continue
        curved = any(it[0] in ("c", "qu") for it in items)
        xs = [p.x for p in pts]
        ys = [p.y for p in pts]
        x0, x1, y0, y1 = min(xs), max(xs), min(ys), max(ys)
        bw, bh = x1 - x0, y1 - y0
        if bw <= 0 or bh <= 0:
            continue
        flat_y = sum(1 for p in pts if abs(p.y - y0) <= 0.4) >= 2 and sum(
            1 for p in pts if abs(p.y - y1) <= 0.4
        ) >= 2
        flat_x = sum(1 for p in pts if abs(p.x - x0) <= 0.4) >= 2 and sum(
            1 for p in pts if abs(p.x - x1) <= 0.4
        ) >= 2
        out.append(
            Blob(
                x0,
                y0,
                x1,
                y1,
                # 曲线块一律不算"轴对齐"：它的外接框四角当然能凑出四个点，
                # 但那说明不了它是矩形（连音弧就是这样被误判的）。
                axis_aligned=(flat_x and flat_y) and not curved,
                fill_ratio=min(1.0, _poly_area(pts) / (bw * bh)),
                curved=curved,
                pts=tuple((p.x, p.y) for p in pts),
            )
        )
    return out


@dataclass
class StaffGeometry:
    staff: TabStaff
    barlines: list[float] = field(default_factory=list)
    stems: list[Seg] = field(default_factory=list)
    beams: list[Seg] = field(default_factory=list)
    # 描边闭合椭圆圈（圈住一列品位数字的"长音/琶音和弦"记号），存中心 x。
    # 这是谱面上「和弦持续」的硬证据：纯数字 TAB 里光秃秃一个四分音符和
    # 全音符无法区分，但画了椭圆圈 + 延续弧线就明确是长音。
    ellipses: list[float] = field(default_factory=list)
    # 无延续弧的椭圆圈，单独存。它可能是琶音圈（四分）也可能是短拍号下的
    # 整小节长音（如 3/4 的附点二分、3/8 的附点四分），不能和「有延续弧」的
    # 混在一起按全音符算 —— 4/4 下无弧椭圆圈大概率是琶音圈，不能当长音。
    plain_ellipses: list[float] = field(default_factory=list)

    @property
    def measures(self) -> list[tuple[float, float]]:
        """返回 [(x_start, x_end), ...]，由小节线切分。"""
        xs = sorted(self.barlines)
        return [(a, b) for a, b in zip(xs, xs[1:]) if b - a > 20]


# --------------------------------------------------------------------------- #
def collect_segments(page: pymupdf.Page) -> list[Seg]:
    """把 get_drawings() 的四种图元统一成线段。"""
    segs: list[Seg] = []
    for d in page.get_drawings():
        w = float(d.get("width") or 0.0)
        t = d.get("type") or ""
        # 符梁是填充块（type 含 'f' 且不含 's'），它们的边会被 get_drawings 拆成
        # 短横线，且常落在五线谱相邻两条线之间 —— 混进 lines 会插进 lines 列表、
        # 把等距窗口切错位（实测《01 狗尿馆》三连音段落 fill 符梁就插在五线谱两条
        # 线中间，整段谱表检不出来）。弦线/小节线都是描边（stroke），这里只把
        # fill 标记出来，供 staff_lines 排除。粗描边符梁（双符梁，stroke）不需要
        # 排 —— 它们落在五线谱与 TAB 之间（符干朝下），不破坏等距窗口。
        is_fill = ("f" in t) and ("s" not in t)
        for item in d.get("items", []):
            op = item[0]
            if op == "l":  # 线段
                p1, p2 = item[1], item[2]
                segs.append(Seg(p1.x, p1.y, p2.x, p2.y, w, is_fill))
            elif op == "re":  # 矩形：扁的当横线，窄的当竖线
                r = item[1]
                if r.height <= 1.5 and r.width >= 2:
                    cy = (r.y0 + r.y1) / 2
                    segs.append(Seg(r.x0, cy, r.x1, cy, max(r.height, w), is_fill))
                elif r.width <= 1.5 and r.height >= 2:
                    cx = (r.x0 + r.x1) / 2
                    segs.append(Seg(cx, r.y0, cx, r.y1, max(r.width, w), is_fill))
            elif op == "qu":  # 四边形：粗线常被画成填充四边形，必须保留斜率
                pts = [p for p in item[1] if hasattr(p, "x")]
                if len(pts) < 4:
                    continue
                xs = [p.x for p in pts]
                ys = [p.y for p in pts]
                w, h = max(xs) - min(xs), max(ys) - min(ys)
                if w >= h:  # 偏横向：取左右两端的中点作中心线
                    left = [p.y for p in pts if p.x <= min(xs) + 0.05]
                    right = [p.y for p in pts if p.x >= max(xs) - 0.05]
                    if left and right:
                        segs.append(
                            Seg(min(xs), sum(left) / len(left), max(xs), sum(right) / len(right), h, is_fill)
                        )
                else:  # 偏纵向
                    top = [p.x for p in pts if p.y <= min(ys) + 0.05]
                    bot = [p.x for p in pts if p.y >= max(ys) - 0.05]
                    if top and bot:
                        segs.append(
                            Seg(sum(top) / len(top), min(ys), sum(bot) / len(bot), max(ys), w, is_fill)
                        )
    return segs


def detect_ellipse_chords(page: pymupdf.Page) -> list[tuple[float, float, float, float]]:
    """检测圈住一列品位数字的**描边闭合椭圆圈**（长音/琶音和弦记号）。

    这类记号不是填充块（`collect_blobs` 只收填充），而是纯描边（type='s'）的
    闭合贝塞尔曲线：4 条 `c` 曲线拼成一个窄而高的椭圆环，把纵向排开的一列
    品位数字圈起来。它是「和弦持续（长音）」的硬证据——纯数字 TAB 里四分和
    全音符都只是光秃秃一个数字，只有这个椭圆圈 + 后面的延续弧线能说明它
    是长音。

    返回每个椭圆圈的外接框 (x0, y0, x1, y1)。判据刻意收窄，避免误伤：
    - 必须是描边（type 含 's' 且不含 'f'）
    - 至少 3 条贝塞尔曲线围成闭合环（直线矩形不会用曲线画）
    - 窄而高（宽 5~40、高 15~60），这是"圈住一列数字"的形态，不是别的框
    """
    out: list[tuple[float, float, float, float]] = []
    for d in page.get_drawings():
        t = d.get("type") or ""
        if "s" not in t or "f" in t:
            continue
        items = d.get("items", [])
        ncurve = sum(1 for it in items if it[0] == "c")
        if ncurve < 3:
            continue
        r = d.get("rect")
        if r is None:
            continue
        w, h = r.width, r.height
        if not (5 <= w <= 40 and 15 <= h <= 60):
            continue
        out.append((r.x0, r.y0, r.x1, r.y1))
    return out


def _cluster_values(vals: list[float], tol: float = 1.2) -> list[list[float]]:
    out: list[list[float]] = []
    for v in sorted(vals):
        if out and v - out[-1][-1] <= tol:
            out[-1].append(v)
        else:
            out.append([v])
    return out


# --------------------------------------------------------------------------- #
# 谱表类型：这一组等距线是 TAB 谱表，还是标准五线谱
# --------------------------------------------------------------------------- #
# 只数线数是不够的：标准五线谱正好也是 5 条等距横线，而"标准谱在上、TAB 在下"
# 是吉他谱最常见的一种排版。5 线的窗口会把五线谱当成五弦 TAB 抽进来，于是
# 小节数直接翻倍（合成页复现：3 小节 -> 6 小节，前 3 个是空小节）。
# 六线（吉他）/ 四线（贝斯）可以只凭线数认 —— 常规记谱里没有 6 线的五线谱；
# 五线必须拿到正向证据才认。
FIVE_LINE = 5
FRET_DIGITS_MIN = 2  # 一条五线谱表上至少要有这么多个"贴线数字"，才当成 TAB
FRET_ON_LINE_TOL = 0.35  # 数字垂直中心离弦线的最大距离（弦距倍数）
CLEF_ZONE_SP = 3.2  # 谱号区宽度，单位：弦距


def _near_lines(cy: float, staff: TabStaff, tol: float) -> bool:
    return staff.y_top - staff.spacing * tol <= cy <= staff.y_bottom + staff.spacing * tol


def _clef_zone(staff: TabStaff, chars: list[Char]) -> list[Char]:
    """谱表最左侧的谱号区（放 "TAB" 字样或谱号字形的地方）。"""
    edge = staff.x0 + max(CLEF_ZONE, staff.spacing * CLEF_ZONE_SP)
    return [
        c
        for c in chars
        if staff.x0 - 4 <= c.cx <= edge and _near_lines(c.cy, staff, 1.0)
    ]


def classify_staff(staff: TabStaff, chars: list[Char]) -> tuple[str, str]:
    """判定谱表类型，返回 (kind, evidence)；kind 为 "tab" 或 "notation"。

    判据按可靠性排序，任一成立即可：
      1. 线数 6 / 4 —— 常规记谱里不存在，直接认；
      2. 谱号区拼出 "TAB" —— 最硬的文字证据；
      3. 谱面上有 >= 2 个**贴在线上的**阿拉伯数字 —— TAB 的音符就是数字，
         五线谱的音符是符头（图形或字形），不会有成排贴线数字；
      4. 谱号区出现音乐字体字形（G/F/C 谱号都是字形）—— 反过来证明是五线谱。
    五线谱上一两个孤立的指法数字（如 "3" 表示左手手指）不会误判，
    因为要求贴线且至少两个。
    """
    if staff.string_count != FIVE_LINE:
        return "tab", f"{staff.string_count}_lines"

    zone = _clef_zone(staff, chars)
    text = "".join(
        ch for ch in "".join(c.c for c in sorted(zone, key=lambda c: c.cx) if not is_music_font(c.font)).lower()
        if ch.isalnum()
    )
    if "tab" in text:
        return "tab", "tab_clef_text"

    lo = staff.x0 + CLEF_ZONE * 0.6  # 谱号区里的数字不算音符
    on_line = [
        c
        for c in chars
        if DIGITS.match(c.c.strip())
        and lo <= c.cx <= staff.x1 + 2
        and _near_lines(c.cy, staff, FRET_ON_LINE_TOL)
    ]
    if len(on_line) >= FRET_DIGITS_MIN:
        return "tab", f"fret_digits={len(on_line)}"

    if any(is_music_font(c.font) and c.c and ord(c.c[0]) > 0x7F for c in zone):
        return "notation", "music_clef_glyph"
    return "notation", "no_fret_digits"


@dataclass
class StaffCandidate:
    """一组等距横线的判定结果。

    审计真实稿时要把"认了什么、跳了什么、凭什么"全部列出来 —— 只有把这些
    中间结果暴露出去，才能判断"漏"是漏在判据上，还是漏在谱表检测本身。
    """

    staff: TabStaff
    kind: str  # tab / notation
    evidence: str

    @property
    def is_tab(self) -> bool:
        return self.kind == "tab"


def staff_lines(segs: list[Seg]) -> list[dict]:
    """把水平线段按 y 合并成"线"。返回 [{y, x0, x1, total}]，按 y 升序。

    单独抽出来是给审计用的：一条水平长线如果没被任何候选谱表吸收，说明那一组
    整体没被检出（线距超出 5–22、不等距、或线数不在 4/5/6）。"孤立线"是漏检
    最直接的证据。
    """
    # 真实谱里弦线会被品位数字"打断"：数字用白底盖住弦线，一段弦线被切成
    # 几 pt 的小段。所以这里不能按"单段长度"过滤（MIN_LINE_LEN 会把它们全扔掉，
    # 结果是谱表宽度只算到没被数字覆盖的那一截，右侧整小节被排除在外），
    # 而要先聚类、再看整条线的覆盖范围与填充率。
    #
    # 符梁是填充块（is_fill=True），它们的边会被 collect_segments 拆成短横线，
    # 且常落在五线谱相邻两条线之间 —— 混进来会插进 lines 列表、把等距窗口
    # 切错位（实测《01 狗尿馆》三连音段落的符梁 span 53pt 就插在五线谱两条线
    # 中间，整段谱表因此检不出来）。弦线都是描边（stroke），这里只收描边线段。
    hsegs = [s for s in segs if s.horizontal and s.length >= 2.0 and not s.is_fill]
    lines: list[dict] = []
    for group in _cluster_values([s.y0 for s in hsegs], tol=1.2):
        y = sum(group) / len(group)
        same = [s for s in hsegs if abs(s.y0 - y) <= 1.2]
        if not same:
            continue
        x0 = min(s.x0 for s in same)
        x1 = max(s.x1 for s in same)
        span = x1 - x0
        total = sum(s.length for s in same)
        if span < MIN_LINE_LEN:
            continue
        # 填充率：符梁已在 collect_segments 用 is_fill（fill 块 + 粗描边）排除，
        # 剩下的低填充线是"被品位数字白底打断的弦线"（实测三连音段 TAB 最低弦
        # fill 只有 0.17，但仍是真弦线）。所以这里只留一个很低的兜底阈值，防止
        # 极端稀疏的杂线混进来；正常的打断弦线（fill ≥ 0.17）都能通过。
        if total < 0.1 * span:
            continue
        lines.append({"y": y, "x0": x0, "x1": x1, "total": total})
    lines.sort(key=lambda l: l["y"])
    return lines


def _candidates(page: pymupdf.Page, page_no: int, chars: list[Char]) -> list[StaffCandidate]:
    lines = staff_lines(collect_segments(page))

    out: list[StaffCandidate] = []
    i = 0
    while i < len(lines):
        matched = None
        for count in TAB_LINE_COUNTS:
            if i + count > len(lines):
                continue
            win = lines[i : i + count]
            deltas = [win[k + 1]["y"] - win[k]["y"] for k in range(count - 1)]
            if not deltas:
                continue
            avg = sum(deltas) / len(deltas)
            if avg < 5 or avg > 22:
                continue
            if max(abs(d - avg) for d in deltas) > 0.6:  # 必须严格的等距
                continue
            # 短窗口的"半截谱表"问题：五线谱被判成 notation 后只滑动一格，
            # 从第 2 条线开始的 4 线窗口同样等距，会被当成四弦 TAB。判据是
            # 它上方还有一条与间距相同的线 —— 那这 4 条只是某个更大谱表的下半截。
            # （真实的四线 TAB 上方要么是系统间距，要么什么都没有，不会恰好等距。）
            #
            # 不能只看紧邻的 lines[i-1]：五线谱相邻两条线之间可能插进一条被
            # 数字/符头打断出来的短线段（符梁、歌词基线，y 恰好落在两条线中间），
            # 把"上一条等距线"隔开 —— 实测《01 狗尿馆》五线谱第 1、2 条线之间
            # 插了一条 span=99 的短线段，紧邻判据因此漏拦，下半截 4 线被当成贝斯
            # TAB。改成向上扫最多 3 条，找第一条"与 win[0] 间距 ≈ avg"的线。
            if count < TAB_LINE_COUNTS[0]:
                hit = False
                for back in range(1, min(i + 1, 4)):
                    if abs((win[0]["y"] - lines[i - back]["y"]) - avg) <= 0.6:
                        hit = True
                        break
                if hit:
                    continue
            # 水平范围必须高度重叠
            lo = max(w["x0"] for w in win)
            hi = min(w["x1"] for w in win)
            widest = max(w["x1"] - w["x0"] for w in win)
            if hi - lo < 0.6 * widest:
                continue
            matched = (count, win, lo, hi)
            break
        if matched:
            count, win, lo, hi = matched
            staff = TabStaff(page=page_no, ys=[w["y"] for w in win], x0=lo, x1=hi)
            kind, why = classify_staff(staff, chars)
            out.append(StaffCandidate(staff=staff, kind=kind, evidence=why))
            if kind == "tab":
                i += count
            else:
                # 判成五线谱：只滑动一格而不是整段跳过 —— 这组线下面可能紧贴着
                # 一条真 TAB（最常见的就是"标准谱在上、TAB 在下"），滑到它的
                # 第一条线才能重新对齐。
                i += 1
        else:
            i += 1
    return out


def inspect(
    page: pymupdf.Page, page_no: int, chars: list[Char] | None = None
) -> list[StaffCandidate]:
    """列出这一页所有候选线组及其判定，供真实稿审计（判断"漏"漏在哪一层）。"""
    return _candidates(page, page_no, read_chars(page) if chars is None else chars)


# --------------------------------------------------------------------------- #
# 节奏参考：TAB 上方的符梁
# --------------------------------------------------------------------------- #
# 很多真实 TAB（尤其贝斯谱、教学谱）是"纯数字"的 —— TAB 行里既没有符干也没有
# 符梁，时值信息只在同一系统上方的五线谱行里。所以要去上方那条带里取**符梁**：
# 被梁覆盖的音 = 八分及更短。
#
# 为什么不做"先识别五线谱行、再在行内找梁"：真实稿里五线谱最低一条线常被符干
# 和歌词打断到填充率不足一半，5 线谱表根本检不出来（实测就缺了最下面那条）。
# 而符梁是实心块，位置和尺寸都稳定 —— 直接按"TAB 上方这段带"扫描反而可靠。
# 只借"有没有被梁连起来"这一个信息，不去识别五线谱的音高，问题不会扩大。
# 上限从 50 放宽到 72：50 只够「五线谱音符符干朝下、梁在五线谱下方」的场景
# （梁离 TAB 首弦 30~40pt）。但「符干朝上、梁画在五线谱**上方**」时，梁离 TAB
# 首弦 = 五线谱高(~25) + 符干长(~25) + 谱间 gap(~30) ≈ 70pt+，50 够不到。
# 实测《01 狗尿馆》m31 前半段十六分三连音：五线谱音符符干朝上，双层梁在
# cy=338（离 TAB 首弦 y_top=405 有 67pt），BEAM_BAND=50 收不到 → 前 12 音被误判
# 无梁=四分。放宽到 72 后，最近的下一条谱表（上方 TAB）的符梁在 95pt 之外，
# 不会误收（上下谱表间距 >95pt，远大于 72）。
BEAM_BAND = (3.0, 72.0)  # 符干朝上时，梁在首弦上方的距离范围（pt）
# 符干朝下时，梁在末弦下方。上限必须卡在「下一行谱表的符梁」之上：实测《帽子戏法》
# Bass 轨（4 弦，末弦 y_bottom=222.6）下方紧邻 Drum 五线谱（y_top=270），Drum 符干
# 朝下、符梁落在 y_bottom+27.4 处，被旧的 30 上限误收，导致 Bass 每个八分位都凭空
# 多出「梁端无数字」的 tie 误判（把四分延长成二分）。Guitar/Bass 自己的符梁在
# y_bottom+16 左右，上限收到 22 就能干净分开，且不影响符干更长的谱表（斜梁跨弦
# 也到不了 22pt 之外）。
BEAM_BAND_BELOW = (3.0, 22.0)
# 紧贴 TAB 首弦的上方窄带：用来判断「这个梁是不是 TAB 自己的」。
# 密集总谱里 72pt 的 BEAM_BAND 会跨到上方系统的梁，双行谱（五线谱+TAB）里
# 两套梁的节奏还不一样（实测《飞鱼转身》Guitar 轨上方 24 个梁 vs TAB 自己 23 个）。
BEAM_BAND_NEAR_ABOVE = (3.0, 22.0)
BEAM_MAX_W = 120.0  # 一条梁可以连 6 个十六分（实测 48.4pt），不能再按 45 卡


def _beam_blobs(lo: float, hi: float, blobs: list[Blob]) -> list[Blob]:
    """取带内的实心梁块。

    返回 Blob 而不是 (x0, x1)：**一条梁的 y 是有用的**。纯数字 TAB 没有符干，
    只能靠"这一列被几条梁盖住"区分八分（1 条）/十六分（2 条），丢掉 y 就永远
    只剩八分（实测《帽子戏法》第 109 小节 6 个十六分全被写成八分，一小节
    2160 tick 对 1440）。
    """
    out: list[Blob] = []
    for b in blobs:
        if b.curved:
            continue
        if not (lo <= b.cy <= hi):
            continue
        if b.width < 3 or b.width > BEAM_MAX_W or b.height < 1.5:
            continue
        out.append(b)
    return out


def rhythm_beams_above(tab: TabStaff, blobs: list[Blob]) -> list[Blob]:
    """取 TAB 上方那条带里的符梁。

    实测（贝斯谱，线距 4.25）：梁宽 15–26pt、高 2.1（单梁）或 4–9（斜梁/双梁），
    而符头宽只有 4–5pt。所以"宽 6–120、高 ≥1.5"就能把符头排除干净。

    连音弧必须按**曲线**排除：它的外接框和单梁一模一样（15.8×2.1），只看尺寸
    分不开，而它下面的音会被误当成八分 —— 这是"每行第 2 小节都缺半拍"的根因。
    """
    return _beam_blobs(tab.y_top - BEAM_BAND[1], tab.y_top - BEAM_BAND[0], blobs)


def rhythm_beams_below(tab: TabStaff, blobs: list[Blob]) -> list[Blob]:
    """符干朝下时梁画在末弦下方 —— 吉他谱里很常见，不能只往上看。"""
    lo = tab.y_bottom + BEAM_BAND_BELOW[0]
    hi = tab.y_bottom + BEAM_BAND_BELOW[1]
    return _beam_blobs(lo, hi, blobs)


def _stem_direction(tab: TabStaff, stems: list[Seg] | None) -> int:
    """从本谱表自己的符干判断朝向：1 = 朝下（梁在末弦下方），-1 = 朝上，0 = 不明。

    谱表间距只有 50pt 出头，上/下窄带（22pt）会同时捞到相邻谱表的梁：
    本谱表符干朝下时，上方带里是**上一条谱表**的梁（实测《飞鱼转身》Guitar2
    上方 22 条 vs 自己 16 条）。此时「哪边多就用哪边」必然选错。符干是被
    `analyse` 按「一端贴弦」归属到本谱表的，是比数量更硬的证据。
    """
    if not stems:
        return 0
    margin = max(2.0, tab.spacing * 0.5)
    down = sum(1 for s in stems if max(s.y0, s.y1) > tab.y_bottom + margin)
    up = sum(1 for s in stems if min(s.y0, s.y1) < tab.y_top - margin)
    if down > up:
        return 1
    if up > down:
        return -1
    return 0


def rhythm_beams(
    tab: TabStaff, blobs: list[Blob], stems: list[Seg] | None = None
) -> list[Blob]:
    """符梁在上还是下，取决于这一行谱表的符干朝向。

    同一份总谱里两种朝向可以并存（实测《帽子戏法》吉他/贝斯轨符干朝下、梁在
    谱表底部，而 Lovesong 的贝斯轨梁在上方）。

    判据优先级：
      1. 本谱表符干的朝向（硬证据，不受相邻谱表串扰影响）；
      2. 朝向不明时，才在「紧贴 TAB」的上/下窄带里比数量；
      3. 两边都没有（符干朝上、梁画在五线谱上方，如《狗尿馆》m31 的
         67pt 远梁）才回退到 72pt 宽带。
    """
    up = _beam_blobs(tab.y_top - BEAM_BAND_NEAR_ABOVE[1],
                     tab.y_top - BEAM_BAND_NEAR_ABOVE[0], blobs)
    down = rhythm_beams_below(tab, blobs)
    direction = _stem_direction(tab, stems)
    if direction > 0 and down:
        return down
    if direction < 0:
        if up:
            return up
        wide = rhythm_beams_above(tab, blobs)  # 符干朝上的远距离五线谱梁
        if wide:
            return wide
    if not up and not down:
        up = rhythm_beams_above(tab, blobs)  # 兜底：符干朝上的远距离五线谱梁
    return down if len(down) > len(up) else up


# --------------------------------------------------------------------------- #
# tie 连音弧（延音线）
# --------------------------------------------------------------------------- #
# 连音弧是 curved blob，但和「圆滑线 slur」是同一类曲线 —— 两者的**结构**一样
# （两条贝塞尔曲线围出的细长闭环），区别只在**跨度**：
#   tie   : 短弧，宽 6~20pt，连接相邻两个**同音**，语义是「这个音延续到下一个」
#   slur  : 长弧，宽 64~89pt，横跨一组音，语义是「连奏/圆滑」，不是时值延续
# 实测《帽子戏法》谱表内 curved 弧宽是清晰的双峰：8~17pt（tie，26 个）vs
# 64~89pt（slur，88 个），取 20pt 就能干净分开。tie 弧还稳定地落在音符右侧
# 8.7~13.9pt 处（fill_ratio ≈ 0.16，高 4.7pt）。
TIE_ARC_W = (6.0, 20.0)  # tie 弧外接框宽（pt），slur 的下界是 64，留足余量
TIE_ARC_H = (2.5, 8.0)  # tie 弧外接框高（pt）


def tie_arcs(tab: TabStaff, blobs: list[Blob]) -> list[Blob]:
    """取落在谱表内的 tie 连音弧（curved、窄而短的）。

    和 rhythm_beams 的差别在方向：符梁是**实心直边多边形**，tie 弧是**曲线**。
    这里只认 curved 的窄短弧，长弧（slur）和实心梁都不算。
    """
    out: list[Blob] = []
    for b in blobs:
        if not b.curved:
            continue
        if not (TIE_ARC_W[0] <= b.width <= TIE_ARC_W[1]):
            continue
        if not (TIE_ARC_H[0] <= b.height <= TIE_ARC_H[1]):
            continue
        if not (tab.y_top - 6 <= b.cy <= tab.y_bottom + 6):
            continue
        out.append(b)
    return out


def beam_levels(beams: list[Blob], x: float, tol: float = 2.5, x1: float | None = None) -> int:
    """这一列（x 或 [x, x1] 区间）被几条符梁盖住 —— 纯数字 TAB 唯一能区分八分/十六分的证据。

    多段首尾相接的**同一条**梁在 PDF 里很常见，所以按 y 聚类去重（2pt 内算同一条）；
    斜梁（bbox 很高）不参与计数：外接框推不出它在某个 x 的真 y，宁可按一条算。

    `x1` 传入时，判据从「单点 x」升级为「区间 [x, x1] 与梁重叠」：符梁对齐的是
    **符干**，而数字 bbox 中心和符干位置的偏差方向不稳定（两位数品位偏右、单数
    偏左），单点判断会让边缘音（三连音组的首音/末音）落在梁端点之外。用整列
    数字的 bbox 范围（最左 x 到最右 x1）判重叠才稳。
    """
    def _hit(b: Blob) -> bool:
        if x1 is None:
            return b.x0 - tol <= x <= b.x1 + tol
        # 区间重叠判断加小 tol：音符列 bbox 与符梁在 x 方向重叠（含 tol 余量）才算
        # 命中。符干从数字一侧长出，组的首/末音 bbox 会探出梁端点 0.4~3.4pt，纯
        # 重叠（tol=0）会漏掉它们（实测《01 狗尿馆》m30 组首音 bbox 右缘离梁左缘
        # 0.4pt）。但 tol 又不能大到吞掉「符干朝向过渡区」的相邻组梁 —— 这个交给
        # 下面的 x 方向「梁段组」处理，这里先宽进。
        return b.x0 - tol <= x1 and x <= b.x1 + tol

    # 数梁层数：真实稿里梁的 bbox 高度有单梁（h≈2.1~3.2）、双梁合并块（h≈6.4）、
    # 三层块（h≈9.7）、以及「同组内音高下降造成的斜梁」（h≈12.9，实测《01 狗尿馆》
    # m5 起的十六分斜梁，两根平行、cy 差 4.9pt）。这些都该进来数层 —— 斜梁虽是
    # 斜的，但同一组的两层梁**平行**，cy 差 = 真实层距，下面的 cy 聚类照样能数出
    # 2 层。唯一要挡的是「跨弦琶音斜梁」（bbox 高 h≈25+，单根跨整个谱表），它的
    # 外接框推不出某个 x 的真 y。阈值取 18：同组斜梁（≤12.9）放进来，跨弦斜梁
    # （≥25）挡在外面。
    hits = [b for b in beams if _hit(b) and b.height <= 18.0]
    if not hits:
        # 只有跨弦斜梁 —— 认不出层数，按"被梁盖住"处理（上层按八分写）
        return 1 if any(_hit(b) for b in beams) else 0

    # x 方向「梁段组」：十六分三连音的梁在 PDF 里按组画成一段段（每组 3 音一段，
    # 约 22pt 宽），相邻组的梁段之间有稳定 gap（实测狗尿馆 m32 为 9.8pt）。同组的
    # 两层梁 x 范围完全重合，相邻组之间才有 gap。多字符品位（如 "14"）的 bbox 右缘
    # 会探出符干约一个字符宽（~10pt），跨进右侧相邻组，把两组的梁混起来数层 ——
    # 这时必须按「音符列中心 x 落在哪个梁段组」来只取那一组，而不是把所有命中的
    # 梁都拿来数。判据：先按 x 区间把命中的梁聚成「组」（x 重叠 / gap < 组间距阈值
    # 的归一组），再挑「覆盖列中心」的那一组；挑不到就用「中心最近的组」。
    col_cx = (x + x1) / 2 if x1 is not None else x
    # 梁段组：按 x0 排序，x 区间重叠或 gap < 阈值的归一组。
    seg_groups: list[list[Blob]] = []
    for b in sorted(hits, key=lambda b: b.x0):
        if seg_groups and b.x0 - seg_groups[-1][-1].x1 <= 8.0:
            seg_groups[-1].append(b)
        else:
            seg_groups.append([b])
    if len(seg_groups) > 1:
        # 挑「覆盖列中心」的组；挑不到则取「中心离得最近」的组（按组 x 区间中点）。
        def _dist(g: list[Blob]) -> float:
            gx0 = min(bb.x0 for bb in g)
            gx1 = max(bb.x1 for bb in g)
            if gx0 <= col_cx <= gx1:
                return 0.0
            return min(abs(col_cx - gx0), abs(col_cx - gx1))
        hits = min(seg_groups, key=_dist)

    # 数层时不能用 bbox 中心 cy：斜梁（音高下降造成）两端 y 差可达 12pt+，bbox
    # 中心落在两端正中间，和「十六分半梁」的 cy 撞在一起（实测《01 狗尿馆》m20
    # 十六分+附点八分梁组：主梁斜跨 y 966~978、cy=972.4，半梁 cy=974.0，差 1.6pt
    # < 2.0 聚类阈值，被数成 1 层 → 十六分误判八分）。正确做法是在列中心 col_cx
    # 处取梁的**真 y**：斜梁用存下的多边形顶点插值（顶边/底边分别插值后取中点），
    # 平梁直接 cy。这样主梁在 col_cx 处真 y ≈ 966、半梁 ≈ 971，差 5pt 数出 2 层。
    def _y_at(b: Blob) -> float:
        if not b.pts or abs(b.x1 - b.x0) < 1e-6:
            return b.cy
        # 斜梁：顶边 / 底边各自是「x 最小点 → x 最大点」的连线，在 col_cx 处插值取中点。
        left = [p for p in b.pts if abs(p[0] - b.x0) <= 0.5]
        right = [p for p in b.pts if abs(p[0] - b.x1) <= 0.5]
        if not left or not right:
            return b.cy
        t = (col_cx - b.x0) / (b.x1 - b.x0)
        t = max(0.0, min(1.0, t))
        y_top = min(p[1] for p in left) + t * (min(p[1] for p in right) - min(p[1] for p in left))
        y_bot = max(p[1] for p in left) + t * (max(p[1] for p in right) - max(p[1] for p in left))
        return (y_top + y_bot) / 2

    ys = sorted(_y_at(b) for b in hits)
    # 大 gap 分簇：符干朝上/朝下两组梁会在过渡区同时命中同一列（它们的 cy 差
    # 30pt+，而同一组双层梁的两层只差 3~5pt）。只保留「最密集的一簇」，避免把
    # 两组不同朝向的梁混起来数层（实测《01 狗尿馆》m31 品11 末音同时命中 cy
    # 338/342 与 373/378，混数成 4 层 → 十六分误判三十二分）。
    # 分簇阈值取 8pt：双层梁层距 3~5pt 归同一簇，朝向切换的 30pt gap 拆成两簇。
    clusters: list[list[float]] = []
    for y in ys:
        if clusters and y - clusters[-1][-1] <= 8.0:
            clusters[-1].append(y)
        else:
            clusters.append([y])
    if len(clusters) > 1:
        ys = max(clusters, key=len)
    levels = 1
    for a, b2 in zip(ys, ys[1:]):
        if b2 - a > 2.0:
            levels += 1
    return levels


def _detect_staves(
    page: pymupdf.Page, page_no: int, chars: list[Char]
) -> tuple[list[TabStaff], list[tuple[TabStaff, str]]]:
    cands = _candidates(page, page_no, chars)
    return (
        [c.staff for c in cands if c.is_tab],
        [(c.staff, c.evidence) for c in cands if not c.is_tab],
    )


def detect_staves(page: pymupdf.Page, page_no: int, chars: list[Char] | None = None) -> list[TabStaff]:
    """找出所有 TAB 谱表（五线谱会被跳过，见 classify_staff）。"""
    return _detect_staves(page, page_no, read_chars(page) if chars is None else chars)[0]


def analyse(
    page: pymupdf.Page, page_no: int, chars: list[Char] | None = None
) -> tuple[list[StaffGeometry], list[tuple[TabStaff, str]]]:
    """切出小节线、符干、符梁。

    第二个返回值是被判成五线谱而跳过的线组（附依据），供上层记 issue ——
    跳过必须是**看得见**的，不能静默少抽几行。
    """
    chars = read_chars(page) if chars is None else chars
    staves, skipped = _detect_staves(page, page_no, chars)
    segs = collect_segments(page)
    vsegs = [s for s in segs if s.vertical and s.length >= 3]
    blobs = collect_blobs(page)
    ellipses = detect_ellipse_chords(page)
    # 横向长弧（延续线）：curved 且明显比 tie 短弧宽。它是「椭圆圈和弦持续」
    # 的另一半证据 —— 光有椭圆圈可能是琶音圈（四分），圈 + 右侧拖一条长弧
    # 才确定是长音延续（实测帽子戏法 Guitar I m33–48 的五条 81pt 长弧）。
    hold_arcs = [
        b for b in blobs if b.curved and b.width > TIE_ARC_W[1] and b.height <= 10
    ]
    out: list[StaffGeometry] = []

    for staff in staves:
        geo = StaffGeometry(staff=staff)
        # 椭圆圈归属：它的纵向范围应落在谱表弦线附近（圈住的是这条谱表的数字）。
        # 只收「圈 + 右侧拖长弧」的：这才是长音和弦；无弧的椭圆圈是琶音圈或
        # 结尾费尔马塔，时值不能按长音算。
        for x0, y0, x1, y1 in ellipses:
            cy = (y0 + y1) / 2
            cx = (x0 + x1) / 2
            if not (staff.y_top - 3 <= cy <= staff.y_bottom + 3):
                continue
            if not (staff.x0 - 3 <= cx <= staff.x1 + 3):
                continue
            # 右侧紧跟一条延续弧：弧的起点贴着椭圆圈右侧（几 pt 内），且横向延伸
            has_hold = any(
                x1 - 2 <= a.x0 <= x1 + 8 and y0 - 4 <= a.cy <= y1 + 4
                for a in hold_arcs
            )
            if has_hold:
                geo.ellipses.append(cx)
            else:
                # 无延续弧的椭圆圈单独记：它可能是短拍号下的整小节长音
                # （3/4 附点二分、3/8 附点四分），也可能是琶音圈。时值判据
                # 留给 _staff_measures 按小节拍号决定（短拍号才当长音）。
                geo.plain_ellipses.append(cx)
        # 符干的归属判据是"一端停在某条弦线上" —— 这是符干的物理属性，不是
        # 一个可以拍出来的固定余量。用余量会两头堵：六弦谱的符干能伸到 2 个弦距外
        # （需要 25pt），而四弦贝斯谱表上方十几 pt 就是五线谱（只能容忍 7pt），
        # 一个数同时满足不了。真实稿里五线谱的符干下端离 TAB 首弦还有 7.5pt，
        # 贴弦判据能把它干净地排除掉。
        for s in vsegs:
            x = (s.x0 + s.x1) / 2
            y_lo, y_hi = min(s.y0, s.y1), max(s.y0, s.y1)
            touch = min(
                min(abs(y_lo - ly) for ly in staff.ys),
                min(abs(y_hi - ly) for ly in staff.ys),
            )
            if touch > staff.spacing * 0.9:
                continue
            if not (staff.x0 - 3 <= x <= staff.x1 + 3):
                continue
            # 小节线必须**恰好贯穿整个谱表**：两端都落在首/末弦线上。
            #
            # 为什么不是"长度 ≥ 0.85 × 谱表高"：六弦吉他谱里的**和弦竖括号**
            # 会从最上一根被按的弦一直画到谱表下方（实测 y 237.3..269.1，而谱表
            # 是 218.4..252.2）—— 长度 31.8 对谱表高 33.8 就是 0.94，光看长度会
            # 把每个和弦都当成小节线（《帽子戏法》第 1 页一条谱表被判出 29 条，
            # 真实只有 4 条，一小节被切成七八段）。
            #
            # 两种合法形态：
            #   exact     —— 正好从首弦画到末弦（这份谱的每一条小节线）
            #   overshoot —— 同时探出谱表上下（跨谱表的系统连线，总谱里常见）
            #
            # 容差要比"贴着画"宽一点：合成谱的小节线两端各探出 4pt（55pt 高的
            # 谱表、弦距 11），这正是最早那版"两端顶到弦线"判据用的 2.5pt 不够用
            # 的地方。上界取 0.9 个弦距，和弦竖括号探出的是 17pt（2.5 个弦距），
            # 照样被挡在外面。
            tol_in = 2.5
            tol_out = max(6.0, staff.spacing * 0.9)
            cover_top = staff.y_top - y_lo  # 正值 = 探出上方
            cover_bottom = y_hi - staff.y_bottom  # 正值 = 探出下方
            spans = -tol_in <= cover_top <= tol_out and -tol_in <= cover_bottom <= tol_out
            # 跨整页的系统连线：一根竖线贯穿好几条谱表，对每条谱表都"探出两端"。
            # 它必须明显比一条谱表高得多（2 倍以上）才不会把和弦括号收进来。
            overshoot = (
                cover_top > tol_out
                and cover_bottom > tol_out
                and s.length > 2.0 * staff.height
            )
            is_bar = (spans or overshoot) and s.length >= 0.85 * staff.height
            if is_bar:
                geo.barlines.append(x)
            else:
                geo.stems.append(s)

        # 小节线去重（同一 x 可能有多段）
        dedup: list[float] = []
        for x in sorted(geo.barlines):
            if not dedup or x - dedup[-1] > 2.0:
                dedup.append(x)
        if dedup and dedup[0] > staff.x0 + 2:
            dedup.insert(0, staff.x0)
        if dedup and dedup[-1] < staff.x1 - 2:
            dedup.append(staff.x1)
        geo.barlines = dedup

        # 符梁：短线段。真实谱面的符梁常常是斜的（跨弦连线），
        # 所以斜率上限要放到接近整个谱表高度，不能只认水平。
        for s in segs:
            if s.length > 60 or s.length < 2:
                continue
            if abs(s.y1 - s.y0) > staff.height * 0.9:
                continue
            cy = (s.y0 + s.y1) / 2
            # 符梁在符干末端，离弦线可以到 2 个弦距（合成谱实测 19pt / 弦距 11）。
            # 这条带故意给得宽：真实贝斯谱的 TAB 根本没有符干，这条带即使碰到
            # 上方五线谱的梁也不影响 —— 那种情况下时值走另一条兜底路径
            # （rhythm_beams_above 直接扫 TAB 上方的实心块），不依赖 geo.beams。
            if not (staff.y_top - 40 <= cy <= staff.y_bottom + 20):
                continue
            # 符梁的画法有两类：
            #   ① 加粗描边（width ≥ 1.8）或填充块 —— 老逻辑按 width ≥ 1.8 收；
            #   ② 细描边（width ≈ 1.0，如《01 狗尿馆》十六分三连音的双层梁
            #      stroke width 1.03）。这类梁落在**谱表上方**（cy < y_top - 2），
            #      而弦线/弦线碎段都在谱表内（cy ≥ y_top），用「是否严格在
            #      谱表上方」就能把细描边符梁和弦线分开 —— 不需要靠 width。
            #      只有谱表上方的细描边才放宽；谱表内仍要求 width ≥ 1.8，避免
            #      把谱表内被数字打断的弦线碎段（width ≈ 0.28）误收进来。
            if s.width < 1.8 and not (cy < staff.y_top - 2):
                continue
            # 细描边放宽时，必须是**横向**的线（符梁是横线），且排除填充块
            # 的边线（width=0.0，它们已经由 collect_blobs 通道处理）和符干
            # （竖向）。否则会把五线谱的符干（竖向 w=0.77）和填充块边线误收。
            if s.width < 1.8:
                if not s.horizontal:
                    continue
                if s.width < 0.3:  # 填充块边线/弦线碎段，width 趋近 0
                    continue
            xs = min(s.x0, s.x1)
            if staff.x0 <= xs <= staff.x1:
                # 必须保留原始端点：斜梁的斜率是判断"跨弦连梁"的唯一依据
                geo.beams.append(s if s.x0 <= s.x1 else Seg(s.x1, s.y1, s.x0, s.y0, s.width))
        out.append(geo)
    return out, skipped
