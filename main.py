"""PDF -> ScoreIR -> .gp 原型命令行入口。

    python main.py fixtures/fixture_tab.pdf                  # 只出 IR + 标注图
    python main.py fixtures/fixture_tab.pdf --gp             # 顺带导出 .gp 并回读校验
    python main.py some_real_tab.pdf --out out --no-overlay
    python main.py --emit-schema
"""
from __future__ import annotations

import argparse
import json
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


def main() -> int:
    ap = argparse.ArgumentParser(description="矢量 PDF 六线谱 -> ScoreIR")
    ap.add_argument("pdf", nargs="?", help="输入 PDF 路径")
    ap.add_argument("--out", default="out", help="输出目录")
    ap.add_argument("--no-overlay", action="store_true", help="不生成标注图")
    ap.add_argument("--emit-schema", action="store_true", help="输出 ScoreIR JSON Schema")
    ap.add_argument("--gp", action="store_true", help="导出 Guitar Pro .gp 并回读校验")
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

    # 输出目录：默认放到 PDF 所在目录（打包后 exe 的 _MEIPASS 是临时目录，不能当输出）
    if args.out == "out":
        out_dir = pdf.resolve().parent
    else:
        out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)

    if args.emit_schema:
        p = out_dir / "scoreir.schema.json"
        p.write_text(json.dumps(SCHEMA, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"schema -> {p}")

    score = extract(pdf)
    data = score.to_dict()

    ir_path = out_dir / f"{pdf.stem}.ir.json"
    ir_path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")

    ok, err = True, ""
    try:
        import jsonschema

        jsonschema.validate(data, SCHEMA)
    except ImportError:
        err = "(jsonschema 未安装，跳过校验)"
    except Exception as e:  # noqa: BLE001
        ok, err = False, str(e).splitlines()[0]

    s = score.summary()
    if not args.quiet:
        print(f"\n输入      : {pdf}")
        print(f"路由      : {s['route']}")
        print(f"小节/拍/音: {s['measures']} / {s['beats']} / {s['notes']}")
        print(f"平均信度  : {s['meanConfidence']}")
        print(f"问题      : {s['issues']}")
        print(f"Schema    : {'OK' if ok else 'FAIL ' + err}")

        if score.issues:
            print("\n诊断:")
            for i in score.issues:
                loc = f"m{i.measure}" if i.measure else "-"
                print(f"  [{SEV_ICON[i.severity]}] {loc:<6} {i.code:<26} {i.message}")

        print("\n还原谱面:")
        print(render_score(score))

    if not args.no_overlay:
        from extractor.overlay import render

        png = out_dir / f"{pdf.stem}.overlay.png"
        render(pdf, score, png)
        print(f"标注图    : {png}")

    print(f"IR        : {ir_path}")

    if not args.gp:
        return 0 if ok else 3

    # ---- 第 6 层：ScoreIR -> .gp（纯 Python，不依赖 Node）----
    gp_path = out_dir / f"{pdf.stem}.gp"
    print("\n--- 导出 Guitar Pro ---")
    from exporter.gp7writer import export_gp

    report = {}
    export_gp(data, str(gp_path), report)
    report["input"] = str(ir_path)
    report["output"] = str(gp_path)
    report["ppq"] = data.get("ppq", 480)
    (out_dir / f"{pdf.stem}.export.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(f"GP  : {gp_path}  ({report['bytes']} 字节, ZIP={report['isZipContainer']})")
    print(
        f"轨/小节/拍/音: {report['tracks']} / {report['measures']} / {report['beats']} / {report['notes']}"
        f"   识别休止={len(report['detectedRests'])}  补休止={len(report['synthesizedRests'])}"
        f"  起拍偏移={len(report['startTickDrift'])}"
        f"  时值降级={len(report['durationAdjustments'])}  不支持技巧={len(report['unsupported'])}"
    )
    rest_only = [b for b in report["restOnlyBars"] if b.get("restDetected")]
    if rest_only:
        bars = ", ".join(f"m{b['measure']}" for b in rest_only)
        print(f"整小节休止: {bars}（休止符是从原谱识别出来的）")
    guessed = [b for b in report["restOnlyBars"] if not b.get("restDetected")]
    if guessed:
        bars = ", ".join(f"m{b['measure']}" for b in guessed)
        print(f"无音小节: {bars}（整小节没抽到音，休止是补的，不是识别所得）")
    for w in report["warnings"]:
        print(f"WARN {w}")
    for u in report["unsupported"][:8]:
        print(f"SKIP {u.get('detail', '')}")
    print(f"报告: {out_dir / f'{pdf.stem}.export.json'}")

    # ---- 回读校验：不信任自己写的文件，重新读一遍再对账 ----
    print("\n--- 回读校验（.gp -> 解析 GPIF -> 对照 IR）---")
    from exporter.gpverify import verify

    rc = verify(str(ir_path), str(gp_path))
    if rc != 0:
        print("回读校验存在差异，见上方明细", file=sys.stderr)
        return 5

    return 0 if ok else 3


if __name__ == "__main__":
    raise SystemExit(main())
