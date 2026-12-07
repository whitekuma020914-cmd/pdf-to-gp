"""ScoreIR 的 JSON Schema —— 前后端之间的契约。

后端出 IR，前端 alphaTab 渲染 + 复核，导出服务转 .gp。
三方只认这一份 schema，就不会出现"预览和导出不一致"。
"""

SCHEMA = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "$id": "https://example.com/schemas/scoreir-0.1.0.json",
    "title": "ScoreIR",
    "type": "object",
    "required": ["scoreIR", "ppq", "tracks", "issues"],
    "properties": {
        "scoreIR": {"type": "string", "const": "0.1.0"},
        "ppq": {"type": "integer", "minimum": 96},
        "title": {"type": "string"},
        "source": {"type": "string"},
        "route": {"enum": ["vector", "raster", "text-tab"]},
        "pageCount": {"type": "integer", "minimum": 1},
        "tracks": {"type": "array", "items": {"$ref": "#/$defs/track"}},
        "issues": {"type": "array", "items": {"$ref": "#/$defs/issue"}},
        "summary": {"type": "object"},
    },
    "$defs": {
        "bbox": {
            "type": "array",
            "items": {"type": "number"},
            "minItems": 4,
            "maxItems": 4,
            "description": "PDF 用户坐标系下的 [x0,y0,x1,y1]，用于原图定位与人工复核",
        },
        "issue": {
            "type": "object",
            "required": ["code", "severity", "message"],
            "properties": {
                "code": {"type": "string"},
                "severity": {"enum": ["error", "warning", "info"]},
                "message": {"type": "string"},
                "measure": {"type": "integer"},
                "beat": {"type": "integer"},
                "bbox": {"$ref": "#/$defs/bbox"},
            },
        },
        "note": {
            "type": "object",
            "required": ["string", "fret", "ticks", "duration", "confidence"],
            "properties": {
                "string": {"type": "integer", "minimum": 1, "maximum": 8},
                "fret": {"type": ["integer", "null"], "minimum": 0, "maximum": 36},
                "duration": {
                    "anyOf": [
                        {
                            "enum": [
                                "whole", "half", "quarter", "eighth", "16th", "32nd",
                                "dotted_whole", "dotted_half", "dotted_quarter",
                                "dotted_eighth", "dotted_16th", "dotted_32nd",
                                "double_dotted_whole", "double_dotted_half",
                                "double_dotted_quarter", "double_dotted_eighth",
                                "double_dotted_16th", "double_dotted_32nd",
                            ]
                        },
                        {
                            "type": "string",
                            "pattern": r"^[0-9]+t$",
                            "description": "组合时值（如 tie 合并出的 600t），只在无法写成单一音符时使用",
                        },
                    ]
                },
                "ticks": {"type": "integer", "minimum": 1},
                "midi": {"type": ["integer", "null"]},
                "tech": {
                    "type": "array",
                    "items": {
                        "enum": [
                            "hammer_on",
                            "pull_off",
                            "slide",
                            "slide_up",
                            "slide_down",
                            "vibrato",
                            "bend",
                            "release",
                            "tap",
                            "dead_note",
                            "palm_mute",
                        ]
                    },
                },
                "confidence": {"type": "number", "minimum": 0, "maximum": 1},
                "bbox": {"$ref": "#/$defs/bbox"},
                "page": {"type": "integer", "minimum": 1},
                "tieDestination": {"type": "boolean"},
            },
        },
        "rest": {
            "type": "object",
            "required": ["ticks", "source"],
            "properties": {
                "ticks": {"type": "integer", "minimum": 1},
                "duration": {"type": "string"},
                "source": {
                    "enum": ["glyph", "rect", "inferred", "whole_bar"],
                    "description": (
                        "glyph=PDF 里画了休止符字形；rect=PDF 里画了休止符矩形（全/二分休止）；"
                        "inferred=按缺口推出；whole_bar=全休止符按整小节休止处理"
                    ),
                },
                "confidence": {"type": "number", "minimum": 0, "maximum": 1},
                "bbox": {"$ref": "#/$defs/bbox"},
                "page": {"type": "integer", "minimum": 1},
            },
        },
        "beat": {
            "type": "object",
            "required": ["startTick", "ticks", "notes"],
            "properties": {
                "startTick": {"type": "integer", "minimum": 0},
                "ticks": {"type": "integer", "minimum": 1},
                "duration": {"type": "string"},
                "confidence": {"type": "number"},
                "notes": {"type": "array", "items": {"$ref": "#/$defs/note"}},
                "rest": {"$ref": "#/$defs/rest"},
                "tuplet": {
                    "type": "array",
                    "items": {"type": "integer", "minimum": 2},
                    "minItems": 2,
                    "maxItems": 2,
                    "description": "三连音标记 [分子, 分母]，如 [3,2] 表示 3 个音占 2 个单位时值；缺省 = 非 tuplet",
                },
            },
        },
        "measure": {
            "type": "object",
            "required": ["index", "startTick", "timeSignature", "beats"],
            "properties": {
                "index": {"type": "integer", "minimum": 1},
                "startTick": {"type": "integer", "minimum": 0},
                "timeSignature": {
                    "type": "array",
                    "items": {"type": "integer"},
                    "minItems": 2,
                    "maxItems": 2,
                },
                "expectedTicks": {"type": "integer"},
                "filledTicks": {"type": "integer"},
                "timeSigSource": {
                    "type": "string",
                    "enum": ["glyph", "text", "symbol", "mixed", "carried", "default"],
                    "description": "拍号来源；default 表示整份谱都没读到，按 4/4 兜底",
                },
                "bbox": {"$ref": "#/$defs/bbox"},
                "placeholder": {
                    "type": "boolean",
                    "description": (
                        "true = 原稿这一小节没有对应谱表（多轨总谱某轨漏检），"
                        "为对齐 masterBar 补出的空小节；内容不是从谱面读到的"
                    ),
                },
                "beats": {"type": "array", "items": {"$ref": "#/$defs/beat"}},
            },
        },
        "track": {
            "type": "object",
            "required": ["name", "tuning", "capo", "measures"],
            "properties": {
                "name": {"type": "string"},
                "tuning": {
                    "type": "array",
                    "items": {"type": "integer", "minimum": 0, "maximum": 127},
                    "description": "MIDI 音高，第 1 个元素对应 1 弦（最高音弦）",
                },
                "capo": {"type": "integer", "minimum": 0, "maximum": 24},
                "measures": {"type": "array", "items": {"$ref": "#/$defs/measure"}},
            },
        },
    },
}
