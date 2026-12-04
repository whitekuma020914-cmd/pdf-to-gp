"""系统（system）与轨道（track）的组装 —— 把"一页 N 条谱表"还原成"若干轨 × 若干系统"。

为什么必须单独做：总谱一页里有多个**系统**（横排的一组谱表），每个系统里又有
多条**谱表**（Gtr I / Gtr II / Bass / Drums）。抽取层按 y 从上到下逐条谱表处理，
若直接把"每条谱表的小节"顺序接起来，第 2 个系统的第 1 条谱表会被当成第 1 轨
的第 5 小节 —— 小节号、时间轴、导出全部错位（实测《帽子戏法》：第 49 小节的
变拍号在 IR 里成了第 197 小节，141 个真小节变成 556 个）。

三条判据（按可靠性排序）：

1. **同系统 x 对齐 + 系统间距**。同一系统内各谱表的弦线共用左右端点（实测
   28.3..566.9 三条谱表一模一样），而系统之间隔着一段明显的空白。间距不能
   用绝对 pt：六弦谱表高 33.8、四弦贝斯只有 20.3，系统内间距随之在 17–42pt
   变化；但换算成"相对谱表高度的倍数"就稳定了 —— 系统内 ≤1.3 倍，系统间
   ≥2.2 倍（Lovesong 的单谱表系统是 3.3 倍）。
2. **文字层轨名**：系统左侧写着 `L. Gtr.` / `R. Gtr.` / `B. Guit.` / `Drs.`。
   这是唯一"作者说了算"的证据，优先级最高。但它**只画在每页第一个系统上**，
   后面的系统得沿用，所以列定义（column）是页级、不是系统级。
3. **弦数**：4 线 = 贝斯、6 线 = 吉他。用来在"某条谱表漏检"时把剩下的谱表放回
   正确的轨 —— 纯按位置会把 4 线贝斯塞进第 1 轨（实测第 13 页只剩贝斯被检出，
   位置法直接毁掉吉他的两轨）。

判据之间有冲突时**不静默取一个**：记 issue，让人能在审计里看见"这页被怎么
理解的"（`system_staff_count_mismatch` / `track_unassigned`）。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from scoreir.model import Issue

from .layout import StaffGeometry, TabStaff
from .text import Char, is_music_font

# 系统间距判据：倍数（相对谱表高度），不是绝对 pt。
SYS_GAP_RATIO = 1.7
# "同系统"要求左右端点对齐的容差。真实稿同一系统内是 0.0pt 差。
X_TOL = 5.0


@dataclass
class System:
    """一个系统：同一横排里的若干条谱表，按 y 从上到下。"""

    page: int
    staves: list[StaffGeometry] = field(default_factory=list)
    gap_before: float | None = None
    index: int = 0

    @property
    def y_top(self) -> float:
        return self.staves[0].staff.y_top

    @property
    def y_bottom(self) -> float:
        return self.staves[-1].staff.y_bottom


@dataclass
class TrackColumn:
    """一列 = 一条轨在当前页的定义。跨页靠 key 保持身份稳定。"""

    key: str  # gtr1 / gtr2 / bass / drums / col3
    name: str  # 显示名：Guitar I / Bass / Staff 3
    string_count: int | None = None
    label_source: str = ""  # label / hint / positional

    def __str__(self) -> str:  # 审计输出用
        sc = f"{self.string_count}弦" if self.string_count else "?弦"
        return f"{self.name}({sc})"


# --------------------------------------------------------------------------- #
# 判据 1：同系统 x 对齐 + 系统间距
# --------------------------------------------------------------------------- #
def x_aligned(a: TabStaff, b: TabStaff, tol: float = X_TOL) -> bool:
    """两条谱表是否共用左右端点 —— 判据 1 的前半。"""
    return abs(a.x0 - b.x0) <= tol and abs(a.x1 - b.x1) <= tol


def group_systems(page_no: int, geos: list[StaffGeometry]) -> list[System]:
    """按阅读顺序把谱表切成系统（从上到下）。

    切分只用一个量：相邻谱表的间距 / 两者中较高的谱表高度。
      - > 1.7 倍 → 新系统（实测系统间最小 2.18 倍，系统内最大 1.24 倍）
      - x 不对齐且间距 > 1.2 倍 → 新系统（缩进/换栏的系统，x 一定不齐）
    单条谱表一页（Lovesong 那种"标准谱 + TAB 成对、每行一个系统"）会得到
    N 个系统 × 1 条谱表，正合语义。
    """
    staves = sorted(geos, key=lambda g: g.staff.y_top)
    if not staves:
        return []
    out = [System(page=page_no, staves=[staves[0]], gap_before=None)]
    for prev, cur in zip(staves, staves[1:]):
        gap = cur.staff.y_top - prev.staff.y_bottom
        height = max(prev.staff.height, cur.staff.height, 1.0)
        ratio = gap / height
        if ratio > SYS_GAP_RATIO or (ratio > 1.2 and not x_aligned(prev.staff, cur.staff)):
            out.append(System(page=page_no, staves=[cur], gap_before=round(gap, 1)))
        else:
            out[-1].staves.append(cur)
    for i, s in enumerate(out):
        s.index = i
    return out


# --------------------------------------------------------------------------- #
# 判据 2：文字层轨名
# --------------------------------------------------------------------------- #
_ROMAN = {"III": 3, "II": 2, "I": 1}


def normalize_label(text: str) -> tuple[str, str] | None:
    """把谱表旁的缩写归一成 (key, 显示名)。认不出就返回 None。

    实测四种写法（Guitar Pro 导出）：`L. Gtr.` `R. Gtr.` `B. Guit.` `Drs.`；
    也有谱子直接写 `Guitar I` / `Bass`。只认这些，别的一律当"不是轨名" ——
    宁可退回位置法，也不要把 `Intro`、速度标记当成轨名。
    """
    s = re.sub(r"[.\s_]+", " ", text.upper()).strip()
    if not s or len(s) > 24:
        return None
    m = re.match(r"^([LR])\s*GTR", s)
    if m:
        return ("gtr1", "Guitar I") if m.group(1) == "L" else ("gtr2", "Guitar II")
    m = re.match(r"^GUITAR\s*(III|II|I|[1-3])\b", s)
    if m:
        n = _ROMAN.get(m.group(1), int(m.group(1)) if m.group(1).isdigit() else 0)
        if 1 <= n <= 3:
            return (f"gtr{n}", f"Guitar {'I' * n}")
    if re.match(r"^B\s*GUIT|^BASS\b|^B GTR", s):
        return ("bass", "Bass")
    if re.match(r"^DRS|^DRUM", s):
        return ("drums", "Drums")
    # 退化的标签：导出器只把首字母写进了文字层，剩下的字形在 PDF 里是曲线。
    # 实测 `B. Guit.` 在文字层里是 `B. ...`（"Guit" 四个字母完全不可提取），
    # 这时候只剩首字母可用 —— 位置（谱表左侧）已经排除了绝大部分误认。
    #
    # 但首字母必须**本来就是大写**：Lovesong 的乐器名是竖排小写 "Bass."，
    # 被竖排切段后只剩 `b`/`l` 这种单片，一 uppercase 就变成 "L" —— 整份单轨
    # 贝斯谱被认成 "Guitar I"，还平白多出两条轨。小写字母一律不认。
    #
    # 还必须是"字母 + 点"，不能是光秃秃一个字母：合成谱左侧的**弦名**
    # （E B G D A E 竖排，字母间距 11pt）会被切成六个单字，`B` 就是贝斯了
    # —— 整条谱表凭空变成第二轨，主轨反而只剩占位小节。
    m = re.match(r"^([LBRD])\s*\.*$", s)
    if m and not re.search(r"[a-z]", text) and "." in text and len(text.strip()) >= 2:
        return {
            "L": ("gtr1", "Guitar I"),
            "R": ("gtr2", "Guitar II"),
            "B": ("bass", "Bass"),
            "D": ("drums", "Drums"),
        }[m.group(1)]
    return None


def _vertical_runs(chars: list[Char]) -> list[list[Char]]:
    """把字符按"同一列、纵向连续"切成段（用于竖排文字）。

    同一段内相邻字符的 y 间隔 ≤6pt；两个标签之间隔着整个谱表，会被切开。
    列（x）也不能只用 round(cx) 分组 —— 同一个字母的窄字符和标点的 x 会有
    1–2pt 差，必须按容差聚类。
    """
    cols: list[list[Char]] = []
    for c in sorted(chars, key=lambda c: c.cx):
        if cols and abs(c.cx - cols[-1][0].cx) <= 3.0:
            cols[-1].append(c)
        else:
            cols.append([c])
    runs: list[list[Char]] = []
    for col in cols:
        col.sort(key=lambda c: c.cy)
        # 间隔阈值随字号走：10pt 的标签里 "G→u" 能隔 6.7pt（u/i 是窄字母），
        # 固定 6pt 会把 "B. Guit." 劈成 "B. G" + "uit."，两个都认不出。
        # 相邻两个标签之间隔的是整个谱表（40pt+），放宽到 0.9 个字号仍然分得开。
        tol = max(6.0, max(c.size for c in col) * 0.9)
        cur = [col[0]]
        for c in col[1:]:
            if c.cy - cur[-1].cy > tol:
                runs.append(cur)
                cur = [c]
            else:
                cur.append(c)
        runs.append(cur)
    return runs


def read_staff_label(chars: list[Char], staff: TabStaff) -> tuple[str, str] | None:
    """读这条谱表左侧的轨名。

    只找谱表左端点以左、非音乐字体的字符，所以不会把品位数字、和弦图例认成
    轨名；横排与竖排两种排版都认 —— Guitar Pro 导出的轨名是**竖排**（整段文字
    旋转 90°，七个字符共用同一个 x、y 从下往上递增，实测 cx 全是 20.9，按"同行"
    分组会被拆成七个单字），MuseScore 之类是横排。

    竖排段的归属按**与谱表的纵向重叠长度**取最大，不用"y 带内"：`B. Guit.` 有
    八个字符约 36pt 高，而四弦贝斯谱表总高只有 20.3pt，标签必然探出谱表上下，
    用带内过滤会把开头几个字符切掉，拼出 "Guit." 这种认不出的残文。
    """
    cand = [
        c for c in chars if c.c and c.cx < staff.x0 - 1 and not is_music_font(c.font)
    ]
    if not cand:
        return None

    best: tuple[float, tuple[str, str]] | None = None
    for run in _vertical_runs(cand):
        if len(run) < 2:
            continue
        r0, r1 = run[0].cy, run[-1].cy
        overlap = min(r1, staff.y_bottom) - max(r0, staff.y_top)
        if overlap <= 0:
            continue
        norm = normalize_label("".join(c.c for c in reversed(run)))
        if norm and (best is None or overlap > best[0]):
            best = (overlap, norm)
    if best is not None:
        return best[1]

    # 横排兜底：严格 y 带内按行分组（带内才安全，横排文字不会探出谱表太多）
    lo, hi = staff.y_top - 8, staff.y_bottom + 8
    lines: dict[int, list[Char]] = {}
    for c in cand:
        if not (lo <= c.cy <= hi):
            continue
        lines.setdefault(round(c.cy / 3.0), []).append(c)
    for key in sorted(lines):
        text = "".join(c.c for c in sorted(lines[key], key=lambda c: c.cx))
        norm = normalize_label(text)
        if norm:
            return norm
    return None


# --------------------------------------------------------------------------- #
# 判据 3 + 落位
# --------------------------------------------------------------------------- #
def _match_by_strings(
    staff: TabStaff, free: list[TrackColumn]
) -> TrackColumn | None:
    """弦数唯一匹配才算数。

    六弦吉他有两轨（Gtr I / Gtr II），弦数相同 —— 这种情况**故意**返回 None，
    交给位置法；否则"唯一匹配"会把同弦数的另一轨也硬塞进去。
    """
    cands = [c for c in free if c.string_count == staff.string_count]
    return cands[0] if len(cands) == 1 else None


def plan_page(
    systems: list[System], chars: list[Char], hint: list[TrackColumn] | None = None
) -> tuple[list[TrackColumn], dict[int, dict[str, StaffGeometry]], list[Issue]]:
    """决定这一页有哪几轨、每个系统的每条谱表属于哪一轨。

    `hint` 是前面页面已经确立的列定义。没有标签的页（真实稿只在每页第一个系统
    印标签）靠它保持轨身份稳定；否则第 7 页的 "Staff 1" 会跟第 1 页的
    "Guitar I" 变成两条不同的轨。
    """
    issues: list[Issue] = []
    page_no = systems[0].page if systems else 0

    # 每条谱表的标签
    rows: dict[int, list[tuple[StaffGeometry, tuple[str, str] | None]]] = {}
    for sys in systems:
        rows[sys.index] = [(g, read_staff_label(chars, g.staff)) for g in sys.staves]

    # 1) 定列：用标签最多的那个系统（真实稿是每页第一个系统）
    columns: list[TrackColumn] = []
    best = max(rows.values(), key=lambda r: sum(1 for _, l in r if l), default=[])
    labeled = sum(1 for _, l in best if l)
    widest = max((len(s.staves) for s in systems), default=0)
    # 只有一个标签也够 —— 前提是它所在系统的谱表数就是本页最多的那个。
    # 单谱表系统（每行一条 TAB 的稿子）本来就只有一条谱表、一个标签；
    # 反过来，总谱某页只剩一条谱表检出、恰好带标签时，不能用它定义"本页只有一轨"。
    if labeled and len(best) == widest:
        for g, lab in best:
            if lab is None:
                continue
            if any(c.key == lab[0] for c in columns):
                continue
            columns.append(
                TrackColumn(
                    key=lab[0],
                    name=lab[1],
                    string_count=g.staff.string_count,
                    label_source="label",
                )
            )
    elif hint:
        columns = [
            TrackColumn(c.key, c.name, c.string_count, "hint") for c in hint
        ]
        # 本页最宽的系统能补上弦数（hint 只记得 key/name 时用得上）
        widest = max(rows.values(), key=len, default=[])
        for col, (g, _) in zip(columns, widest):
            if col.string_count is None:
                col.string_count = g.staff.string_count
    else:
        n = max((len(s.staves) for s in systems), default=0)
        columns = [
            TrackColumn(f"col{i}", f"Staff {i + 1}", label_source="positional")
            for i in range(n)
        ]

    # 1b) 与前面页面已确立的列合并：本页漏检的轨不能凭空消失。
    #     真实稿第 12 页只检出 2 条吉他 + 1 条贝斯，第 13 页只剩贝斯 —— 如果列
    #     定义每页重算，第 13 页就只剩 1 轨，那一页的两个系统在吉他轨上完全没有
    #     小节，导出时吉他会整体前移（表现的错误是"第 125 小节起吉他比贝斯早"）。
    if hint:
        found = {c.key: c for c in columns}
        merged: list[TrackColumn] = []
        for h in hint:
            merged.append(found.pop(h.key, TrackColumn(h.key, h.name, h.string_count, "hint")))
        merged.extend(found.values())  # 本页新出现、hint 里没有的
        columns = merged

    # 3) 逐系统落位：标签 -> 弦数 -> 位置
    assign: dict[int, dict[str, StaffGeometry]] = {}
    for sys in systems:
        placed: dict[str, StaffGeometry] = {}
        free = list(columns)
        rest: list[StaffGeometry] = []

        for g, lab in rows[sys.index]:
            hit = next((c for c in free if lab and c.key == lab[0]), None)
            if hit:
                placed[hit.key] = g
                free.remove(hit)
                continue
            # 全新的轨（中途加入的第三吉他、打击乐）：有标签就补一列。
            # 没有标签的只能退回位置法，否则会凭空造出"Staff 4"这种轨。
            if lab and not any(c.key == lab[0] for c in columns):
                new = TrackColumn(lab[0], lab[1], g.staff.string_count, "label")
                columns.append(new)
                placed[new.key] = g
                continue
            rest.append(g)

        for g in list(rest):
            hit = _match_by_strings(g.staff, free)
            if hit:
                placed[hit.key] = g
                free.remove(hit)
                rest.remove(g)

        for g in list(rest):
            if not free:
                break
            placed[free.pop(0).key] = g
            rest.remove(g)

        if rest:
            issues.append(
                Issue(
                    code="track_unassigned",
                    severity="warning",
                    message=(
                        f"第 {page_no} 页第 {sys.index + 1} 个系统有 {len(rest)} 条谱表"
                        "放不进任何一轨（该页轨数比谱表数少），这些谱表的音不会被抽取"
                    ),
                    bbox=(
                        rest[0].staff.x0,
                        rest[0].staff.y_top,
                        rest[0].staff.x1,
                        rest[0].staff.y_bottom,
                    ),
                )
            )

        if len(sys.staves) != len(columns):
            missing = [c.key for c in columns if c.key not in placed]
            extra = len(sys.staves) - sum(1 for c in columns if c.key in placed)
            detail = (
                f"缺 {', '.join(missing)}（补空小节）" if missing else f"多 {extra} 条谱表"
            )
            issues.append(
                Issue(
                    code="system_staff_count_mismatch",
                    severity="warning",
                    message=(
                        f"第 {page_no} 页第 {sys.index + 1} 个系统检出 "
                        f"{len(sys.staves)} 条谱表，本页共 {len(columns)} 轨：{detail}"
                    ),
                )
            )

        assign[sys.index] = placed

        # 弦数回填：位置法落位的列可能是第一次见到真实弦数
        for c in columns:
            g = placed.get(c.key)
            if g is not None and c.string_count is None:
                c.string_count = g.staff.string_count

    # 没有标签的列按**弦数**命名（判据 3 的另一半）：4/5 线就是贝斯，6 线是吉他。
    # 真实稿第 7 页起不印轨名，不这么做整份谱的轨会叫 "Staff 1"，跟第 1 页的
    # "Guitar I" 看起来像两把琴。
    gtr = 0
    for c in columns:
        if c.label_source != "positional":
            continue
        if c.string_count in (4, 5):
            c.name = "Bass"
        elif c.string_count == 6:
            gtr += 1
            c.name = "Guitar" if len(columns) == 1 else f"Guitar {gtr}"

    return columns, assign, issues
