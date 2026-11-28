# One-click PowerShell launcher for DeepSeek remote stack + local browser rendering.
$ErrorActionPreference = "Stop"
$RepoRoot = Split-Path -Parent $PSScriptRoot
$PythonExe = Join-Path $RepoRoot ".venv\Scripts\python.exe"
$ScriptPath = Join-Path $PSScriptRoot "run_deepseek_local.py"

if (-not (Test-Path $PythonExe)) {
    throw "Python venv not found at $PythonExe"
}

& $PythonExe $ScriptPath @args
