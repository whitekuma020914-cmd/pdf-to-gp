#!/usr/bin/env python3
"""
ScoreIR JSON  ->  Guitar Pro 7+ (.gp)

纯 Python 版 GPIF 写出器，复现 alphaTab `Gp7Exporter` 的输出格式。

为什么不用 Node/alphaTab，而是自己写：
- 打包成单文件 .exe 需要整条链路都是纯 Python（PyInstaller 不能打包 Node）。
- GPIF 是一个确定性的扁平结构：zip 容器里放 VERSION + BinaryStylesheet +
  PartConfiguration + LayoutConfiguration + score.gpif（XML）。
- 其中 90% 是固定模板（音色定义、乐器集、RSE 音效、通道配置），真正随谱变化的
  只有：Title、每轨的 Name/调弦/弦数、MasterBar 拍号、Bar->Voice->Beat->Note 的
  时值/品/弦/技巧、Rhythm 表。

三条硬规则（沿用 ir2gp.mjs 的设计，一条都不能破）：
1. 小节的拍必须刚好填满拍号。缺口在这里补空拍，写进 report.synthesizedRests。
2. 时值换算不了就报错/降级并留痕，不许四舍五入。
3. h/p/slide 的语义挂在「上一个音」上（alphaTab 约定），必须转一道。

用法：
    from exporter.gp7writer import export_gp
    export_gp(ir_dict, out_path, report_dict)
"""
from __future__ import annotations

import json
import zipfile
from io import BytesIO

PPQ = 480

# --------------------------------------------------------------------------- #
# 时值：tick <-> (NoteValue, dots)
# --------------------------------------------------------------------------- #
# GPIF 的 NoteValue 枚举（与 alphaTab model.Duration 对应，注意 Sixteenth=16th）
DURATIONS = [
    ("Whole", 4),
    ("Half", 2),
    ("Quarter", 1),
    ("Eighth", 0.5),
    ("16th", 0.25),
    ("32nd", 0.125),
]
DOT_MULT = [1, 1.5, 1.75]


def resolve_duration(ticks, ppq):
    """tick -> (notevalue, dots)；返回 None 表示 GP 记谱体系表达不出来。"""
    for notevalue, beats in DURATIONS:
        for dots in range(len(DOT_MULT)):
            v = ppq * beats * DOT_MULT[dots]
            if abs(v - ticks) < 0.5:
                return (notevalue, dots)
    return None


def decompose_rests(ticks, at_tick, ppq):
    """位置感知的休止拆分。只用无附点二进制时值，且起拍位置必须整除时值。"""
    steps = [
        ("Whole", 4 * ppq),
        ("Half", 2 * ppq),
        ("Quarter", ppq),
        ("Eighth", ppq / 2),
        ("16th", ppq / 4),
        ("32nd", ppq / 8),
    ]
    out = []
    left = ticks
    at = at_tick
    while left > 0.5:
        hit = next(
            (s for s in steps if s[1] <= left + 0.5 and abs(at % s[1]) < 0.5), None
        )
        if hit is None:
            break
        out.append({"notevalue": hit[0], "dots": 0, "ticks": hit[1]})
        left -= hit[1]
        at += hit[1]
    return out, left


def decompose(ticks, ppq):
    """把一段 tick 拆成若干个可记谱的拍（贪心：先大后小）。"""
    out = []
    left = ticks
    cands = []
    for notevalue, beats in DURATIONS:
        for dots in range(len(DOT_MULT)):
            cands.append((notevalue, dots, ppq * beats * DOT_MULT[dots]))
    cands.sort(key=lambda c: -c[2])
    while left > 0.5:
        hit = next((c for c in cands if c[2] <= left + 0.5), None)
        if hit is None:
            break
        out.append({"notevalue": hit[0], "dots": hit[1], "ticks": hit[2]})
        left -= hit[2]
    return out, left


# --------------------------------------------------------------------------- #
# 技巧别名（IR 记法 -> alphaTab/GP 字段）
# --------------------------------------------------------------------------- #
TECH_ALIAS = {
    "hammer_on": "hammer",
    "hammer": "hammer",
    "pull_off": "pull",
    "pull": "pull",
    "slide_up": "slide_up",
    "slide_down": "slide_down",
    "/": "slide_up",
    "\\": "slide_down",
    "vibrato": "vibrato",
    "~": "vibrato",
    "palm_mute": "palm_mute",
    "let_ring": "let_ring",
    "harmonic": "harmonic",
    "dead": "dead",
}


def normalize_tech(tech):
    return [TECH_ALIAS.get(str(t).lower(), str(t).lower()) for t in (tech or [])]


# --------------------------------------------------------------------------- #
# 音高：midi -> (step, accidental, octave)
# --------------------------------------------------------------------------- #
_STEP_NAMES = ["C", "C", "D", "D", "E", "F", "F", "G", "G", "A", "A", "B"]
_STEP_ACC = ["", "#", "", "#", "", "", "#", "", "#", "", "#", "", ""]


