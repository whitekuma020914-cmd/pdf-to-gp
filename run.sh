#!/usr/bin/env bash
# ============================================================
#  PDF -> Guitar Pro 一键运行脚本（macOS / Linux）
#
#  用法:
#    ./run.sh              查看帮助
#    ./run.sh 你的谱.pdf   抽取 -> 输出 IR + 标注图
#    ./run.sh 你的谱.pdf --gp   抽取 -> IR -> .gp -> 回读校验
#
#  首次运行会自动安装 Python 依赖。
# ============================================================
set -euo pipefail
cd "$(dirname "$0")"

# 1. 找 Python
if [ -n "${PYTHON:-}" ]; then
    PY="$PYTHON"
elif command -v python >/dev/null 2>&1; then
    PY=python
elif command -v python3 >/dev/null 2>&1; then
    PY=python3
else
    echo "[错误] 找不到 Python。请先安装 Python 3.9+，或设置 PYTHON 环境变量。" >&2
    exit 1
fi
echo "使用 Python: $PY"

# 2. 检查/安装 Python 依赖
if ! "$PY" -c "import fitz, reportlab, jsonschema" >/dev/null 2>&1; then
    echo "首次运行，正在安装 Python 依赖..."
    "$PY" -m pip install -r requirements.txt
fi

# 3. 检查 node（导出 .gp 才需要）
if ! command -v node >/dev/null 2>&1; then
    echo "[提示] 未找到 Node.js。只出 IR + 标注图，不会导出 .gp。" >&2
fi

# 4. 运行
exec "$PY" main.py "$@"
