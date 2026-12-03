<#
Development environment for LitDownloader.

Expects the InstSci fork next to this repository (the workspace layout):
    <workspace>\litdownloader      this repository
    <workspace>\instsci-fork       the InstSci fork (branch litdownloader)
and creates <workspace>\_dev\venv with both installed in editable mode, the dependency versions
taken from constraints.txt, plus pytest.

    powershell -NoProfile -ExecutionPolicy Bypass -File tools\setup-dev.ps1 [-Python <python.exe>]

-Python: a python.org CPython 3.11-3.13 (64-bit); default: py -3.12. The same interpreter is what
installer\build.py copies into the installer, so do not use a Store or conda Python.
ASCII only on purpose (Windows PowerShell 5.1 reads scripts in the ANSI code page).
#>
param([string]$Python = '')
$ErrorActionPreference = 'Stop'
$repo = Split-Path -Parent $PSScriptRoot
$workspace = Split-Path -Parent $repo
$fork = Join-Path $workspace 'instsci-fork'
$venv = Join-Path $workspace '_dev\venv'
if (-not (Test-Path (Join-Path $fork 'pyproject.toml'))) { throw "InstSci fork not found at $fork" }
if (-not $Python) { $Python = (& py -3.12 -c 'import sys; print(sys.executable)').Trim() }
& $Python -c 'import sys; assert (3, 11) <= sys.version_info[:2] <= (3, 13) and sys.maxsize > 2**32, sys.version'
if (Test-Path $venv) { Write-Host "using the existing $venv" } else { & $Python -m venv $venv }
$py = Join-Path $venv 'Scripts\python.exe'
& $py -m pip install --disable-pip-version-check --upgrade pip
& $py -m pip install --disable-pip-version-check -c (Join-Path $repo 'constraints.txt') -e $fork -e "$repo[dev]"
& $py -c "import litdownloader, instsci; print('ready:', litdownloader.__version__, instsci.__version__)"
Write-Host "tests:  $py -m pytest   (run inside $repo)"
