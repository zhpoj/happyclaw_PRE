#!/usr/bin/env bash
# 初始化开发环境：同步工作区依赖 + 准备运行时数据目录
set -euo pipefail

cd "$(dirname "$0")/.."

uv sync

mkdir -p data/db data/workspaces data/sessions data/ipc data/keys data/logs

echo "环境就绪：依赖已同步，data/ 子目录已创建"
