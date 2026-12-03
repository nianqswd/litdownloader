<#
LitDownloader installer test on another PC (see the guide next to this script).

Run each step from the folder that holds the installer:
    powershell -NoProfile -ExecutionPolicy Bypass -File .\litdl-test.ps1 <step>

Steps, in order:  env  check  download  upgrade  removed  reinstall  uninstall  unicode  collect
(the guide puts the three manual steps in between: UI install, GUI download, uninstall from Settings)

Every check prints PASS / FAIL / INFO and is appended to report\results.txt; command output and logs are
saved under report\. The script only reads system state, installs/uninstalls LitDownloader and deletes the
folders it created itself. It never changes system or security settings.

ASCII only on purpose: Windows PowerShell 5.1 reads script files in the ANSI code page unless they have a BOM.
#>
param(
    [Parameter(Mandatory = $true, Position = 0)]
    [ValidateSet('env', 'check', 'download', 'upgrade', 'removed', 'reinstall', 'uninstall', 'unicode', 'collect')]
    [string]$Step,
    [string]$Institution = '',
    [switch]$Outside   # internal: this run was started outside an app container (see Container below)
)

$ErrorActionPreference = 'Continue'
$ProgressPreference = 'SilentlyContinue'
$Here = Split-Path -Parent $MyInvocation.MyCommand.Path
$Report = Join-Path $Here 'report'
New-Item -ItemType Directory -Force -Path $Report | Out-Null
$Results = Join-Path $Report 'results.txt'
$Key = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\LitDownloader'
$Version = ''   # from the installer's file name next to this script (<name>-<version>-<suffix>.exe)
foreach ($f in @(Get-ChildItem -LiteralPath $Here -Filter '*.exe' -ErrorAction SilentlyContinue | Where-Object { $_.Length -gt 50MB })) {
    if ($f.Name -match '-(\d+(?:\.\d+)+)-') { $Version = $Matches[1]; break }
}
if (-not $Version) { $Version = '0.10.0' }
$AppTitle = -join [char[]](0x6587, 0x732E, 0x4E0B, 0x8F7D, 0x5DE5, 0x5177)   # the product's Chinese name
$CliDois = @('10.3390/polym13132136', '10.3390/polym12112674')                 # open access, tested
$GuiDoi = '10.3390/polym8040124'
$Pointer = Join-Path $env:APPDATA 'LitDownloader\home.txt'
$DefaultRoot = Join-Path $env:USERPROFILE 'LitDownloader'
# steps that install, uninstall or inspect the installation run as a normal process (see Container below);
# download stays where Claude Code runs, because that is how an agent uses the program
$OutsideSteps = @('check', 'upgrade', 'removed', 'reinstall', 'uninstall', 'unicode')
$script:Passed = 0
$script:Failed = 0
try { [Console]::OutputEncoding = [Text.Encoding]::UTF8 } catch { }
try { [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12 } catch { }

# ------------------------------------------------------------------ helpers
function Say([string]$text) {
    Write-Output $text
    Add-Content -Path $Results -Value $text -Encoding UTF8
}

function Check([string]$name, [bool]$ok, [string]$detail = '') {
    if ($ok) { $tag = 'PASS'; $script:Passed++ } else { $tag = 'FAIL'; $script:Failed++ }
    $line = "[$tag] $name"
    if ($detail) { $line += "  -- $detail" }
    Say $line
}

function Info([string]$name, [string]$value) { Say "[INFO] ${name}: $value" }

function Save([string]$name, [string]$text) {
    $path = Join-Path $Report $name
    [IO.File]::WriteAllText($path, $text, (New-Object Text.UTF8Encoding($false)))
    return $path
}

# Start a program with an exact argument string; output is read as UTF-8 (no console code-page guessing).
function Run([string]$exe, [string]$arguments, [int]$timeoutSec = 600, [hashtable]$environment = @{}) {
    $info = New-Object Diagnostics.ProcessStartInfo
    $info.FileName = $exe
    $info.Arguments = $arguments
    $info.UseShellExecute = $false
    $info.CreateNoWindow = $true
    $info.RedirectStandardOutput = $true
    $info.RedirectStandardError = $true
    $info.StandardOutputEncoding = [Text.Encoding]::UTF8
    $info.StandardErrorEncoding = [Text.Encoding]::UTF8
    $info.WorkingDirectory = $Here
    $info.EnvironmentVariables['LITDL_OUTPUT_ENCODING'] = 'utf-8'
    foreach ($name in $environment.Keys) { $info.EnvironmentVariables[$name] = [string]$environment[$name] }
    $watch = [Diagnostics.Stopwatch]::StartNew()
    try { $process = [Diagnostics.Process]::Start($info) }
    catch { return [pscustomobject]@{ Code = -2; Output = "could not start: $($_.Exception.Message)"; Seconds = 0 } }
    $out = $process.StandardOutput.ReadToEndAsync()
    $err = $process.StandardError.ReadToEndAsync()
    if (-not $process.WaitForExit($timeoutSec * 1000)) {
        try { $process.Kill() } catch { }
        return [pscustomobject]@{ Code = -1; Output = "TIMEOUT after $timeoutSec s`r`n" + $out.Result + $err.Result; Seconds = $timeoutSec }
    }
    $process.WaitForExit()
    return [pscustomobject]@{ Code = $process.ExitCode; Output = ($out.Result + $err.Result); Seconds = [int]$watch.Elapsed.TotalSeconds }
}

function Installer {
    $exe = Get-ChildItem -Path $Here -Filter *.exe -File | Where-Object { $_.Length -gt 50MB } | Select-Object -First 1
    if (-not $exe) { Check 'installer exe found next to this script' $false; exit 1 }
    return $exe.FullName
}

function Root {
    $location = (Get-ItemProperty -Path $Key -ErrorAction SilentlyContinue).InstallLocation
    if ($location) { return $location.TrimEnd('\') }
    $saved = Join-Path $Report 'root.txt'
    if (Test-Path $saved) { return ([IO.File]::ReadAllText($saved)).Trim() }
    return $DefaultRoot
}

function Python([string]$root) { return Join-Path $root 'app\python\python.exe' }

function Lit([string]$root, [string]$arguments, [int]$timeoutSec = 600) {
    return Run (Python $root) ("-X utf8 -m litdownloader $arguments") $timeoutSec
}

function OurProcesses([string]$root) {
    $prefixes = @(((Join-Path $root 'app') + '\'), ((Join-Path $root 'data\browser') + '\'))
    $found = @()
    foreach ($p in (Get-CimInstance Win32_Process -ErrorAction SilentlyContinue)) {
        $path = $p.ExecutablePath
        if (-not $path) { continue }
        foreach ($prefix in $prefixes) {
            if ($path.StartsWith($prefix, [StringComparison]::OrdinalIgnoreCase)) { $found += $p; break }
        }
    }
    return , $found
}

function Shortcuts([string]$root) {
    $target = Join-Path $root 'app\python\pythonw.exe'
    $shell = New-Object -ComObject WScript.Shell
    $hits = @{}
    foreach ($place in @('Programs', 'Desktop')) {
        $link = Join-Path ([Environment]::GetFolderPath($place)) ($AppTitle + '.lnk')
        if (Test-Path -LiteralPath $link) {
            $lnk = $shell.CreateShortcut($link)
            $hits[$place] = ($lnk.TargetPath -ieq $target) -and ($lnk.Arguments -like '*litdownloader.gui*')
        }
    }
    return $hits
}

function Settings([string]$root) {
    $file = Join-Path $root 'settings.json'
    if (-not (Test-Path -LiteralPath $file)) { return $null }
    try { return ([IO.File]::ReadAllText($file, [Text.Encoding]::UTF8) | ConvertFrom-Json) } catch { return $null }
}

function LibraryDir([string]$root) {
    $s = Settings $root
    if ($s -and $s.library_dir) { return [string]$s.library_dir }
    return Join-Path $root 'library'
}

function IsPdf([string]$path) {
    try {
        $stream = [IO.File]::OpenRead($path)
        $buffer = New-Object byte[] 5
        [void]$stream.Read($buffer, 0, 5)
        $stream.Close()
        return ([Text.Encoding]::ASCII.GetString($buffer) -eq '%PDF-') -and ((Get-Item -LiteralPath $path).Length -gt 30KB)
    } catch { return $false }
}

function LibraryPdf([string]$root, [string]$doi) {
    $dir = LibraryDir $root
    $index = Join-Path $dir 'index.json'
    if (-not (Test-Path -LiteralPath $index)) { return $null }
    try { $entries = [IO.File]::ReadAllText($index, [Text.Encoding]::UTF8) | ConvertFrom-Json } catch { return $null }
    foreach ($entry in @($entries)) {
        if ([string]$entry.doi -ieq $doi) {
            $file = Join-Path $dir ([string]$entry.file)
            if (Test-Path -LiteralPath $file) { return $file }
        }
    }
    return $null
}

function BrowserInData([string]$root) {
    return [bool](Get-ChildItem -Path (Join-Path $root 'data\browser') -Filter chrome.exe -Recurse -ErrorAction SilentlyContinue | Select-Object -First 1)
}

function BrowserInApp([string]$root) {
    return [bool](Get-ChildItem -Path (Join-Path $root 'app') -Filter chrome.exe -Recurse -ErrorAction SilentlyContinue | Select-Object -First 1)
}

function FolderMB([string]$path) {
    if (-not (Test-Path -LiteralPath $path)) { return 0 }
    $sum = (Get-ChildItem -LiteralPath $path -Recurse -File -Force -ErrorAction SilentlyContinue | Measure-Object Length -Sum).Sum
    return [int](($sum + 0) / 1MB)
}

function ProgramChecks([string]$root, [string]$label) {
    $python = Python $root
    Check "$label python.exe present" (Test-Path -LiteralPath $python) $python
    $cmd = Join-Path $root 'app\litdl.cmd'
    $r = Run 'cmd.exe' ('/d /s /c ""' + $cmd + '" --version"') 120
    Check "$label litdl.cmd --version" (($r.Code -eq 0) -and ($r.Output -match [regex]::Escape($Version))) ($r.Output.Trim())
    $r = Run $python '-X utf8 -m litdownloader --version' 120 @{ PYTHONPATH = 'C:\nowhere'; PYTHONHOME = 'C:\nowhere'; PYTHONSTARTUP = 'C:\nowhere\x.py' }
    Check "$label ignores stray PYTHON* variables" (($r.Code -eq 0) -and ($r.Output -match [regex]::Escape($Version))) ($r.Output.Trim())
    $r = Run $python '-X utf8 -c "import pymupdf, instsci, cloakbrowser, litdownloader.engine, litdownloader.gui; print(\"imports ok\", pymupdf.version[0])"' 180
    Check "$label imports (PyMuPDF, InstSci, browser, GUI)" (($r.Code -eq 0) -and ($r.Output -match 'imports ok')) ($r.Output.Trim())
}

function Finish {
    Say ("STEP {0} finished: {1} passed, {2} failed  ({3})" -f $Step, $script:Passed, $script:Failed, (Get-Date -Format 'yyyy-MM-dd HH:mm:ss'))
    Say ''
    $code = 0
    if ($script:Failed -gt 0) { $code = 1 }
    if ($Outside) { [IO.File]::WriteAllText((Join-Path $Report "outside-$Step.exit"), [string]$code) }
    exit $code
}

# Programs started from an MSIX-packaged app (the Claude desktop app, for example) have their AppData and
# HKCU writes redirected into that app's private storage, so an installer run from there is not what
# Windows (Explorer, Settings) sees. Detect it with a probe file; returns the package folder name or ''.
function Container {
    $name = 'litdl-probe-' + [guid]::NewGuid().ToString('N').Substring(0, 8) + '.tmp'
    $probe = Join-Path $env:LOCALAPPDATA $name
    try { [IO.File]::WriteAllText($probe, 'x') } catch { return '' }
    $hit = ''
    foreach ($dir in @(Get-ChildItem -Path (Join-Path $env:LOCALAPPDATA 'Packages') -Directory -ErrorAction SilentlyContinue)) {
        if (Test-Path -LiteralPath (Join-Path $dir.FullName "LocalCache\Local\$name")) { $hit = $dir.Name; break }
    }
    Remove-Item -LiteralPath $probe -Force -ErrorAction SilentlyContinue
    return $hit
}

# Inside such a container: run the same step again as a normal process (started through WMI, which is
# outside the container), wait for it and show what it reported.
if ((-not $Outside) -and ($OutsideSteps -contains $Step)) {
    $container = Container
    if ($container) {
        $before = 0
        if (Test-Path -LiteralPath $Results) { $before = @(Get-Content -LiteralPath $Results -Encoding UTF8).Count }
        $console = Join-Path $Report "outside-$Step-console.txt"
        $exitFile = Join-Path $Report "outside-$Step.exit"
        Remove-Item -LiteralPath $exitFile -ErrorAction SilentlyContinue
        $inner = 'powershell.exe -NoProfile -ExecutionPolicy Bypass -File "' + $PSCommandPath + '" ' + $Step + ' -Outside'
        $line = 'cmd.exe /d /c "' + $inner + ' > "' + $console + '" 2>&1"'
        $created = $null
        try {
            $startup = New-CimInstance -ClassName Win32_ProcessStartup -Property @{ ShowWindow = [uint16]0 } -ClientOnly
            $created = Invoke-CimMethod -ClassName Win32_Process -MethodName Create -Arguments @{ CommandLine = $line; ProcessStartupInformation = $startup }
        } catch { $created = $null }
        if ($created -and $created.ReturnValue -eq 0) {
            Write-Output "[INFO] this shell runs inside an app container ($container); running step '$Step' outside it to see what Windows sees"
            $deadline = (Get-Date).AddMinutes(60)
            while ((Get-Date) -lt $deadline -and (Get-Process -Id $created.ProcessId -ErrorAction SilentlyContinue)) { Start-Sleep -Seconds 2 }
            $lines = @(Get-Content -LiteralPath $Results -Encoding UTF8)
            if ($lines.Count -gt $before) { $lines[$before..($lines.Count - 1)] | ForEach-Object { Write-Output $_ } }
            if (Test-Path -LiteralPath $exitFile) { exit ([int]([IO.File]::ReadAllText($exitFile).Trim())) }
            Write-Output "[FAIL] step '$Step' did not finish outside the container; see report\outside-$Step-console.txt"
            exit 1
        }
        Write-Output '[INFO] could not start a process outside the app container; running the step here'
    }
}

Say ("===== STEP {0}  ({1}){2}" -f $Step, (Get-Date -Format 'yyyy-MM-dd HH:mm:ss'), $(if ($Outside) { '  [outside app container]' } else { '' }))

# ------------------------------------------------------------------ steps
switch ($Step) {

'env' {
    $exe = Installer
    Info 'installer' (Split-Path -Leaf $exe)
    $sumFile = Get-ChildItem -Path $Here -Filter *.sha256.txt -File | Select-Object -First 1
    $actual = (Get-FileHash -Algorithm SHA256 -LiteralPath $exe).Hash.ToLower()
    if ($sumFile) {
        $expected = ((Get-Content -LiteralPath $sumFile.FullName -Encoding UTF8 | Select-Object -First 1) -split '\s+')[0].ToLower()
        Check 'SHA-256 matches the .sha256.txt file' ($actual -eq $expected) $actual
    } else { Check 'SHA-256 file present' $false 'copy the .sha256.txt file too' }
    $motw = Get-Item -LiteralPath $exe -Stream Zone.Identifier -ErrorAction SilentlyContinue
    Info 'installer has the "downloaded from the internet" mark (SmartScreen may warn)' ([bool]$motw)

    $os = Get-CimInstance Win32_OperatingSystem
    Info 'Windows' ("{0} {1} build {2} {3}" -f $os.Caption, $os.Version, $os.BuildNumber, $os.OSArchitecture)
    Info 'UI language / locale' ("{0} / {1}" -f (Get-UICulture).Name, (Get-Culture).Name)
    $acp = (Get-ItemProperty 'HKLM:\SYSTEM\CurrentControlSet\Control\Nls\CodePage' -ErrorAction SilentlyContinue).ACP
    Info 'ANSI code page (65001 = "Beta: use UTF-8" is on)' $acp
    Info 'PowerShell' $PSVersionTable.PSVersion.ToString()
    $dotnet = (Get-ItemProperty 'HKLM:\SOFTWARE\Microsoft\NET Framework Setup\NDP\v4\Full' -ErrorAction SilentlyContinue).Release
    Check '.NET Framework 4.5+ (needed by the installer window)' ($dotnet -ge 378389) "release $dotnet"
    $profileDir = $env:USERPROFILE
    Info 'user folder has non-ASCII characters' ([bool]($profileDir -match '[^\x00-\x7F]'))
    Info 'user folder has spaces' ($profileDir.Contains(' '))
    $pythons = @()
    foreach ($name in @('python', 'python3', 'py')) {
        foreach ($c in @(Get-Command $name -All -CommandType Application -ErrorAction SilentlyContinue)) {
            if ($c.Source) { $pythons += $c.Source }
        }
    }
    if ($pythons.Count) { Info 'Python on this PC (not needed; the installer brings its own)' ($pythons -join '; ') }
    else { Info 'Python on this PC' 'none (good: this is the typical user case)' }
    $sac = (Get-ItemProperty 'HKLM:\SYSTEM\CurrentControlSet\Control\CI\Policy' -ErrorAction SilentlyContinue).VerifiedAndReputablePolicyState
    $sacText = switch ($sac) { 0 { 'off' } 1 { 'ON (may block unsigned programs)' } 2 { 'evaluation mode' } default { 'not available' } }
    Info 'Smart App Control' $sacText
    try {
        $mp = Get-MpComputerStatus -ErrorAction Stop
        Info 'Microsoft Defender' ("running mode {0}, real-time protection {1}" -f $mp.AMRunningMode, $mp.RealTimeProtectionEnabled)
    } catch { Info 'Microsoft Defender' 'status not readable' }
    try {
        $av = Get-CimInstance -Namespace root/SecurityCenter2 -ClassName AntiVirusProduct -ErrorAction Stop | ForEach-Object { $_.displayName }
        Info 'antivirus products' ($av -join ', ')
    } catch { Info 'antivirus products' 'not readable' }
    $container = Container
    if ($container) { Info 'this shell runs inside an app container (AppData/HKCU writes redirected; install-related steps will run outside it)' $container }
    else { Info 'this shell runs inside an app container' 'no' }
    $drive = Get-PSDrive -Name ($env:USERPROFILE.Substring(0, 1)) -ErrorAction SilentlyContinue
    if ($drive) { Check 'free space on the install drive >= 1.5 GB' ($drive.Free -ge 1.5GB) ("{0:N1} GB free" -f ($drive.Free / 1GB)) }
    Check 'no LitDownloader installed yet' (-not (Test-Path $Key)) 'if FAIL: ask the user before continuing'
    Info 'default install folder already exists' (Test-Path -LiteralPath $DefaultRoot)
    Info 'data-folder pointer already exists' (Test-Path -LiteralPath $Pointer)
    try {
        $ie = Get-ItemProperty 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Internet Settings' -ErrorAction Stop
        Info 'Windows proxy setting (used by default to download the browser component)' ("enabled={0} server={1} autoconfig={2}" -f $ie.ProxyEnable, $ie.ProxyServer, $ie.AutoConfigURL)
    } catch { Info 'Windows proxy setting' 'not readable' }
    foreach ($url in @('https://api.crossref.org/works?rows=0', 'https://www.mdpi.com/', 'https://cloakbrowser.dev/', 'https://github.com/')) {
        try {
            $w = Invoke-WebRequest -Uri $url -UseBasicParsing -TimeoutSec 20 -Method Get -MaximumRedirection 5
            Info "network $url" ("HTTP {0}" -f $w.StatusCode)
        } catch {
            $code = $null
            try { $code = [int]$_.Exception.Response.StatusCode } catch { }
            if ($code) { Info "network $url" "HTTP $code (reachable)" } else { Info "network $url" ("NOT reachable: " + $_.Exception.Message) }
        }
    }
}

'check' {
    $root = Root
    $installed = Test-Path $Key
    Check 'registered in "Installed apps"' $installed
    if (-not $installed) { Finish }
    [IO.File]::WriteAllText((Join-Path $Report 'root.txt'), $root)
    $reg = Get-ItemProperty -Path $Key
    Info 'install folder' $root
    Check 'registered version' ($reg.DisplayVersion -eq $Version) $reg.DisplayVersion
    Check 'uninstall.exe exists' (Test-Path -LiteralPath (Join-Path $root 'app\uninstall.exe'))
    Check 'icon file exists' (Test-Path -LiteralPath ([string]$reg.DisplayIcon))
    $pointerOk = (Test-Path -LiteralPath $Pointer) -and (([IO.File]::ReadAllText($Pointer)).Trim().TrimEnd('\') -ieq $root)
    Check 'data-folder pointer (home.txt) points to the install folder' $pointerOk
    $links = Shortcuts $root
    Check 'Start menu shortcut' ([bool]$links['Programs'])
    Check 'desktop shortcut' ([bool]$links['Desktop']) 'FAIL is expected only if the desktop box was unticked'
    $log = Join-Path $root 'app\install.log'
    if (Test-Path -LiteralPath $log) { Copy-Item -LiteralPath $log -Destination (Join-Path $Report 'install-ui.log') -Force }
    Check 'install.log says finished' ((Test-Path -LiteralPath $log) -and ((Get-Content -LiteralPath $log -Raw -Encoding UTF8) -match 'install finished'))
    Info 'program folder size' ("{0} MB" -f (FolderMB (Join-Path $root 'app')))
    ProgramChecks $root 'installed:'
    $r = Lit $root 'doctor' 120
    [void](Save 'doctor-after-ui-install.txt' $r.Output)
    Check 'doctor runs' ($r.Code -eq 0) 'output in report\doctor-after-ui-install.txt'
    $s = Settings $root
    Info 'first-run wizard completed (setup_done)' ([bool]($s -and $s.setup_done))
    Info 'program processes running now (window open?)' ((OurProcesses $root).Count)
}

'download' {
    $root = Root
    $s = Settings $root
    if (-not ($s -and $s.setup_done)) {
        if (-not $Institution) {
            Check 'first-run setup done (wizard) or -Institution given' $false 'ask the user for the school name, then rerun with -Institution "<name>"'
            Finish
        }
        $r = Lit $root ('setup --institution "' + $Institution.Replace('"', '') + '" --store folder --accept') 180
        [void](Save 'setup-cli.txt' $r.Output)
        Check 'litdl setup (command line)' ($r.Code -eq 0) 'output in report\setup-cli.txt'
    }
    $hadBrowser = BrowserInData $root
    Info 'browser component already downloaded before this step' $hadBrowser
    $session = (Get-Process -Id $PID).SessionId
    Info 'Windows session of this shell (0 = services session, e.g. an agent started over SSH)' $session
    $brokerRunning = @((OurProcesses $root) | Where-Object { $_.CommandLine -match 'litdownloader\.broker' }).Count -gt 0
    Info 'download browser already running before this step (started from the window?)' $brokerRunning
    $componentState = Join-Path $root 'data\component.json'
    if (Test-Path -LiteralPath $componentState) {
        Info 'browser component download state before this step (background download from the wizard?)' ((Get-Content -LiteralPath $componentState -Raw -Encoding UTF8) -replace '\s+', ' ')
    }
    $r = Lit $root ('get ' + ($CliDois -join ' ') + ' --no-window --store folder') 3000
    [void](Save 'download-cli.txt' $r.Output)
    Info 'download step took' ("{0} s (includes the ~540 MB browser download on first use)" -f $r.Seconds)
    Check 'litdl get exit code 0' ($r.Code -eq 0) ("exit {0}; output in report\download-cli.txt" -f $r.Code)
    foreach ($doi in $CliDois) {
        $pdf = LibraryPdf $root $doi
        Check "PDF saved and valid: $doi" ([bool]($pdf -and (IsPdf $pdf))) ([string]$pdf)
    }
    Check 'browser component stored in the data folder' (BrowserInData $root)
    Check 'browser component NOT inside the program folder' (-not (BrowserInApp $root))
    $componentLines = @($r.Output -split "`n" | Where-Object { $_ -match '\[\u6D4F\u89C8\u5668\u7EC4\u4EF6\]' })
    Info 'browser component lines in the download output' $componentLines.Count
    foreach ($line in ($componentLines | Select-Object -Last 4)) { Say ('    ' + $line.Trim()) }
    $componentLog = Join-Path $root 'data\component.log'
    if (Test-Path -LiteralPath $componentLog) { Copy-Item -LiteralPath $componentLog -Destination (Join-Path $Report 'component-background.log') -Force }
    $b = Lit $root 'browser' 120
    [void](Save 'browser-status.txt' $b.Output)
    Check 'litdl browser (component status) runs' ($b.Code -eq 0) 'output in report\browser-status.txt'
    $brokerLog = Join-Path $root 'data\broker\broker.log'
    if (Test-Path -LiteralPath $brokerLog) {
        Get-Content -LiteralPath $brokerLog -Encoding UTF8 -Tail 300 | Set-Content -Path (Join-Path $Report 'broker-after-download.log') -Encoding UTF8
        $starts = @(Select-String -LiteralPath $brokerLog -Pattern 'broker( [0-9.]+)? start')
        if ($starts.Count) { Info 'last broker start line' $starts[-1].Line }
        if ($session -eq 0 -and -not $brokerRunning) {
            $last = if ($starts.Count) { $starts[-1].Line } else { '' }
            Check 'from session 0: browser started through Task Scheduler on the signed-in desktop' (
                ($last -match 'via=Task') -and ($last -notmatch 'session=0\b')) $last
        }
    }
    Info 'library folder' (LibraryDir $root)
}

'upgrade' {
    $root = Root
    if (-not (Test-Path $Key)) { Check 'installed before upgrade' $false; Finish }
    $guiPdf = LibraryPdf $root $GuiDoi
    Check "PDF from the download in the window (manual step B): $GuiDoi" ([bool]($guiPdf -and (IsPdf $guiPdf))) ([string]$guiPdf)
    if ((OurProcesses $root).Count -eq 0) {
        Start-Process -FilePath (Join-Path $root 'app\python\pythonw.exe') -ArgumentList '-X', 'utf8', '-m', 'litdownloader.gui' -WorkingDirectory (Join-Path $root 'app\python')
        Start-Sleep -Seconds 6
    }
    Info 'program processes running before upgrade (window open)' ((OurProcesses $root).Count)
    $settingsFile = Join-Path $root 'settings.json'
    $before = $null
    if (Test-Path -LiteralPath $settingsFile) { $before = (Get-FileHash -LiteralPath $settingsFile).Hash }
    $pdfBefore = @(Get-ChildItem -LiteralPath (LibraryDir $root) -Filter *.pdf -File -ErrorAction SilentlyContinue).Count
    $logFile = Join-Path $Report 'setup-upgrade.log'
    $r = Run (Installer) ('/quiet /nolaunch "/log=' + $logFile + '"') 600
    Info 'upgrade took' ("{0} s" -f $r.Seconds)
    Check 'upgrade installer exit code 0' ($r.Code -eq 0) ("exit {0}; journal in report\setup-upgrade.log" -f $r.Code)
    Check 'running window was closed by the installer' ((OurProcesses $root).Count -eq 0)
    Check 'no leftover app.new / app.old-* folders' (-not (Get-ChildItem -LiteralPath $root -Directory | Where-Object { $_.Name -like 'app.*' }))
    if ($before) { Check 'settings kept' ((Get-FileHash -LiteralPath $settingsFile).Hash -eq $before) }
    Check 'browser component kept (no new 540 MB download)' (BrowserInData $root)
    $pdfAfter = @(Get-ChildItem -LiteralPath (LibraryDir $root) -Filter *.pdf -File -ErrorAction SilentlyContinue).Count
    Check 'downloaded PDFs kept' ($pdfAfter -eq $pdfBefore) "$pdfBefore -> $pdfAfter"
    Check 'still registered' (Test-Path $Key)
    ProgramChecks $root 'after upgrade:'
}

'removed' {
    # after the user uninstalled from Settings (normally answering "No" to deleting data)
    $root = Root
    Info 'install folder checked' $root
    $uninstallLog = Join-Path $env:TEMP 'LitDownloader-uninstall.log'
    $lastLine = ''
    if (Test-Path -LiteralPath $uninstallLog) {
        Copy-Item -LiteralPath $uninstallLog -Destination (Join-Path $Report 'uninstall-ui.log') -Force
        $lastLine = @(Select-String -LiteralPath $uninstallLog -Pattern 'uninstall from' -SimpleMatch | Select-Object -Last 1).Line
    }
    Check 'uninstall record kept in %TEMP% (report\uninstall-ui.log)' ([bool]$lastLine) $lastLine
    $removedData = $lastLine -match '\(remove data\)'
    Info 'user chose to delete data ("Yes")' $removedData
    Check 'registry entry removed' (-not (Test-Path $Key))
    Check 'program folder removed' (-not (Test-Path -LiteralPath (Join-Path $root 'app')))
    $links = Shortcuts $root
    Check 'shortcuts removed' ($links.Count -eq 0)
    Check 'data-folder pointer removed' (-not (Test-Path -LiteralPath $Pointer))
    if ($removedData) {
        Check 'data removed as chosen: browser component' (-not (BrowserInData $root))
        Check 'data removed as chosen: settings.json' (-not (Test-Path -LiteralPath (Join-Path $root 'settings.json')))
    } else {
        Check 'data kept (user chose No): browser component' (BrowserInData $root)
        Check 'data kept (user chose No): settings.json' (Test-Path -LiteralPath (Join-Path $root 'settings.json'))
    }
    Check 'downloaded PDFs kept' (@(Get-ChildItem -LiteralPath (LibraryDir $root) -Filter *.pdf -File -ErrorAction SilentlyContinue).Count -gt 0)
    Start-Sleep -Seconds 3
    $temp = @(Get-ChildItem -Path $env:TEMP -Filter 'LitDownloader-uninstall-*.exe' -ErrorAction SilentlyContinue)
    Check 'temporary uninstaller copy cleaned up' ($temp.Count -eq 0) ("{0} left" -f $temp.Count)
    Check 'no program processes left' ((OurProcesses $root).Count -eq 0)
}

'reinstall' {
    $root = Root
    $logFile = Join-Path $Report 'setup-reinstall.log'
    $r = Run (Installer) ('/quiet /nolaunch "/dir=' + $root + '" "/log=' + $logFile + '"') 600
    Info 'reinstall took' ("{0} s" -f $r.Seconds)
    Check 'reinstall exit code 0' ($r.Code -eq 0) ("exit {0}" -f $r.Code)
    Check 'registered again' (Test-Path $Key)
    $s = Settings $root
    Check 'previous settings picked up (setup_done)' ([bool]($s -and $s.setup_done))
    Check 'browser component reused' (BrowserInData $root)
    $r = Lit $root 'doctor' 120
    [void](Save 'doctor-after-reinstall.txt' $r.Output)
    Check 'doctor runs' ($r.Code -eq 0) 'output in report\doctor-after-reinstall.txt'
}

'uninstall' {
    $root = Root
    $uninstaller = Join-Path $root 'app\uninstall.exe'
    if (-not (Test-Path -LiteralPath $uninstaller)) { Check 'uninstall.exe present' $false; Finish }
    $library = LibraryDir $root
    $logFile = Join-Path $Report 'uninstall-quiet.log'
    $r = Run $uninstaller ('/quiet /removedata "/log=' + $logFile + '"') 60
    Check 'quiet uninstall started (exit 0)' ($r.Code -eq 0) ("exit {0}" -f $r.Code)
    $deadline = (Get-Date).AddSeconds(120)
    while ((Get-Date) -lt $deadline -and ((Test-Path $Key) -or (Test-Path -LiteralPath (Join-Path $root 'app')))) { Start-Sleep -Seconds 2 }
    Start-Sleep -Seconds 6
    Check 'registry entry removed' (-not (Test-Path $Key))
    Check 'program folder removed' (-not (Test-Path -LiteralPath (Join-Path $root 'app')))
    Check 'shortcuts removed' ((Shortcuts $root).Count -eq 0)
    Check 'data removed (/removedata)' (-not (Test-Path -LiteralPath (Join-Path $root 'data')))
    Check 'task records removed' (-not (Test-Path -LiteralPath (Join-Path $root 'runs')))
    Check 'settings removed' (-not (Test-Path -LiteralPath (Join-Path $root 'settings.json')))
    Check 'data-folder pointer removed' (-not (Test-Path -LiteralPath $Pointer))
    Check 'downloaded PDFs NOT deleted (by design)' (@(Get-ChildItem -LiteralPath $library -Filter *.pdf -File -ErrorAction SilentlyContinue).Count -gt 0)
    $temp = @(Get-ChildItem -Path $env:TEMP -Filter 'LitDownloader-uninstall-*.exe' -ErrorAction SilentlyContinue)
    Check 'temporary uninstaller copy cleaned up' ($temp.Count -eq 0) ("{0} left" -f $temp.Count)
    Info 'left behind for the user to decide' ((Get-ChildItem -LiteralPath $root -Force -ErrorAction SilentlyContinue | ForEach-Object { $_.Name }) -join ', ')
}

'unicode' {
    if (Test-Path $Key) { Check 'main test install removed first' $false 'run the uninstall step before this one'; Finish }
    # an over-long folder must be refused before anything is written
    $long = Join-Path $env:USERPROFILE ('litdl-long-path-test-' + ('x' * 90))
    $r = Run (Installer) ('/quiet /nolaunch /noshortcuts /noregister "/dir=' + $long + '" "/log=' + (Join-Path $Report 'setup-longpath.log') + '"') 120
    Check 'over-long install folder refused cleanly' (($r.Code -ne 0) -and -not (Test-Path -LiteralPath $long)) ("exit {0}" -f $r.Code)
    if (Test-Path -LiteralPath $long) { Remove-Item -LiteralPath $long -Recurse -Force -ErrorAction SilentlyContinue }

    # short base on purpose (Windows' 260-character path limit), wherever this kit was copied to
    $parent = Join-Path $env:USERPROFILE ('litdl-' + (-join [char[]](0x6D4B, 0x8BD5)) + ' ' + (-join [char[]](0x76EE, 0x5F55)))
    $root = Join-Path $parent 'LitDownloader'
    Info 'install folder with Chinese characters and a space' $root
    $r = Run (Installer) ('/quiet /nolaunch /noshortcuts /noregister "/dir=' + $root + '" "/log=' + (Join-Path $Report 'setup-unicode.log') + '"') 600
    Check 'install into Chinese path (exit 0)' ($r.Code -eq 0) ("exit {0}, {1} s" -f $r.Code, $r.Seconds)
    if ($r.Code -eq 0) {
        ProgramChecks $root 'chinese path:'
        $r = Lit $root 'doctor' 120
        [void](Save 'doctor-unicode.txt' $r.Output)
        Check 'doctor in Chinese path' ($r.Code -eq 0) 'output in report\doctor-unicode.txt'
    }
    $r = Run (Installer) ('/uninstall /quiet /removedata "/dir=' + $root + '" "/log=' + (Join-Path $Report 'uninstall-unicode.log') + '"') 180
    Check 'uninstall from Chinese path (exit 0)' ($r.Code -eq 0) ("exit {0}" -f $r.Code)
    Check 'program folder removed' (-not (Test-Path -LiteralPath (Join-Path $root 'app')))
    Check 'data-folder pointer removed' (-not (Test-Path -LiteralPath $Pointer))
    if (Test-Path -LiteralPath $parent) { Remove-Item -LiteralPath $parent -Recurse -Force -ErrorAction SilentlyContinue }
    Check 'test folder cleaned up' (-not (Test-Path -LiteralPath $parent))
}

'collect' {
    $lines = @(Get-Content -LiteralPath $Results -Encoding UTF8)
    $fails = @($lines | Where-Object { $_ -like '`[FAIL`]*' })
    $passes = @($lines | Where-Object { $_ -like '`[PASS`]*' })
    Info 'all steps so far' ("{0} PASS, {1} FAIL" -f $passes.Count, $fails.Count)
    foreach ($line in $fails) { Say "  $line" }
    Info 'report folder' $Report
    Info 'files' ((Get-ChildItem -LiteralPath $Report -File | ForEach-Object { $_.Name }) -join ', ')
}
}

Finish
