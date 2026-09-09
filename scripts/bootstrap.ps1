# 初始化开发环境：同步工作区依赖 + 准备运行时数据目录
$ErrorActionPreference = "Stop"

Set-Location (Join-Path $PSScriptRoot "..")

uv sync

foreach ($dir in @("db", "workspaces", "sessions", "ipc", "keys", "logs")) {
    New-Item -ItemType Directory -Force -Path (Join-Path "data" $dir) | Out-Null
}

Write-Host "环境就绪：依赖已同步，data/ 子目录已创建"
