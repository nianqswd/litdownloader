<#
Print docs\manual.html to PDF with Microsoft Edge (headless): the user guide sent to testers.

    powershell -NoProfile -ExecutionPolicy Bypass -File tools\make-manual-pdf.ps1 [-Out <file.pdf>]

Default output: docs\manual.pdf (ignored by git); the copy for testers goes into the workspace's
installer folder (see AGENTS.md). Check the page count afterwards: figures use break-inside: avoid,
so an image that is too tall jumps to the next page and leaves a gap.
ASCII only on purpose (Windows PowerShell 5.1).
#>
param([string]$Out = '')
$ErrorActionPreference = 'Stop'
$repo = Split-Path -Parent $PSScriptRoot
$html = Join-Path $repo 'docs\manual.html'
if (-not $Out) { $Out = Join-Path $repo 'docs\manual.pdf' }
$Out = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($Out)  # Edge needs an absolute path
$edge = @("${env:ProgramFiles(x86)}\Microsoft\Edge\Application\msedge.exe", "$env:ProgramFiles\Microsoft\Edge\Application\msedge.exe") |
    Where-Object { Test-Path $_ } | Select-Object -First 1
if (-not $edge) { throw 'Microsoft Edge not found' }
$edgeData = Join-Path $env:TEMP 'litdl-edge-print'
if (Test-Path $Out) { Remove-Item $Out }
$ErrorActionPreference = 'Continue'  # Edge chats on stderr; that is not a failure
& $edge --headless=new --disable-gpu --no-pdf-header-footer "--user-data-dir=$edgeData" "--print-to-pdf=$Out" ([Uri]$html).AbsoluteUri 2>$null | Out-Null
$ErrorActionPreference = 'Stop'
for ($i = 0; $i -lt 30 -and -not (Test-Path $Out); $i++) { Start-Sleep -Milliseconds 500 }
if (-not (Test-Path $Out)) { throw 'Edge did not write the PDF' }
Write-Host ('written: {0} ({1:N0} KB)' -f $Out, ((Get-Item $Out).Length / 1KB))