def midi_to_pitch(midi):
    """midi -> (step, accidental, octave)。

    alphaTab 的 octave 约定是 `octave = midi // 12`（C 在每个 octave 边界，
    即 C4=60 -> octave 5），不是科学音高记法的 `midi // 12 - 1`。
    """
    if midi is None:
        return ("C", "", 0)
    m = int(round(midi))
    octave = m // 12
    pc = m % 12
    return (_STEP_NAMES[pc], _STEP_ACC[pc], octave)


# --------------------------------------------------------------------------- #
# 调弦预设
# --------------------------------------------------------------------------- #
TUNING_PRESETS = {
    "40 45 50 55 59 64": ("Guitar Standard Tuning", "Bass"),
    "43 48 52 57 62 67": ("Guitar Drop D Tuning", "Bass"),
    "28 33 38 43": ("Bass Standard Tuning", "Bass"),
}


def _tuning_label(values):
    key = " ".join(str(v) for v in values)
    return TUNING_PRESETS.get(key, (f"Custom {len(values)}-string", "Bass"))[0]


def _instrument_name(values):
    # alphaTab 的 Gp7Exporter 对所有轨统一用钢弦吉他音色（GM program 25），
    # 不管弦数。贝斯轨也是 Steel Guitar。
    return "Steel Guitar"


def _instrument_type(values):
    return "steelGuitar"


# --------------------------------------------------------------------------- #
# 固定模板
# --------------------------------------------------------------------------- #
def _cdata(s):
    return f"<![CDATA[{s}]]>"


HEADER_PREFIX = (
    '<?xml version="1.0" encoding="utf-8"?><GPIF>'
    "<GPVersion>8.1.3</GPVersion>"
    '<GPRevision required="12024" recommended="13000">13007</GPRevision>'
    "<Encoding><EncodingDescription>GP8</EncodingDescription>"
    "<!-- Written by pdf-to-gp (pure-python gp7writer) --></Encoding>"
    "<Score>"
)

SCORE_HEADER_TMPL = (
    "<SubTitle><![CDATA[]]></SubTitle><Artist><![CDATA[]]></Artist><Album><![CDATA[]]></Album>"
    "<Words><![CDATA[]]></Words><Music><![CDATA[]]></Music>"
    "<WordsAndMusic><![CDATA[]]></WordsAndMusic><Copyright><![CDATA[]]></Copyright>"
    "<Tabber><![CDATA[]]></Tabber><Instructions><![CDATA[]]></Instructions>"
    "<Notices><![CDATA[]]></Notices><FirstPageHeader><![CDATA[]]></FirstPageHeader>"
    "<FirstPageFooter><![CDATA[]]></FirstPageFooter><PageHeader><![CDATA[]]></PageHeader>"
    "<PageFooter><![CDATA[]]></PageFooter><ScoreSystemsDefaultLayout>3</ScoreSystemsDefaultLayout>"
    "<ScoreSystemsLayout></ScoreSystemsLayout><ScoreZoomPolicy>Value</ScoreZoomPolicy>"
    "<ScoreZoom>1</ScoreZoom><MultiVoice>1></MultiVoice></Score>"
)

MASTERTRACK_TMPL = (
    "<MasterTrack><Tracks>{track_ids}</Tracks><Automations>"
    "<Automation><Type>Tempo</Type><Linear>false</Linear><Bar>0</Bar>"
    "<Position>0</Position><Visible>true</Visible><Value>{tempo} 2</Value>"
    "</Automation></Automations></MasterTrack><AudioTracks/>"
)

TRACK_TMPL = (
    '<Track id="{id}"><Name>{name}</Name><ShortName>{name}</ShortName>'
    "<Color>200 0 0</Color><SystemsDefautLayout>3</SystemsDefautLayout>"
    "<SystemsLayout></SystemsLayout><AutoBrush/><PalmMute>0</PalmMute>"
    "<PlayingStyle>StringedPick</PlayingStyle><UseOneChannelPerString/>"
    "<IconId>1</IconId><InstrumentSet><Name>{instrument_name}</Name>"
    "<Type>{instrument_type}</Type><LineCount>{line_count}</LineCount>"
    "<Elements><Element><Name>Pitched</Name><Type>pitched</Type>"
    "<SoundbankName></SoundbankName><Articulations><Articulation><Name></Name>"
    "<StaffLine>0</StaffLine><Noteheads>noteheadBlack noteheadHalf noteheadWhole</Noteheads>"
    "<TechniquePlacement>outside</TechniquePlacement><TechniqueSymbol></TechniqueSymbol>"
    "<InputMidiNumbers></InputMidiNumbers><OutputRSESound></OutputRSESound>"
    "<OutputMidiNumber>0</OutputMidiNumber></Articulation></Articulations>"
    "</Element></Elements></InstrumentSet>"
    "<Transpose><Chromatic>0</Chromatic><Octave>0</Octave></Transpose>"
    '<RSE><ChannelStrip version="E56"><Parameters>0.5 0.5 0.5 0.5 0.5 0.5 '
    "0.5 0.5 0.5 1 0.5 0.5 0.9375 0.5 0.5 0.5</Parameters></ChannelStrip></RSE>"
    "<ForcedSound>-1</ForcedSound><MidiConnection><Port>1</Port><PrimaryChannel>0</PrimaryChannel>"
    "<SecondaryChannel>0</SecondaryChannel><ForeOneChannelPerString>false</ForeOneChannelPerString>"
    "</MidiConnection><PlaybackState>Default</PlaybackState><AudioEngineState>MIDI</AudioEngineState>"
    '<Lyrics dispatched="true"/>'
)

