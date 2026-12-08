param([int]$Port = 8863, [string]$Python = "python")
$ErrorActionPreference = 'Stop'
& $Python "$PSScriptRoot/design_crane/serve.py" --port $Port
