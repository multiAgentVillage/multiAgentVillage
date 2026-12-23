# One-click PowerShell launcher for admin SSH loopback tunnel (personal BYOK mode; server LLM remains OFF).
$ErrorActionPreference = "Stop"
$RepoRoot = Split-Path -Parent $PSScriptRoot
$PythonExe = Join-Path $RepoRoot ".venv\Scripts\python.exe"
$ScriptPath = Join-Path $RepoRoot "scripts\run_deepseek_local.py"

if (-not (Test-Path $PythonExe)) {
    throw "Python venv not found at $PythonExe"
}

& $PythonExe $ScriptPath --byok-only @args
