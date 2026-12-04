"""PDF -> ScoreIR -> .gp 原型命令行入口。

    python main.py fixtures/fixture_tab.pdf                  # 只出 IR + 标注图
    python main.py fixtures/fixture_tab.pdf --gp             # 顺带导出 .gp 并回读校验
    python main.py some_real_tab.pdf --out out --no-overlay
    python main.py --emit-schema
"""
from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "src"))

from extractor import extract  # noqa: E402
from render.tab_text import render_score  # noqa: E402
from scoreir.schema import SCHEMA  # noqa: E402

SEV_ICON = {"error": "ERR ", "warning": "WARN", "info": "INFO"}


def run_node(script: Path, *args: str) -> int:
    node = shutil.which("node")
    if node is None:
        print("找不到 node，请先安装 Node.js 18+ 并 npm install", file=sys.stderr)
        return 127
    cmd = [node, str(script), *args]
    # 管道下 Python 的 stdout 是块缓冲，不 flush 会让子进程输出抢在前面
    sys.stdout.flush()
    return subprocess.run(cmd, cwd=str(ROOT)).returncode


def main() -> int:
    ap = argparse.ArgumentParser(description="矢量 PDF 六线谱 -> ScoreIR")
    ap.add_argument("pdf", nargs="?", help="输入 PDF 路径")
    ap.add_argument("--out", default="out", help="输出目录")
    ap.add_argument("--no-overlay", action="store_true", help="不生成标注图")
    ap.add_argument("--emit-schema", action="store_true", help="输出 ScoreIR JSON Schema")
    ap.add_argument("--gp", action="store_true", help="导出 Guitar Pro .gp 并回读校验")
    ap.add_argument("--quiet", action="store_true", help="只输出摘要")
    args = ap.parse_args()

    out_dir = ROOT / args.out
    out_dir.mkdir(parents=True, exist_ok=True)

    if args.emit_schema:
        p = out_dir / "scoreir.schema.json"
        p.write_text(json.dumps(SCHEMA, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"schema -> {p}")
        if not args.pdf:
            return 0

    if not args.pdf:
        ap.print_help()
        return 1

    pdf = Path(args.pdf)
    if not pdf.exists():
        print(f"找不到文件：{pdf}", file=sys.stderr)
        return 2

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

    # ---- 第 6 层：ScoreIR -> .gp ----
    gp_path = out_dir / f"{pdf.stem}.gp"
    print("\n--- 导出 Guitar Pro ---")
    rc = run_node(
        ROOT / "src" / "exporter" / "ir2gp.mjs",
        str(ir_path),
        "-o",
        str(gp_path),
        "--report",
        str(out_dir / f"{pdf.stem}.export.json"),
        "--alphatex",
        str(out_dir / f"{pdf.stem}.alphatex"),
    )
    if rc != 0:
        print(f"导出失败（node 退出码 {rc}）", file=sys.stderr)
        return 4

    # ---- 回读校验：不信任自己写的文件，重新读一遍再对账 ----
    print("\n--- 回读校验（.gp -> alphaTab -> 对照 IR）---")
    rc = run_node(ROOT / "src" / "exporter" / "gpverify.mjs", str(ir_path), str(gp_path))
    if rc != 0:
        print("回读校验存在差异，见上方明细", file=sys.stderr)
        return 5

    return 0 if ok else 3


if __name__ == "__main__":
    raise SystemExit(main())
