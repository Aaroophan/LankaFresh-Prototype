#Requires -Version 5.1
# Thin Windows entry point: all gates and decisions are in the Python operator.
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$python = Join-Path $root '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $python -PathType Leaf)) {
    throw 'Create the project virtual environment and install requirements-dev.txt first.'
}
& $python (Join-Path $PSScriptRoot 'deployment.py') @args
exit $LASTEXITCODE
