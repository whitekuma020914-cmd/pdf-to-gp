"""PDF -> ScoreIR -> .gp 原型命令行入口。

    python main.py fixtures/fixture_tab.pdf                  # 只出 IR + 标注图
    python main.py fixtures/fixture_tab.pdf --gp             # 顺带导出 .gp 并回读校验
    python main.py some_real_tab.pdf --out out --no-overlay
    python main.py --emit-schema
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

# Windows 控制台默认 GBK，中文输出会乱码。强制 UTF-8（打包成 exe 后尤其重要）。
if sys.stdout and hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001
        pass

# 兼容两种运行方式：
# - 源码运行：src/ 在项目根下
# - PyInstaller 打包：模块在 sys._MEIPASS 根目录（PyInstaller 已把 src 下的包打进 _MEIPASS）
if getattr(sys, "frozen", False):
    # 打包后，exporter/extractor 等包已在 _MEIPASS 根，无需再加 src
    ROOT = Path(sys._MEIPASS)  # noqa: SLF001
else:
    ROOT = Path(__file__).resolve().parent
    sys.path.insert(0, str(ROOT / "src"))

from extractor import extract  # noqa: E402
from render.tab_text import render_score  # noqa: E402
from scoreir.schema import SCHEMA  # noqa: E402

SEV_ICON = {"error": "ERR ", "warning": "WARN", "info": "INFO"}

# exe / 脚本所在目录（打包后 sys.executable 是 exe 真实路径，不能用 _MEIPASS）
if getattr(sys, "frozen", False):
    EXE_DIR = Path(sys.executable).resolve().parent
else:
    EXE_DIR = Path(__file__).resolve().parent


# --------------------------------------------------------------------------- #
# 进度条
# --------------------------------------------------------------------------- #
def _progress(step: int, total: int, label: str, width: int = 30) -> None:
    """单行文本进度条（\r 覆盖，不刷屏）。step 从 1 到 total。"""
    if not sys.stdout.isatty():
        # 非交互（重定向/管道）不刷进度条，只在最后一步打印结果行
        if step == total:
            print(f"[{label}] 完成")
        return
    frac = step / total if total else 1.0
    filled = int(width * frac)
    bar = "█" * filled + "░" * (width - filled)
    sys.stdout.write(f"\r{bar} {frac*100:5.1f}%  {label:<28}")
    sys.stdout.flush()
    if step == total:
        sys.stdout.write("\n")
        sys.stdout.flush()


def _extract_measure_from_warning(text: str):
    """从 warning 文案里尽力提取小节号（支持『第 N 小节』『mN』『小节 N』）。"""
    m = re.search(r"第\s*(\d+)\s*小节", text)
    if m:
        return int(m.group(1))
    m = re.search(r"(?<![a-zA-Z])m\s*(\d+)", text)
    if m:
        return int(m.group(1))
    return None


def build_review_report(score, report) -> tuple[list[tuple[int, list[str]]], list[str]]:
    """聚合所有『需人工校验』的信号。

    返回 ([(小节号, [原因, ...]), ...] 按小节升序, [全曲级问题, ...])。
    """
    issues_by_measure: dict[int, list[str]] = {}
    global_issues: list[str] = []

    def add(measure, reason):
        if measure is None or measure <= 0:
            if reason not in global_issues:
                global_issues.append(reason)
            return
        issues_by_measure.setdefault(int(measure), [])
        if reason not in issues_by_measure[int(measure)]:
            issues_by_measure[int(measure)].append(reason)

    # 1) 抽取层诊断（severity != info，或带具体小节的）
    for i in getattr(score, "issues", []):
        sev = getattr(i, "severity", "info")
        code = getattr(i, "code", "")
        msg = getattr(i, "message", "")
        measure = getattr(i, "measure", None)
        if measure is not None:
            add(measure, f"[{sev}] {code}: {msg}")
        elif sev != "info":
            add(None, f"[{sev}] {code}: {msg}")

    # 2) 起拍偏移
    for d in report.get("startTickDrift", []):
        add(d.get("measure"), f"起拍偏移 {d.get('delta', 0)} tick（IR 起拍 {d.get('irStartTick')} vs 实际 {d.get('emittedStartTick')}）")

    # 3) 时值降级
    for d in report.get("durationAdjustments", []):
        add(d.get("measure"), f"时值降级：{d.get('reason', '')}（IR {d.get('irTicks')} tick → 写 {d.get('emittedTicks')} tick）")

    # 4) 补休止（非识别所得，是补的）
    for r in report.get("synthesizedRests", []):
        add(r.get("measure"), f"补休止 {r.get('ticks')} tick（原因 {r.get('reason')}）")

    # 5) 无音 / 缺小节
    for b in report.get("restOnlyBars", []):
        if b.get("reason") == "missing_measure":
            add(b.get("measure"), "整小节缺失，已补满休止")
        elif not b.get("restDetected"):
            add(b.get("measure"), "整小节未抽到音，休止是补的（非识别所得）")

    # 6) warnings（溢出 / 无法记谱 / 小节数不一致）
    for w in report.get("warnings", []):
        m = _extract_measure_from_warning(w)
        if m:
            add(m, w)
        else:
            add(None, w)

    # 7) 不支持的技巧
    for u in report.get("unsupported", []):
        detail = u.get("detail", "")
        m = _extract_measure_from_warning(detail)
        if m:
            add(m, f"技巧未支持：{detail}")
        else:
            add(None, f"技巧未支持：{detail}")

    return sorted(issues_by_measure.items()), global_issues


def write_review_txt(score, report, out_path: Path) -> bool:
    """把需人工校验的小节写进 txt。返回是否有内容需要写。"""
    rows, global_issues = build_review_report(score, report)
    if not rows and not global_issues:
        return False
    lines = [
        "PDF → Guitar Pro 人工校验清单",
        "=" * 40,
        "",
        "以下内容在自动抽取/导出过程中出现过降级、补写或异常，建议在 Guitar Pro 里重点核对：",
        "",
    ]
    if global_issues:
        lines.append("【全曲级问题】")
        for r in global_issues:
            lines.append(f"  - {r}")
        lines.append("")
    for measure, reasons in rows:
        lines.append(f"【第 {measure} 小节】")
        for r in reasons:
            lines.append(f"  - {r}")
        lines.append("")
    n = len(rows) + (1 if global_issues else 0)
    lines.append(f"共 {len(rows)} 个小节 + {len(global_issues)} 个全曲级问题需要人工校验。")
    out_path.write_text("\n".join(lines), encoding="utf-8")
    return True


def main() -> int:
    ap = argparse.ArgumentParser(description="矢量 PDF 六线谱 -> ScoreIR")
    ap.add_argument("pdf", nargs="?", help="输入 PDF 路径")
    ap.add_argument("--out", default="out", help="输出目录")
    ap.add_argument("--no-overlay", action="store_true", help="不生成标注图")
    ap.add_argument("--emit-schema", action="store_true", help="输出 ScoreIR JSON Schema")
    ap.add_argument("--gp", action="store_true", help="导出 Guitar Pro .gp 并回读校验（默认已开启）")
    ap.add_argument("--no-gp", action="store_true", help="只出 IR + 标注图，不导出 .gp")
    ap.add_argument("--quiet", action="store_true", help="只输出摘要")
    args = ap.parse_args()

    if not args.pdf:
        if args.emit_schema:
            out_dir = Path.cwd() / args.out
            out_dir.mkdir(parents=True, exist_ok=True)
            p = out_dir / "scoreir.schema.json"
            p.write_text(json.dumps(SCHEMA, ensure_ascii=False, indent=2), encoding="utf-8")
            print(f"schema -> {p}")
            return 0
        ap.print_help()
        return 1

    pdf = Path(args.pdf)
    if not pdf.exists():
        print(f"找不到文件：{pdf}", file=sys.stderr)
        return 2

    # 输出目录：exe / 脚本同目录下的 pdf2gp 文件夹（不存在则新建）。
    # 用户指定 --out 时优先用它；否则用 EXE_DIR/pdf2gp。
    if args.out != "out":
        out_dir = Path(args.out)
    else:
        out_dir = EXE_DIR / "pdf2gp"
    out_dir.mkdir(parents=True, exist_ok=True)

    if args.emit_schema:
        p = out_dir / "scoreir.schema.json"
        p.write_text(json.dumps(SCHEMA, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"schema -> {p}")

    total_steps = 3 if args.no_gp else 4

    _progress(1, total_steps, "抽取 ScoreIR")
    score = extract(pdf)
    data = score.to_dict()

    ir_path = out_dir / f"{pdf.stem}.ir.json"
    ir_path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")

    _progress(2, total_steps, "校验 Schema")
    ok, err = True, ""
    try:
        import jsonschema

        jsonschema.validate(data, SCHEMA)
    except ImportError:
        err = "(jsonschema 未安装，跳过校验)"
    except Exception as e:  # noqa: BLE001
        ok, err = False, str(e).splitlines()[0]

    s = score.summary()

    if not args.no_overlay:
        _progress(3, total_steps, "生成标注图")
        from extractor.overlay import render

        png = out_dir / f"{pdf.stem}.overlay.png"
        render(pdf, score, png)
    else:
        _progress(3, total_steps, "跳过标注图")

    if args.no_gp:
        _progress(total_steps, total_steps, "完成")
        print(f"\n完成。产物在：{out_dir}")
        if ok:
            print(f"  IR : {ir_path}")
        else:
            print(f"  Schema 校验失败：{err}")
            print(f"  IR : {ir_path}")
        return 0 if ok else 3

    # ---- 第 6 层：ScoreIR -> .gp（纯 Python，不依赖 Node）----
    gp_path = out_dir / f"{pdf.stem}.gp"
    from exporter.gp7writer import export_gp

    report = {}
    export_gp(data, str(gp_path), report)
    report["input"] = str(ir_path)
    report["output"] = str(gp_path)
    report["ppq"] = data.get("ppq", 480)
    (out_dir / f"{pdf.stem}.export.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    # ---- 回读校验：不信任自己写的文件，重新读一遍再对账 ----
    _progress(4, total_steps, "回读校验")
    from exporter.gpverify import verify

    rc = verify(str(ir_path), str(gp_path), verbose=False)
    if rc != 0:
        _progress(total_steps, total_steps, "完成")
        print("\n回读校验存在差异，见上方明细", file=sys.stderr)
        return 5

    _progress(total_steps, total_steps, "完成")

    # ---- 汇总输出 ----
    print(f"\n完成。产物在：{out_dir}")
    print(f"  GP  : {gp_path.name}  ({report['bytes']} 字节)")
    print(
        f"  轨/小节/拍/音: {report['tracks']} / {report['measures']} / {report['beats']} / {report['notes']}"
    )
    n_review, global_issues = build_review_report(score, report)
    n_total = len(n_review) + (1 if global_issues else 0)
    if n_total:
        print(f"  ⚠ 有 {n_total} 项内容建议人工校验，见下方 txt")
    else:
        print("  ✓ 无需人工校验")

    # 人工校验清单（有需要时写 txt）
    review_path = out_dir / f"{pdf.stem}.校验清单.txt"
    if write_review_txt(score, report, review_path):
        print(f"  人工校验清单: {review_path.name}")

    return 0 if ok else 3


if __name__ == "__main__":
    raise SystemExit(main())