STAFF_TMPL = (
    "<Staves><Staff><Properties>"
    '<Property name="CapoFret"><Fret>0</Fret></Property>'
    '<Property name="FretCount"><Fret>24</Fret></Property>'
    '<Property name="Tuning"><Pitches>{tuning}</Pitches><Label>{tuning_label}</Label>'
    "<LabelVisible>{label_visible}</LabelVisible><Flat/><Instrument>{instrument_short}</Instrument></Property>"
    '<Property name="PartialCapoFret"><Fret>0</Fret></Property>'
    '<Property name="PartialCapoStringFlags"><Bitset>{bitset}</Bitset></Property>'
    '<Property name="TuningFlat"><Enable/></Property>'
    '<Property name="DiagramCollection"><Items/></Property>'
    '<Property name="DiagramWorkingSet"><Items/></Property>'
    "</Properties></Staff></Staves>"
)

SOUND_TMPL = (
    "<Sounds><Sound><Name><![CDATA[Track_{id}_Initial]]></Name>"
    "<Label><![CDATA[Track_{id}_Initial]]></Label>"
    "<Path><![CDATA[Midi/{program}]]></Path><Role><![CDATA[Factory]]></Role>"
    "<MIDI><LSB>0</LSB><MSB>0</MSB><Program>{program}</Program></MIDI></Sound></Sounds>"
    "<Automations><Automation><Type>Sound</Type><Linear>false</Linear><Bar>0</Bar>"
    "<Position>0</Position><Visible>true</Visible>"
    "<Value><![CDATA[Midi/{program};Track_{id}_Initial;Factory]]></Value>"
    "</Automation></Automations>"
)

MASTERBAR_TMPL = (
    "<MasterBar><Key><AccidentalCount>0</AccidentalCount><Mode>Major</Mode>"
    "<Sharps>Sharps</Sharps></Key><Time>{num}/{den}</Time><Bars>{bar_id}</Bars></MasterBar>"
)

BAR_TMPL = '<Bar id="{id}"><Voices>{voices}</Voices><Clef>{clef}</Clef></Bar>'

VOICE_TMPL = '<Voice id="{id}"><Beats>{beats}</Beats></Voice>'

BEAT_TMPL = (
    '<Beat id="{id}"><Dynamic>MF</Dynamic><Rhythm ref="{rhythm}"/>'
    "<ConcertPitchStemOrientation>Undefined</ConcertPitchStemOrientation>"
    "{notes_block}{properties}<XProperties/></Beat>"
)


def _notes_block(beat_notes):
    """有 note 时输出 <Notes>...</Notes>，空时输出空串（alphaTab 对休止拍省略 <Notes>）。"""
    if not beat_notes:
        return ""
    return "<Notes>" + " ".join(map(str, beat_notes)) + "</Notes>"

RHYTHM_TMPL = '<Rhythm id="{id}">{dots}<NoteValue>{notevalue}</NoteValue>{tuplet}</Rhythm>'

NOTE_TMPL = (
    '<Note id="{id}"><Properties>'
    '<Property name="ConcertPitch"><Pitch><Step>{step}</Step>'
    "<Accidental>{acc}</Accidental><Octave>{octave}</Octave></Pitch></Property>"
    '<Property name="TransposedPitch"><Pitch><Step>{step}</Step>'
    "<Accidental>{acc}</Accidental><Octave>{octave}</Octave></Pitch></Property>"
    '<Property name="String"><String>{string}</String></Property>'
    '<Property name="Fret"><Fret>{fret}</Fret></Property>'
    '<Property name="Midi"><Number>{midi}</Number></Property>'
    "{tech_props}</Properties>{tie}{vibrato}<InstrumentArticulation>0</InstrumentArticulation></Note>"
)

# 技巧对应的 GPIF Property 模板
TECH_PROP_TMPL = {
    "vibrato": '<Property name="Vibrato"><Type>Slight</Type></Property>',
    "palm_mute": '<Property name="PalmMuted"><Enable/></Property>',
    "let_ring": '<Property name="LetRing"><Enable/></Property>',
    "harmonic": '<Property name="HarmonicType"><HType>Natural</HType></Property>',
}

