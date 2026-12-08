"""ScoreIR —— PDF 抽取与 Guitar Pro 导出之间的中间表示。

设计原则（这三条决定了后面所有事情好不好做）：

1. 每个音符都带 `bbox` + `confidence`。没有这两个字段，复核界面无从做，
   用户也无法判断该信任哪一小节。
2. 时值用 tick（PPQ=480）而不是字符串，避免 "eighth" / "八分" / "8" 三种写法打架。
3. IR 只描述音乐，不描述版式。版式信息放在 `provenance` 里作为溯源，不进语义。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from fractions import Fraction
from typing import Any

PPQ = 480
DUR_TICKS: dict[str, int] = {
    "whole": PPQ * 4,
    "half": PPQ * 2,
    "quarter": PPQ,
    "eighth": PPQ // 2,
    "16th": PPQ // 4,
    "32nd": PPQ // 8,
}
TICKS_DUR = {v: k for k, v in DUR_TICKS.items()}

# 附点 / 双附点：GPIF 用独立的 AugmentationDot 表达，IR 也要有对应的名字，
# 否则附点八分（360）会被写成 '360t'，Schema 的 duration 枚举直接拒绝整份谱
# （实测《飞鱼转身》271 个音受影响，main.py 校验返回 ok=False）。
# tick 仍存实际值，导出层按 tick 还原 (NoteValue, dots)，两者不冲突。
DOTTED_DUR_TICKS: dict[int, str] = {}
for _name, _base in (
    ("whole", PPQ * 4),
    ("half", PPQ * 2),
    ("quarter", PPQ),
    ("eighth", PPQ // 2),
    ("16th", PPQ // 4),
    ("32nd", PPQ // 8),
):
    DOTTED_DUR_TICKS[_base * 3 // 2] = f"dotted_{_name}"
    DOTTED_DUR_TICKS[_base * 7 // 4] = f"double_dotted_{_name}"

# 标准调弦，string 1 = 最细的高音弦（谱面最上面那条线）
STANDARD_TUNING = [64, 59, 55, 50, 45, 40]


def tick_to_dur(ticks: int) -> str:
    if ticks in TICKS_DUR:
        return TICKS_DUR[ticks]
    if ticks in DOTTED_DUR_TICKS:
        return DOTTED_DUR_TICKS[ticks]
    # 组合时值（如 tie 合并出的 600 = 四分 + 十六分）不是单一音符，
    # 只能如实写成 tick 数；Schema 用 pattern 放行这种标记。
    return f"{ticks}t"


# --------------------------------------------------------------------------- #
# 诊断信息
# --------------------------------------------------------------------------- #
@dataclass
class Issue:
    code: str
    severity: str  # error | warning | info
    message: str
    measure: int | None = None
    beat: int | None = None
    bbox: tuple[float, float, float, float] | None = None

    def to_dict(self) -> dict:
        d = {"code": self.code, "severity": self.severity, "message": self.message}
        if self.measure is not None:
            d["measure"] = self.measure
        if self.beat is not None:
            d["beat"] = self.beat
        if self.bbox:
            d["bbox"] = [round(v, 1) for v in self.bbox]
        return d


# --------------------------------------------------------------------------- #
# 音乐结构
# --------------------------------------------------------------------------- #
@dataclass
class Note:
    string: int  # 1..6，1 = 高音 E 弦
    fret: int | None  # None 表示死音 / 闷音（谱面写作 x）
    ticks: int
    tech: list[str] = field(default_factory=list)
    confidence: float = 1.0
    bbox: tuple[float, float, float, float] | None = None
    page: int = 1
    # 跨小节 tie 的「接续端」：谱面用 tie 弧把上一小节末尾的同音连到这里，
    # 这个音是 tie 的 destination（导出层据此写 isTieDestination，消除「多一次
    # 起音」）。origin 端不标记（它只是普通音）。
    tie_destination: bool = False

    @property
    def midi(self) -> int | None:
        return self.midi_on(STANDARD_TUNING)

    def midi_on(self, tuning: list[int]) -> int | None:
        """按指定调弦算绝对音高。

        必须能传调弦：四弦贝斯谱（E1 A1 D2 G2）如果按六弦吉他标准调弦算，
        每个音都高两个八度以上；而 string/fret 全都对，是最难发现的一类错。
        """
        idx = self.string - 1
        base = tuning[idx] if 0 <= idx < len(tuning) else STANDARD_TUNING[idx]
        if self.fret is None:
            # 闷音 / 死音（谱面写作 x）：Guitar Pro 语义是 fret=0 + isDead，
            # 音高 = 该弦空弦音高（实测 alphaTab realValue == stringTuning）。
            # 不能返回 None —— 否则对账时闷音永远对不上真值（真值 midi=空弦音高）。
            return base
        return base + self.fret

    def to_dict(self, tuning: list[int] | None = None) -> dict:
        d: dict[str, Any] = {
            "string": self.string,
            "fret": self.fret,
            "duration": tick_to_dur(self.ticks),
            "ticks": self.ticks,
            "midi": self.midi_on(tuning) if tuning else self.midi,
            "confidence": round(self.confidence, 3),
            "page": self.page,
        }
        if self.tech:
            d["tech"] = list(self.tech)
        if self.bbox:
            d["bbox"] = [round(v, 1) for v in self.bbox]
        if self.tie_destination:
            d["tieDestination"] = True
        return d


@dataclass
class Rest:
    """休止符。

    为什么一定要进 IR，而不是让导出层"按缺口补"：
    缺口有两种来源 —— 谱面上真的画了休止符，和抽取器没认出来。两者的
    音乐含义完全相反（一个要保留，一个要人工复核），但补出来的空拍长得
    一模一样。加上 `source` 之后，报告里能分开统计，复核界面也能只标红
    真正需要人看的那种。
    """

    ticks: int
    # glyph=PDF 里确有休止符字形（靠字体+码位认的）
    # rect=PDF 里确有休止符矩形（全休止/二分休止，靠几何+贴边方向认的）
    # inferred=按缺口推出（谱面上没有标记）
    # whole_bar=全休止符按整小节休止处理（拍号非 4/4）
    source: str = "glyph"
    confidence: float = 1.0
    bbox: tuple[float, float, float, float] | None = None
    page: int = 1

    def to_dict(self) -> dict:
        d: dict[str, Any] = {
            "ticks": self.ticks,
            "duration": tick_to_dur(self.ticks),
            "source": self.source,
            "confidence": round(self.confidence, 3),
            "page": self.page,
        }
        if self.bbox:
            d["bbox"] = [round(v, 1) for v in self.bbox]
        return d


@dataclass
class Beat:
    """一拍内的所有音（同弦多音会合并成和弦），或者一个休止符。"""

    start_tick: int
    ticks: int
    notes: list[Note] = field(default_factory=list)
    rest: Rest | None = None
    confidence: float = 1.0
    # 被 tie 连音弧标记（谱面画了弧，表示这个音延续到下一个位置）。
    # 这是「单音 tie 长音」（真值「四分连全音符」）的确定证据，抽取层只打标、
    # 不改时值；延长交给 repair 阶段（必须在拍号传播之后做）。
    tied: bool = False
    # 跨小节 tie：弧右端紧贴小节线，表示这个音**延续到下一小节开头**。
    # 下一小节开头要补一个同音延续（谱面不重复写数字，靠弧表示）。
    tie_across: bool = False
    # 长音和弦：被椭圆圈圈住的和弦（「和弦持续」的谱面证据）。抽取层只打标、
    # 不改时值；延长到 expected_ticks 交给 repair 阶段（必须在拍号传播之后，
    # 否则 3/4 小节的附点二分长音会被按默认 4/4 错算成全音符 1920）。
    # 取值："" 非长音；"hold" 有延续弧的确定长音；"plain" 无延续弧的椭圆圈
    # （可能是短拍号下的整小节长音，也可能是琶音圈，repair 阶段按拍号精判）。
    hold_chord: str = ""
    # 三连音（tuplet）标记：(分子, 分母)。如八分三连音 = (3, 2)，表示「3 个音
    # 占 2 个单位时值」。None = 非 tuplet。IR 里 ticks 存**实际**时值（八分三连音
    # 每个音 = 160 tick），导出层据此反推名义时值（160 × 3/2 = 240 = 八分）再写
    # tuplet 标记，这样 GP 的时间轴和谱面标记同时正确。
    tuplet: tuple[int, int] | None = None

    @property
    def is_rest(self) -> bool:
        return self.rest is not None and not self.notes

    def to_dict(self, tuning: list[int] | None = None) -> dict:
        d: dict[str, Any] = {
            "startTick": self.start_tick,
            "ticks": self.ticks,
            "duration": tick_to_dur(self.ticks),
            "confidence": round(self.confidence, 3),
            "notes": [n.to_dict(tuning) for n in self.notes],
        }
        if self.rest is not None:
            d["rest"] = self.rest.to_dict()
        if self.tuplet is not None:
            d["tuplet"] = [self.tuplet[0], self.tuplet[1]]
        return d


@dataclass
class Measure:
    index: int
    start_tick: int
    time_sig: tuple[int, int] = (4, 4)
    beats: list[Beat] = field(default_factory=list)
    bbox: tuple[float, float, float, float] | None = None
    # 拍号从哪来：glyph / text / symbol（谱面读到）、carried（沿用前一小节）、
    # default（整份谱都没读到，按 4/4 兜底）。不能只看 time_sig 的值 ——
    # 4/4 既可能是"读到的"也可能是"猜的"，后者要报出来。
    time_sig_source: str = "default"
    # 这一小节在原稿里**没有对应的谱表**（多轨总谱某条谱表漏检/本页没有该轨），
    # 是为了让各轨的 masterBar 编号对齐而补出来的空小节。不许和"识别到一整小节
    # 休止"混为一谈：后者的 source 是谱面证据，这里的 source 是 inferred。
    placeholder: bool = False

    @property
    def expected_ticks(self) -> int:
        num, den = self.time_sig
        return num * (4 * PPQ // den)

    @property
    def filled_ticks(self) -> int:
        return sum(b.ticks for b in self.beats)

    def to_dict(self, tuning: list[int] | None = None) -> dict:
        out = {
            "index": self.index,
            "startTick": self.start_tick,
            "timeSignature": list(self.time_sig),
            "timeSigSource": self.time_sig_source,
            "expectedTicks": self.expected_ticks,
            "filledTicks": self.filled_ticks,
            "beats": [b.to_dict(tuning) for b in self.beats],
        }
        # bbox 缺失时**不输出键**，与 Note/Beat/Rest/Issue 的序列化保持一致。
        # 占位小节（原稿没有对应谱表）本就没有坐标，写 null 会让 Schema 的
        # `bbox: 四元数组` 校验失败，进而让整条导出链以退出码 3 结束。
        # 导出器与 overlay 都不读这个键，省略它不丢失任何定位信息。
        if self.bbox:
            out["bbox"] = [round(v, 1) for v in self.bbox]
        if self.placeholder:
            out["placeholder"] = True
        return out


@dataclass
class Track:
    name: str = "Guitar"
    tuning: list[int] = field(default_factory=lambda: list(STANDARD_TUNING))
    capo: int = 0
    measures: list[Measure] = field(default_factory=list)
    # 跨页合并时的稳定身份（gtr1 / gtr2 / bass / drums）。不进 IR：它是抽取层的
    # 内部键，写进 IR 只会让下游以为有什么语义。轨道名会随页面变（第一页有标签
    # 叫 "Guitar I"，第七页没标签只能叫 "Staff 1"），合并必须靠这个键而不是名字。
    column_key: str = ""

    def to_dict(self) -> dict:
        return {
            "name": self.name,
            "tuning": list(self.tuning),
            "capo": self.capo,
            "measures": [m.to_dict(self.tuning) for m in self.measures],
        }


@dataclass
class Score:
    title: str = ""
    page_count: int = 1
    tracks: list[Track] = field(default_factory=list)
    issues: list[Issue] = field(default_factory=list)
    route: str = "vector"  # vector | raster | text-tab
    source: str = ""

    def all_notes(self) -> list[Note]:
        return [n for t in self.tracks for m in t.measures for b in m.beats for n in b.notes]

    def all_rests(self) -> list[Rest]:
        return [b.rest for t in self.tracks for m in t.measures for b in m.beats if b.rest is not None]

    def summary(self) -> dict:
        notes = self.all_notes()
        rests = self.all_rests()
        confs = [n.confidence for n in notes] or [0.0]
        by_sev: dict[str, int] = {}
        for i in self.issues:
            by_sev[i.severity] = by_sev.get(i.severity, 0) + 1
        by_src: dict[str, int] = {}
        for r in rests:
            by_src[r.source] = by_src.get(r.source, 0) + 1
        return {
            "route": self.route,
            "pages": self.page_count,
            "tracks": len(self.tracks),
            "measures": sum(len(t.measures) for t in self.tracks),
            "beats": sum(len(m.beats) for t in self.tracks for m in t.measures),
            "notes": len(notes),
            "rests": len(rests),
            "restsBySource": by_src,
            "meanConfidence": round(sum(confs) / len(confs), 3),
            "issues": by_sev,
        }

    def to_dict(self) -> dict:
        return {
            "scoreIR": "0.1.0",
            "ppq": PPQ,
            "title": self.title,
            "source": self.source,
            "route": self.route,
            "pageCount": self.page_count,
            "tracks": [t.to_dict() for t in self.tracks],
            "issues": [i.to_dict() for i in self.issues],
            "summary": self.summary(),
        }


# --------------------------------------------------------------------------- #
# 校验：把"识别对不对"翻译成"音乐成不成立"
# --------------------------------------------------------------------------- #
def validate(score: Score) -> list[Issue]:
    issues: list[Issue] = []
    for track in score.tracks:
        for m in track.measures:
            # R1 小节时值必须填满拍号
            delta = m.expected_ticks - m.filled_ticks
            if delta != 0:
                issues.append(
                    Issue(
                        code="measure_length_mismatch",
                        severity="error",
                        message=(
                            f"第 {m.index} 小节时值 {m.filled_ticks} ticks，"
                            f"应为 {m.expected_ticks}，{'缺' if delta > 0 else '多'} {abs(delta)}"
                        ),
                        measure=m.index,
                        bbox=m.bbox,
                    )
                )
            # R2 同一拍内不能出现重复弦
            for bi, b in enumerate(m.beats):
                # R5 一拍要么是音，要么是休止符，不能既当休止又挂音
                if b.rest is not None and b.notes:
                    issues.append(
                        Issue(
                            code="rest_and_notes",
                            severity="error",
                            message=f"第 {m.index} 小节第 {bi + 1} 拍同时有休止符和音符",
                            measure=m.index,
                            beat=bi,
                        )
                    )
                # R6 休止符时值必须等于它所占的拍长
                if b.rest is not None and abs(b.rest.ticks - b.ticks) > 0.5:
                    issues.append(
                        Issue(
                            code="rest_duration_mismatch",
                            severity="warning",
                            message=(
                                f"第 {m.index} 小节第 {bi + 1} 拍休止符 {b.rest.ticks} tick，"
                                f"但这一拍占 {b.ticks} tick"
                            ),
                            measure=m.index,
                            beat=bi,
                            bbox=b.rest.bbox,
                        )
                    )
                strings = [n.string for n in b.notes]
                dup = {s for s in strings if strings.count(s) > 1}
                if dup:
                    issues.append(
                        Issue(
                            code="duplicate_string",
                            severity="error",
                            message=f"第 {m.index} 小节第 {bi + 1} 拍出现重复弦 {sorted(dup)}",
                            measure=m.index,
                            beat=bi,
                        )
                    )
                # R3 手型跨度：同拍内按品差判断可弹性
                frets = [n.fret for n in b.notes if n.fret is not None]
                if len(frets) >= 2 and max(frets) - min(frets) > 6:
                    issues.append(
                        Issue(
                            code="wide_stretch",
                            severity="warning",
                            message=(
                                f"第 {m.index} 小节第 {bi + 1} 拍跨度 "
                                f"{min(frets)}–{max(frets)} 品，可能不可弹"
                            ),
                            measure=m.index,
                            beat=bi,
                        )
                    )
                # R4 低置信度
                for n in b.notes:
                    if n.confidence < 0.6:
                        issues.append(
                            Issue(
                                code="low_confidence",
                                severity="warning",
                                message=(
                                    f"第 {m.index} 小节第 {bi + 1} 拍 {n.string} 弦"
                                    f"（信度 {n.confidence:.2f}）需要人工确认"
                                ),
                                measure=m.index,
                                beat=bi,
                                bbox=n.bbox,
                            )
                        )
    return issues
