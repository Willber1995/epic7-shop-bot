#!/bin/sh
export PATH="/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin:$PATH"
cd "$(dirname "$0")" || exit 1

if [ ! -x "./.venv/bin/python" ] || ! ./.venv/bin/python -c "import cv2, numpy, PIL, rapidocr_onnxruntime, certifi" >/dev/null 2>&1; then
    echo "内置虚拟环境不可用，尝试用本机 Python 重新创建（需要联网安装依赖）..."
    PYTHON=""
    for candidate in python3.10 python3.11 python3.12 python3; do
        if command -v "$candidate" >/dev/null 2>&1; then
            PYTHON="$candidate"
            break
        fi
    done
    if [ -z "$PYTHON" ]; then
        echo "未找到 Python 3，请先安装 Python 3.10 或更高版本。"
        exit 1
    fi
    "$PYTHON" -m venv --clear .venv || exit 1
    ./.venv/bin/python -m pip install -r requirements.txt || exit 1
fi

if [ "$1" = "--tk" ]; then
    shift
    ./.venv/bin/python main.py "$@"
else
    ./.venv/bin/python -m src.web_service "$@"
fi