# 固定容器文件（从 alphaTab 输出反推）
BINARY_STYLESHEET = bytes.fromhex(
    "0000000f1d5374616e646172644e6f746174696f6e2f6869646544796e616d696373000018"
    "53797374656d2f627261636b6572457874656e644d6f646501000000011d476c6f62616c"
    "2f75736553797374656d5369676e536570617261746f72000014476c6f62616c2f446973"
    "706c617954756e696e67000111476c6f62616c2f4472617743686f726473000117537973"
    "74656d2f6472617743686f7264496e53636f726500001a53797374656d2f747261636b4e"
    "616d654d6f646553696e676c6501000000001953797374656d2f747261636b4e616d654d"
    "6f64654d756c746901000000002253797374656d2f73686f7274547261636b4e616d654f"
    "6e466972737453797374656d00012353797374656d2f73686f7274547261636b4e616d65"
    "4f6e4f7468657253797374656d7300012753797374656d2f686f72697a6f6e74616c5472"
    "61636b4e616d654f6e466972737453797374656d00002853797374656d2f686f72697a6f"
    "6e74616c547261636b4e616d654f6e4f7468657253797374656d7300001753797374656d"
    "2f457874656e6465644261724c696e657300001753797374656d2f626172496e64657844"
    "72617754797065010000000118476c6f62616c2f54756e696e67446973706c61794d6f64"
    "650100000002"
)
PART_CONFIGURATION = bytes.fromhex("0000000200000000010200000000010200000001")
LAYOUT_CONFIGURATION = bytes.fromhex("000000040000ffff")


