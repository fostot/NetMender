param(
    [string]$PythonExe = "",
    [string]$TargetDir = "C:\Apps\NetMender"
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$scriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$sourceFile = Join-Path $scriptDir "NetMender.py"
$versionFile = Join-Path $scriptDir "VERSION"
$installerScript = Join-Path $scriptDir "NetMender.iss"
$buildRoot = Join-Path $scriptDir "build"
$outputDir = Join-Path $buildRoot "release"
$distExe = Join-Path $outputDir "NetMender.exe"
$targetExe = Join-Path $TargetDir "NetMender.exe"
$activeLog = Join-Path $TargetDir "Logs\Active.log"
$installerExe = $null

if ([string]::IsNullOrWhiteSpace($PythonExe)) {
    $preferred313 = & py -3.13 -c "import sys; print(sys.executable)" 2>$null
    if ($LASTEXITCODE -eq 0 -and -not [string]::IsNullOrWhiteSpace($preferred313)) {
        $PythonExe = $preferred313.Trim()
    }
    else {
        $PythonExe = "python"
    }
}

function Write-Step {
    param([string]$Message)
    Write-Host ""
    Write-Host "==> $Message" -ForegroundColor DarkYellow
}

function Test-IsAdmin {
    $identity = [Security.Principal.WindowsIdentity]::GetCurrent()
    $principal = New-Object Security.Principal.WindowsPrincipal($identity)
    return $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
}

function Read-Version {
    param([string]$Path)

    if (-not (Test-Path -LiteralPath $Path)) {
        throw "Version file not found: $Path"
    }

    $version = (Get-Content -LiteralPath $Path -TotalCount 1).Trim()
    if ([string]::IsNullOrWhiteSpace($version)) {
        throw "Version file is empty: $Path"
    }

    return $version
}

function Quote-Argument {
    param([string]$Value)

    if ($null -eq $Value) {
        return '""'
    }

    return '"' + $Value.Replace('"', '\"') + '"'
}

function Invoke-SelfElevated {
    $arguments = "-ExecutionPolicy Bypass -File $(Quote-Argument $PSCommandPath) -PythonExe $(Quote-Argument $PythonExe) -TargetDir $(Quote-Argument $TargetDir)"
    Write-Step "Requesting elevation to stop idle NetMender.exe"
    $process = Start-Process -FilePath "powershell.exe" -Verb RunAs -ArgumentList $arguments -PassThru -Wait
    exit $process.ExitCode
}

function Resolve-InnoSetupCompiler {
    $command = Get-Command ISCC.exe -ErrorAction SilentlyContinue
    if ($command) {
        return $command.Source
    }

    $command = Get-Command ISCC -ErrorAction SilentlyContinue
    if ($command) {
        return $command.Source
    }

    $candidates = @(
        (Join-Path $env:LOCALAPPDATA "Programs\Inno Setup 6\ISCC.exe"),
        "C:\Program Files (x86)\Inno Setup 6\ISCC.exe",
        "C:\Program Files\Inno Setup 6\ISCC.exe"
    )

    foreach ($candidate in $candidates) {
        if (Test-Path -LiteralPath $candidate) {
            return $candidate
        }
    }

    $fallbackRoots = @(
        (Join-Path $env:LOCALAPPDATA "Programs"),
        "C:\Program Files",
        "C:\Program Files (x86)"
    )

    foreach ($root in $fallbackRoots) {
        if (-not (Test-Path -LiteralPath $root)) {
            continue
        }

        $match = Get-ChildItem -LiteralPath $root -Recurse -Filter "ISCC.exe" -ErrorAction SilentlyContinue |
            Select-Object -First 1
        if ($match) {
            return $match.FullName
        }
    }

    return $null
}

function Ensure-InnoSetup {
    $compiler = Resolve-InnoSetupCompiler
    if ($compiler) {
        return $compiler
    }

    Write-Step "Installing missing package: JRSoftware.InnoSetup"
    winget install --id JRSoftware.InnoSetup --silent --accept-package-agreements --accept-source-agreements
    if ($LASTEXITCODE -ne 0) {
        throw "Failed to install JRSoftware.InnoSetup."
    }

    $compiler = Resolve-InnoSetupCompiler
    if (-not $compiler) {
        throw "Inno Setup compiler could not be located after installation."
    }

    return $compiler
}

function Read-ActiveSnapshot {
    param([string]$Path)

    $snapshot = @{}
    if (-not (Test-Path -LiteralPath $Path)) {
        return $snapshot
    }

    foreach ($line in Get-Content -LiteralPath $Path) {
        if ($line -match '^\s*([^=]+)=(.*)$') {
            $snapshot[$matches[1].Trim()] = $matches[2].Trim()
        }
    }

    return $snapshot
}

function Get-SnapshotValue {
    param(
        [hashtable]$Snapshot,
        [string]$Key,
        [string]$DefaultValue
    )

    if ($Snapshot.ContainsKey($Key) -and -not [string]::IsNullOrWhiteSpace($Snapshot[$Key])) {
        return $Snapshot[$Key]
    }

    return $DefaultValue
}

function Stop-IdleNetMenderInstances {
    param([string]$ActiveLogPath)

    $processes = @(Get-Process -Name "NetMender" -ErrorAction SilentlyContinue)
    if ($processes.Count -eq 0) {
        return
    }

    $snapshot = Read-ActiveSnapshot -Path $ActiveLogPath
    if ($snapshot.Count -eq 0) {
        throw "NetMender.exe is running, but $ActiveLogPath was not found. Close NetMender manually once, then future releases can auto-close idle instances."
    }

    $busy = (Get-SnapshotValue -Snapshot $snapshot -Key "Busy" -DefaultValue "UNKNOWN").ToUpperInvariant()
    $status = Get-SnapshotValue -Snapshot $snapshot -Key "Status" -DefaultValue "Unknown"
    $lastCommand = Get-SnapshotValue -Snapshot $snapshot -Key "LastCommand" -DefaultValue "Unknown"

    if ($busy -eq "YES") {
        throw "NetMender.exe is busy. Status: $status. Last command: $lastCommand"
    }

    if (-not (Test-IsAdmin)) {
        Invoke-SelfElevated
    }

    Write-Step "Stopping idle NetMender.exe"
    foreach ($process in $processes) {
        Stop-Process -Id $process.Id -Force -ErrorAction Stop
    }
    Start-Sleep -Seconds 2
}

function Ensure-Package {
    param([string]$PackageName)

    & $PythonExe -c "import importlib.util, sys; sys.exit(0 if importlib.util.find_spec('$PackageName') else 1)" 1>$null 2>$null
    if ($LASTEXITCODE -eq 0) {
        Write-Host "Package present: $PackageName" -ForegroundColor DarkGray
        return
    }

    Write-Step "Installing missing package: $PackageName"
    & $PythonExe -m pip install $PackageName
    if ($LASTEXITCODE -ne 0) {
        throw "Failed to install package '$PackageName'."
    }
}

function Copy-IfChanged {
    param(
        [string]$SourcePath,
        [string]$DestinationPath
    )

    if (-not (Test-Path -LiteralPath $SourcePath)) {
        throw "Source artifact not found: $SourcePath"
    }

    $copyRequired = $true
    if (Test-Path -LiteralPath $DestinationPath) {
        $sourceHash = (Get-FileHash -LiteralPath $SourcePath -Algorithm SHA256).Hash
        $destHash = (Get-FileHash -LiteralPath $DestinationPath -Algorithm SHA256).Hash
        if ($sourceHash -eq $destHash) {
            $copyRequired = $false
            Write-Host "Unchanged artifact: $DestinationPath" -ForegroundColor DarkGray
        }
    }

    if (-not $copyRequired) {
        return
    }

    $destinationDir = Split-Path -Parent $DestinationPath
    if (-not (Test-Path -LiteralPath $destinationDir)) {
        New-Item -ItemType Directory -Path $destinationDir -Force | Out-Null
    }

    $tempPath = "$DestinationPath.new"
    Copy-Item -LiteralPath $SourcePath -Destination $tempPath -Force
    try {
        if (Test-Path -LiteralPath $DestinationPath) {
            Remove-Item -LiteralPath $DestinationPath -Force
        }
    }
    catch {
        Remove-Item -LiteralPath $tempPath -Force -ErrorAction SilentlyContinue
        throw "Release target is locked. Close any running NetMender instances from $DestinationPath and run the release again."
    }
    Move-Item -LiteralPath $tempPath -Destination $DestinationPath -Force
    Write-Host "Released artifact: $DestinationPath" -ForegroundColor Green
}

Write-Step "Validating build prerequisites"
if (-not (Test-Path -LiteralPath $sourceFile)) {
    throw "Source file not found: $sourceFile"
}
if (-not (Test-Path -LiteralPath $installerScript)) {
    throw "Installer script not found: $installerScript"
}

Ensure-Package -PackageName "customtkinter"
Ensure-Package -PackageName "nuitka"
Ensure-Package -PackageName "zstandard"
$appVersion = Read-Version -Path $versionFile
$innoCompiler = Ensure-InnoSetup
Stop-IdleNetMenderInstances -ActiveLogPath $activeLog

Write-Step "Compiling NetMender.exe with Nuitka"
if (-not (Test-Path -LiteralPath $outputDir)) {
    New-Item -ItemType Directory -Path $outputDir -Force | Out-Null
}

$nuitkaArgs = @(
    "-m", "nuitka",
    "--standalone",
    "--onefile",
    "--windows-uac-admin",
    "--enable-plugin=tk-inter",
    "--include-package-data=customtkinter",
    "--assume-yes-for-downloads",
    "--windows-console-mode=disable",
    "--output-dir=$outputDir",
    $sourceFile
)

& $PythonExe @nuitkaArgs
if ($LASTEXITCODE -ne 0) {
    throw "Nuitka compilation failed."
}

Write-Step "Building installer"
$isccArgs = @(
    "/Qp",
    "/DAppVersion=$appVersion",
    "/DSourceExe=$distExe",
    "/DOutputDir=$outputDir",
    "/DDefaultInstallDir=$TargetDir",
    $installerScript
)
& $innoCompiler @isccArgs
if ($LASTEXITCODE -ne 0) {
    throw "Inno Setup compilation failed."
}

$installerExe = Join-Path $outputDir "NetMender-Setup-$appVersion.exe"
if (-not (Test-Path -LiteralPath $installerExe)) {
    throw "Installer output not found: $installerExe"
}

Write-Step "Deploying release artifacts"
Copy-IfChanged -SourcePath $distExe -DestinationPath $targetExe

Write-Step "Release complete"
Write-Host "Python used      : $PythonExe"
Write-Host "Version          : $appVersion"
Write-Host "Installer        : $installerExe"
Write-Host "Output directory : $outputDir"
Write-Host "Release location : $TargetDir"
