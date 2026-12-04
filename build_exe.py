#!/usr/bin/env python3
"""打包成单文件 .exe（Windows）。

    python build_exe.py

产出 dist/pdf2gp.exe，拖一个 PDF 进去（或命令行）即可出 .gp。
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def main() -> int:
    # 收集隐藏导入（pymupdf 的动态导入、以及 src 包）
    hidden_imports = [
        "pymupdf",
        "fitz",
        "reportlab",
        "jsonschema",
        "jsonschema.validators",
        "jsonschema.exceptions",
        "exporter.gp7writer",
        "exporter.gpverify",
    ]

    # fixtures 里的测试谱一并打进 exe，方便用户「开箱即试」
    datas = []
    fixtures_dir = ROOT / "fixtures"
    if fixtures_dir.exists():
        datas.append((str(fixtures_dir), "fixtures"))

    cmd = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--onefile",
        "--name",
        "pdf2gp",
        "--console",
        "--clean",
        "--noconfirm",
        # 关键：让 PyInstaller 能找到 src/ 下的 extractor/render/scoreir/exporter 包
        "--paths",
        str(ROOT / "src"),
    ]
    for h in hidden_imports:
        cmd += ["--hidden-import", h]
    for src, dst in datas:
        cmd += ["--add-data", f"{src}{';'}{dst}"]

    # 入口：main.py
    cmd.append(str(ROOT / "main.py"))

    print("打包命令：", " ".join(cmd))
    r = subprocess.run(cmd, cwd=str(ROOT))
    return r.returncode


if __name__ == "__main__":
    raise SystemExit(main())