# --------------------------------------------------------------------------- #
# Builder
# --------------------------------------------------------------------------- #
class _Builder:
    def __init__(self, ir, report):
        self.ir = ir
        self.report = report
        self.ppq = ir.get("ppq", PPQ)
        self.note_seq = 0
        self.beat_seq = 0
        self.rhythm_cache = {}
        self.rhythms_xml = []
        self._all_notes = []  # 收集所有 note dict，最后统一渲染成 XML

    def get_rhythm(self, notevalue, dots, tuplet):
        key = (notevalue, dots, tuplet[0] if tuplet else None, tuplet[1] if tuplet else None)
        if key in self.rhythm_cache:
            return self.rhythm_cache[key]
        rid = len(self.rhythm_cache)
        dots_xml = f'<AugmentationDot count="{dots}"/>' if dots > 0 else ""
        tuplet_xml = ""
        if tuplet:
            tuplet_xml = (
                f"<Tuplet><Numerator>{tuplet[0]}</Numerator>"
                f"<Denominator>{tuplet[1]}</Denominator></Tuplet>"
            )
        self.rhythms_xml.append(
            RHYTHM_TMPL.format(id=rid, notevalue=notevalue, dots=dots_xml, tuplet=tuplet_xml)
        )
        self.rhythm_cache[key] = rid
        return rid

    def add_notes(self, beat_notes, ir_beat, measure_idx, last_by_string, string_count):
        """往 beat 加 note，返回 note 数量。

        采用「先存 dict、最后统一渲染」的方式：因为 hammer/pull/slide 的语义
        挂在「上一个音（源音）」上，需要回溯修改前一个 note 的字段，存 dict 便于
        原地修改（通过 last_by_string 存前一个 note dict 的引用）。
        """
        notes = list(ir_beat.get("notes") or [])
        for ir_note in notes:
            note_id = self.note_seq
            self.note_seq += 1
            beat_notes.append(note_id)

            # 弦号翻转：IR string 1 = 最高弦（1-based），GPIF <String> 是 0-based
            # 且 0 = 最低弦。alphaTab 内存里 note.string 是 1=最低弦（1-based），
            # Gp7Exporter 写 GPIF 时输出 note.string - 1（0-based）。
            # 所以最终：gpif_string = stringCount - ir_string。
            gp_string = string_count - (ir_note.get("string") or 1)
            dead = ir_note.get("fret") is None
            fret = 0 if dead else ir_note.get("fret")
            midi = ir_note.get("midi")
            step, acc, octave = midi_to_pitch(midi)

            techs = normalize_tech(ir_note.get("tech"))

            # note 的累积状态（会被后续 h/p/slide 回溯修改）
            note_rec = {
                "id": note_id,
                "step": step,
                "acc": acc,
                "octave": octave,
                "string": gp_string,
                "fret": fret,
                "midi": midi,
                "dead": dead,
                "tie_origin": False,      # tie 源音（持续到下一小节）
                "tie_dest": False,        # tie 目标音（接续端）
                "hopo_origin": False,     # hammer/pull 源音
                "hopo_dest": False,       # hammer/pull 目标音
                "slide_out": False,       # slide 源音
                "slide_in": False,        # slide 目标音
                "vibrato": False,
                "palm_mute": False,
                "let_ring": False,
                "harmonic": False,
            }

            # 跨小节 tie：当前音是「目标音」，前一个同弦音是「源音」
            if ir_note.get("tieDestination") is True:
                note_rec["tie_dest"] = True
                prev = last_by_string.get(gp_string)
                if prev:
                    prev["tie_origin"] = True

            for t in techs:
                if t == "dead":
                    note_rec["dead"] = True
                    note_rec["fret"] = 0
                    note_rec["string"] = 0  # GP 里死音 String=0
                elif t == "vibrato":
                    note_rec["vibrato"] = True
                elif t == "palm_mute":
                    note_rec["palm_mute"] = True
                elif t == "let_ring":
                    note_rec["let_ring"] = True
                elif t == "harmonic":
                    note_rec["harmonic"] = True
                elif t in ("hammer", "pull", "slide_up", "slide_down"):
                    # 语义挂在「上一个音」上
                    prev = last_by_string.get(gp_string)
                    if not prev:
                        self.report["unsupported"].append(
                            {
                                "code": f"orphan_{t}",
                                "detail": f"第 {measure_idx+1} 小节 {ir_note.get('string')} 弦的 {t} 找不到源音，已丢弃",
                            }
                        )
                    else:
                        if t in ("hammer", "pull"):
                            prev["hopo_origin"] = True
                            note_rec["hopo_dest"] = True
                        elif t == "slide_up":
                            prev["slide_out"] = True
                            note_rec["slide_in"] = True
                        else:
                            prev["slide_out"] = True
                            note_rec["slide_in"] = True
                else:
                    self.report["unsupported"].append(
                        {
                            "code": f"unknown_tech:{t}",
                            "detail": f"第 {measure_idx+1} 小节 {ir_note.get('string')} 弦技巧 {t} 暂不支持",
                        }
                    )

            self._all_notes.append(note_rec)
            last_by_string[gp_string] = note_rec

        return len(notes)

    def _render_note(self, r):
        """根据 note dict 渲染成 GPIF <Note> XML。"""
        tech_props = []
        if r["dead"]:
            tech_props.append('<Property name="Muted"><Enable/></Property>')
        if r["hopo_origin"]:
            tech_props.append('<Property name="HopoOrigin"><Enable/></Property>')
        if r["hopo_dest"]:
            tech_props.append('<Property name="HopoDestination"><Enable/></Property>')
        if r["slide_out"]:
            tech_props.append('<Property name="Slide"><Flags>1</Flags></Property>')
        if r["slide_in"]:
            tech_props.append('<Property name="Slide"><Flags>16</Flags></Property>')
        if r["palm_mute"]:
            tech_props.append('<Property name="PalmMuted"><Enable/></Property>')
        if r["let_ring"]:
            tech_props.append('<Property name="LetRing"><Enable/></Property>')
        if r["harmonic"]:
            tech_props.append('<Property name="HarmonicType"><HType>Natural</HType></Property>')

        # tie 是独立 <Tie> 标签，在 </Properties> 之后
        if r["tie_origin"]:
            tie_xml = '<Tie origin="true" destination="false"/>'
        elif r["tie_dest"]:
            tie_xml = '<Tie origin="false" destination="true"/>'
        else:
            tie_xml = ""

        # vibrato 是 <Vibrato> 标签，在 </Properties> 之后
        vibrato_xml = "<Vibrato>Slight</Vibrato>" if r["vibrato"] else ""

        return NOTE_TMPL.format(
            id=r["id"], step=r["step"], acc=r["acc"], octave=r["octave"],
            string=r["string"], fret=r["fret"], midi=r["midi"] if r["midi"] is not None else "",
            tech_props="".join(tech_props), tie=tie_xml, vibrato=vibrato_xml,
        )

    def emit_rests(self, voice_beat_ids, ticks, measure_idx, reason, at_tick):
        """补休止，返回补的 tick 数。"""
        if ticks <= 0.5:
            return 0
        rest, leftover = decompose_rests(ticks, at_tick, self.ppq)
        for r in rest:
            beat_id = self.beat_seq
            self.beat_seq += 1
            voice_beat_ids.append(beat_id)
            rhythm_id = self.get_rhythm(r["notevalue"], r["dots"], None)
            self.beats_xml.append(
                BEAT_TMPL.format(id=beat_id, rhythm=rhythm_id,
                                 notes_block="", properties="<Properties/>")
            )
        emitted = sum(r["ticks"] for r in rest)
        if emitted > 0.5:
            self.report["synthesizedRests"].append(
                {"measure": measure_idx + 1, "atTick": at_tick, "ticks": emitted, "reason": reason}
            )
        if leftover > 0.5:
            self.report["warnings"].append(
                f"第 {measure_idx+1} 小节有 {leftover} tick 无法记谱"
                f"（约 {leftover/self.ppq:.3f} 拍，最小记谱单位是 32 分音符）"
            )
        return emitted

    def record_rest(self, ir_beat, measure_idx, ticks):
        self.report["detectedRests"].append(
            {
                "measure": measure_idx + 1,
                "startTick": ir_beat.get("startTick", 0),
                "ticks": ticks,
                "source": (ir_beat.get("rest") or {}).get("source"),
                "confidence": (ir_beat.get("rest") or {}).get("confidence"),
            }
        )

    def build(self):
        tracks = self.ir.get("tracks", [])
        if not tracks:
            raise ValueError("IR 里没有 tracks")

        measure_counts = [len(t.get("measures", [])) for t in tracks]
        bar_count = max(measure_counts) if measure_counts else 0
        if len(set(measure_counts)) > 1:
            self.report["warnings"].append(
                f"各轨小节数不一致 {measure_counts}，按最大值 {bar_count} 建 masterBar"
            )

        masterbars_xml = []
        bars_xml = []
        voices_xml = []
        self.beats_xml = []
        notes_xml = []

        # --- MasterBars ---
        # 每个 MasterBar 的 <Bars> 要列出**所有轨**在该位置的小节 id。
        # 小节 id 是全局的：ti * bar_count + bar_index（与 voice_id 同构）。
        first_measures = tracks[0].get("measures", [])
        for i in range(bar_count):
            if i < len(first_measures) and first_measures[i]:
                sig = first_measures[i].get("timeSignature", [4, 4])
            else:
                sig = [4, 4]
            bar_ids = " ".join(str(ti * bar_count + i) for ti in range(len(tracks)))
            masterbars_xml.append(MASTERBAR_TMPL.format(num=sig[0], den=sig[1], bar_id=bar_ids))

        all_track_xml = []
        track_ids = []

        for ti, ir_track in enumerate(tracks):
            track_ids.append(str(ti))
            name = ir_track.get("name") or f"Guitar {ti+1}"
            tuning = list(ir_track.get("tuning") or [64, 59, 55, 50, 45, 40])
            string_count = len(tuning)
            program = ir_track.get("program") or 25

            track_xml = TRACK_TMPL.format(
                id=ti, name=_cdata(name),
                instrument_name=_instrument_name(tuning),
                instrument_type=_instrument_type(tuning),
                line_count=string_count,
            )
            # GPIF 的 Tuning Pitches 是「低音到高音」顺序（GP 内部约定），
            # 而 IR 的 tuning 是「高音到低音」（吉他 1 弦到 6 弦），需要反转。
            gp_tuning = list(reversed(tuning))
            tuning_str = " ".join(str(v) for v in gp_tuning)
            bitset = "0" * string_count
            label = _tuning_label(gp_tuning)
            label_visible = "true" if tuning_str in TUNING_PRESETS else "false"
            staff_xml = STAFF_TMPL.format(
                tuning=tuning_str, tuning_label=_cdata(label),
                label_visible=label_visible,
                instrument_short="Bass" if string_count <= 4 else "Bass",
                bitset=bitset,
            )
            sound_xml = SOUND_TMPL.format(id=ti, program=program)
            track_xml += staff_xml + sound_xml + "</Track>"
            all_track_xml.append(track_xml)

            last_by_string = {}

            for mi in range(bar_count):
                measures = ir_track.get("measures", [])
                ir_measure = measures[mi] if mi < len(measures) else None

                expected = 4 * self.ppq
                if ir_measure:
                    if ir_measure.get("timeSignature"):
                        sig = ir_measure["timeSignature"]
                        expected = sig[0] * (4 * self.ppq // sig[1])
                    elif ir_measure.get("expectedTicks"):
                        expected = ir_measure["expectedTicks"]

                voice_id = ti * bar_count + mi
                voice_beat_ids = []

                if not ir_measure:
                    rest_ticks = self.emit_rests(voice_beat_ids, expected, mi, "missing_measure", 0)
                    self.report["restOnlyBars"].append(
                        {"measure": mi + 1, "ticks": int(round(rest_ticks)), "reason": "missing_measure"}
                    )
                    bars_xml.append(BAR_TMPL.format(id=voice_id, voices=f"{voice_id} -1 -1 -1", clef="G2"))
                    voices_xml.append(VOICE_TMPL.format(id=voice_id, beats=" ".join(map(str, voice_beat_ids))))
                    continue

                beats = sorted(ir_measure.get("beats", []), key=lambda b: b.get("startTick", 0))
                cursor = 0
                note_count = 0
                rest_mark = len(self.report["detectedRests"])

                for ir_beat in beats:
                    start_tick = ir_beat.get("startTick", 0)
                    if start_tick > cursor + 0.5:
                        cursor += self.emit_rests(voice_beat_ids, start_tick - cursor, mi, "gap_fill", cursor)
                    if abs(start_tick - cursor) > 0.5:
                        self.report["startTickDrift"].append(
                            {"measure": mi + 1, "irStartTick": start_tick,
                             "emittedStartTick": cursor, "delta": cursor - start_tick}
                        )

                    beat_ticks = ir_beat.get("ticks", 0)
                    if ir_beat.get("rest"):
                        rest_ticks = ir_beat["rest"].get("ticks") or ir_beat.get("ticks", 0)
                        if abs(rest_ticks - ir_beat.get("ticks", 0)) > 0.5:
                            self.report["warnings"].append(
                                f"第 {mi+1} 小节 @tick {start_tick} 的休止符声明 {rest_ticks} tick，"
                                f"拍长 {ir_beat.get('ticks', 0)} tick，按休止符写"
                            )
                        beat_ticks = rest_ticks
                    elif ir_beat.get("notes"):
                        note_ticks = max(n.get("ticks") or ir_beat.get("ticks", 0) for n in ir_beat["notes"])
                        if abs(note_ticks - ir_beat.get("ticks", 0)) > 0.5:
                            shorter = note_ticks < ir_beat.get("ticks", 0)
                            self.report["durationAdjustments"].append(
                                {"measure": mi + 1, "startTick": start_tick,
                                 "irTicks": ir_beat.get("ticks", 0),
                                 "emittedTicks": min(note_ticks, ir_beat.get("ticks", 0)),
                                 "reason": "note_shorter_than_beat" if shorter else "note_longer_than_beat"}
                            )
                            beat_ticks = min(note_ticks, ir_beat.get("ticks", 0))

                    tuplet = (
                        ir_beat.get("tuplet")
                        if isinstance(ir_beat.get("tuplet"), list) and len(ir_beat.get("tuplet", [])) == 2
                        else None
                    )
                    resolve_ticks = (beat_ticks * tuplet[0] / tuplet[1]) if tuplet else beat_ticks
                    res = resolve_duration(resolve_ticks, self.ppq)

                    if res is None:
                        near = decompose(beat_ticks, self.ppq)[0]
                        self.report["durationAdjustments"].append(
                            {"measure": mi + 1, "startTick": start_tick,
                             "irTicks": beat_ticks,
                             "emittedTicks": near[0]["ticks"] if near else 0,
                             "reason": "not_representable"}
                        )
                        if near:
                            n = near[0]
                            beat_id = self.beat_seq
                            self.beat_seq += 1
                            voice_beat_ids.append(beat_id)
                            rhythm_id = self.get_rhythm(n["notevalue"], n["dots"], None)
                            beat_notes = []
                            note_count += self.add_notes(beat_notes, ir_beat, mi, last_by_string, string_count)
                            self.beats_xml.append(
                                BEAT_TMPL.format(id=beat_id, rhythm=rhythm_id,
                                                 notes_block=_notes_block(beat_notes),
                                                 properties="<Properties/>")
                            )
                            cursor += n["ticks"]
                            if ir_beat.get("rest"):
                                self.record_rest(ir_beat, mi, n["ticks"])
                            remainder = beat_ticks - n["ticks"]
                            if remainder > 0.5:
                                cursor += self.emit_rests(voice_beat_ids, remainder, mi, "duration_remainder", cursor)
                        continue

                    notevalue, dots = res
                    beat_id = self.beat_seq
                    self.beat_seq += 1
                    voice_beat_ids.append(beat_id)
                    rhythm_id = self.get_rhythm(notevalue, dots, tuplet)
                    beat_notes = []
                    note_count += self.add_notes(beat_notes, ir_beat, mi, last_by_string, string_count)
                    self.beats_xml.append(
                        BEAT_TMPL.format(id=beat_id, rhythm=rhythm_id,
                                         notes_block=_notes_block(beat_notes),
                                         properties="<Properties/>")
                    )
                    cursor += beat_ticks
                    if ir_beat.get("rest"):
                        self.record_rest(ir_beat, mi, beat_ticks)

                if cursor < expected - 0.5:
                    cursor += self.emit_rests(voice_beat_ids, expected - cursor, mi, "tail_fill", cursor)
                elif cursor > expected + 0.5:
                    self.report["warnings"].append(
                        f"第 {mi+1} 小节溢出 {cursor - expected} tick（内容超出拍号），GP 里会显示为不完整小节"
                    )

                if note_count == 0:
                    self.report["restOnlyBars"].append(
                        {"measure": mi + 1, "ticks": int(round(cursor)),
                         "restDetected": len(self.report["detectedRests"]) > rest_mark}
                    )

                bars_xml.append(BAR_TMPL.format(id=voice_id, voices=f"{voice_id} -1 -1 -1", clef="G2"))
                voices_xml.append(VOICE_TMPL.format(id=voice_id, beats=" ".join(map(str, voice_beat_ids))))

        # 所有轨的 note 收集完毕后，统一渲染（note id 全局唯一）
        notes_xml = [self._render_note(r) for r in self._all_notes]

        # --- 组装 ---
        title = self.ir.get("title") or ""
        tempo = self.ir.get("tempo") or 120

        xml = HEADER_PREFIX
        xml += f"<Title>{_cdata(title)}</Title>"
        xml += SCORE_HEADER_TMPL
        xml += MASTERTRACK_TMPL.format(track_ids=" ".join(track_ids), tempo=tempo)
        xml += "<Tracks>" + "".join(all_track_xml) + "</Tracks>"
        xml += "<MasterBars>" + "".join(masterbars_xml) + "</MasterBars>"
        xml += "<Bars>" + "".join(bars_xml) + "</Bars>"
        xml += "<Voices>" + "".join(voices_xml) + "</Voices>"
        xml += "<Beats>" + "".join(self.beats_xml) + "</Beats>"
        xml += "<Notes>" + "".join(notes_xml) + "</Notes>"
        xml += "<Rhythms>" + "".join(self.rhythms_xml) + "</Rhythms>"
        xml += "</GPIF>"

        return xml


# --------------------------------------------------------------------------- #
# 顶层导出
# --------------------------------------------------------------------------- #
def export_gp(ir, out_path, report=None):
    """IR dict -> 写 .gp 文件，返回字节数。"""
    if report is None:
        report = {}
    report.setdefault("synthesizedRests", [])
    report.setdefault("detectedRests", [])
    report.setdefault("restOnlyBars", [])
    report.setdefault("startTickDrift", [])
    report.setdefault("durationAdjustments", [])
    report.setdefault("unsupported", [])
    report.setdefault("warnings", [])

    builder = _Builder(ir, report)
    gpif = builder.build()

    buf = BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("VERSION", "7.0")
        z.writestr("Content/", "")
        z.writestr("Content/BinaryStylesheet", BINARY_STYLESHEET)
        z.writestr("Content/PartConfiguration", PART_CONFIGURATION)
        z.writestr("Content/LayoutConfiguration", LAYOUT_CONFIGURATION)
        z.writestr("Content/score.gpif", gpif)

    data = buf.getvalue()
    with open(out_path, "wb") as f:
        f.write(data)

    report["bytes"] = len(data)
    report["isZipContainer"] = data[:2] == b"PK"
    # 统计字段（供 report 使用）
    tracks = ir.get("tracks", [])
    report["tracks"] = len(tracks)
    report["measures"] = max((len(t.get("measures", [])) for t in tracks), default=0)
    report["beats"] = sum(len(m.get("beats", [])) for t in tracks for m in t.get("measures", []))
    report["notes"] = sum(
        len(b.get("notes", [])) for t in tracks for m in t.get("measures", []) for b in m.get("beats", [])
    )
    return len(data)


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #
def _cli():
    import argparse

    ap = argparse.ArgumentParser(description="ScoreIR JSON -> .gp（纯 Python）")
    ap.add_argument("ir_json", help="输入 IR json")
    ap.add_argument("-o", "--out", help="输出 .gp 路径")
    ap.add_argument("--report", help="导出报告路径")
    args = ap.parse_args()

    with open(args.ir_json, "r", encoding="utf-8") as f:
        ir = json.load(f)

    out = args.out or args.ir_json.replace(".ir.json", "").replace(".json", "") + ".gp"
    report_path = args.report or out.replace(".gp", ".export.json")

    report = {}
    n = export_gp(ir, out, report)
    report["input"] = args.ir_json
    report["output"] = out
    report["ppq"] = ir.get("ppq", PPQ)
    report["tracks"] = len(ir.get("tracks", []))
    report["measures"] = max((len(t.get("measures", [])) for t in ir.get("tracks", [])), default=0)
    report["notes"] = sum(
        len(b.get("notes", []))
        for t in ir.get("tracks", [])
        for m in t.get("measures", [])
        for b in m.get("beats", [])
    )
    report["beats"] = sum(
        len(m.get("beats", []))
        for t in ir.get("tracks", [])
        for m in t.get("measures", [])
    )

    with open(report_path, "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)

    print(f"GP  : {out}  ({n} 字节, ZIP={report['isZipContainer']})")
    print(
        f"轨/小节/拍/音: {report['tracks']} / {report['measures']} / {report['beats']} / {report['notes']}"
        f"   识别休止={len(report['detectedRests'])}  补休止={len(report['synthesizedRests'])}"
        f"  起拍偏移={len(report['startTickDrift'])}"
        f"  时值降级={len(report['durationAdjustments'])}  不支持技巧={len(report['unsupported'])}"
    )
    for w in report["warnings"]:
        print(f"WARN {w}")
    for u in report["unsupported"][:8]:
        print(f"SKIP {u.get('detail', '')}")
    print(f"报告: {report_path}")


if __name__ == "__main__":
    _cli()
