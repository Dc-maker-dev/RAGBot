param([int]$Port = 8863, [string]$Python = "python")
$ErrorActionPreference = 'Stop'
# 问答/检索/入库都要 import ragbot，必须用项目环境；找不到就用 PATH 里的 python
if (-not (Test-Path $Python)) { $Python = "python" }
& $Python "$PSScriptRoot/serve.py" --port $Port
