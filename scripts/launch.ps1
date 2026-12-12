param([switch]$Check)

$ErrorActionPreference = 'Stop'
$uvVersion = '0.13.9'
$uvHome = Join-Path $env:LOCALAPPDATA 'Starforged\uv'
$logDir = Join-Path $env:LOCALAPPDATA 'Starforged\logs'
$root = Split-Path -Parent $PSScriptRoot
$baseUrl = 'http://127.0.0.1:8765'
$runId = [guid]::NewGuid().ToString('N')
$log = Join-Path $logDir "$runId-launch.log"
$serverLog = Join-Path $logDir "$runId-server.log"
$setupLog = Join-Path $logDir "$runId-setup.log"
$server = $null
$installer = $null
$stage = 'prepare the launcher'

function Write-LaunchLog($message) {
    Write-Host $message
    Add-Content -LiteralPath $log -Value $message
}

function Test-UvVersion($path) {
    if (!(Test-Path -LiteralPath $path -PathType Leaf)) { return $false }
    $version = & $path --version
    return ($LASTEXITCODE -eq 0 -and $version -match '^uv (\d+\.\d+\.\d+)(?:\s|$)' -and
        [version]$Matches[1] -ge [version]$uvVersion)
}

try {
    Set-Location -LiteralPath $root
    New-Item -ItemType Directory -Force -Path $logDir | Out-Null
    Write-LaunchLog "Details: $logDir (run $runId)"

    $stage = 'find or install uv'
    $uv = Join-Path $uvHome 'uv.exe'
    if (!(Test-UvVersion $uv)) {
        $systemUv = Get-Command uv.exe -CommandType Application -ErrorAction SilentlyContinue |
            Select-Object -First 1
        if ($systemUv -and (Test-UvVersion $systemUv.Source)) {
            $uv = $systemUv.Source
        } else {
            Write-LaunchLog "Installing uv $uvVersion for this user. Internet access is required."
            $installer = Join-Path $env:TEMP "starforged-uv-$runId.ps1"
            [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
            Invoke-WebRequest -UseBasicParsing -Uri "https://github.com/astral-sh/uv/releases/download/$uvVersion/uv-installer.ps1" -OutFile $installer
            $installerHash = '43b64ed13b8abfcdb3bcfc6ad6a1600dec0849d9e656c18f8ad81305b5d6d4a2'
            if ((Get-FileHash -LiteralPath $installer -Algorithm SHA256).Hash -ne $installerHash) {
                throw 'The official uv installer did not match the expected SHA-256 checksum.'
            }
            $env:UV_UNMANAGED_INSTALL = $uvHome
            $install = Start-Process -FilePath (Join-Path $PSHOME 'powershell.exe') -ArgumentList @(
                '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', ('"{0}"' -f $installer)
            ) -NoNewWindow -Wait -PassThru -RedirectStandardOutput $setupLog -RedirectStandardError "$setupLog.err"
            if ($install.ExitCode -ne 0 -or !(Test-UvVersion $uv)) {
                throw "uv installation failed. See $setupLog and $setupLog.err."
            }
        }
    }

    $stage = 'synchronize the locked environment'
    Write-LaunchLog 'Preparing the application environment. The first launch can take a few minutes.'
    $env:UV_PROJECT_ENVIRONMENT = Join-Path $root '.venv'
    $syncLog = Join-Path $logDir "$runId-sync.log"
    $sync = Start-Process -FilePath $uv -ArgumentList @(
        'sync', '--locked', '--no-default-groups', '--no-editable', '--no-build-package', 'pydantic-core'
    ) -NoNewWindow -Wait -PassThru -RedirectStandardOutput $syncLog -RedirectStandardError "$syncLog.err"
    if ($sync.ExitCode -ne 0) {
        throw "uv could not install the locked environment. Check network access and see $syncLog.err."
    }

    $stage = 'prepare the pinned Datasworn schema'
    $python = Join-Path $env:UV_PROJECT_ENVIRONMENT 'Scripts\python.exe'
    $schemaLog = Join-Path $logDir "$runId-schema.log"
    $schema = Start-Process -FilePath $python -ArgumentList @(
        'scripts/fetch_reference_schema.py'
    ) -NoNewWindow -Wait -PassThru -RedirectStandardOutput $schemaLog -RedirectStandardError "$schemaLog.err"
    if ($schema.ExitCode -ne 0) {
        throw "See $schemaLog.err for the schema setup error."
    }

    $stage = 'start the local server'
    $server = Start-Process -FilePath $python -ArgumentList @(
        '-m', 'uvicorn', 'starforged.web:app', '--host', '127.0.0.1', '--port', '8765'
    ) -NoNewWindow -PassThru -RedirectStandardOutput "$serverLog.stdout" -RedirectStandardError $serverLog

    $stage = 'verify the local server'
    $deadline = [DateTime]::UtcNow.AddSeconds(30)
    $healthy = $false
    do {
        if ($server.HasExited) { throw "The server exited. Check whether port 8765 is free and see $serverLog." }
        # Require this process to report a successful bind before probing the port.
        if (Select-String -LiteralPath $serverLog -Pattern 'Uvicorn running on http://127.0.0.1:8765' -SimpleMatch -Quiet -ErrorAction SilentlyContinue) {
            try {
                $health = Invoke-RestMethod -UseBasicParsing -Uri "$baseUrl/health" -TimeoutSec 2
                $healthy = $health.status -eq 'ok'
            } catch {
                # The startup deadline bounds transient HTTP errors.
            }
        }
        if (!$healthy) { Start-Sleep -Milliseconds 250 }
    } until ($healthy -or [DateTime]::UtcNow -ge $deadline)
    if (!$healthy -or $server.HasExited) { throw "The health check failed. See $serverLog." }

    Write-LaunchLog "Backend is healthy at $baseUrl/"
    if (!$Check) {
        try {
            Start-Process "$baseUrl/play"
        } catch {
            Write-LaunchLog "Could not open your browser. Open $baseUrl/play manually."
        }
        Write-LaunchLog 'Press Ctrl+C or close this window to stop the server.'
        $server.WaitForExit()
        if ($server.ExitCode -ne 0) { throw "The server exited with code $($server.ExitCode). See $serverLog." }
    }
} catch {
    $message = "Unable to ${stage}: $($_.Exception.Message)"
    Write-Host $message -ForegroundColor Red
    Write-Host "Diagnostic logs: $logDir"
    if (Test-Path -LiteralPath $log) { Add-Content -LiteralPath $log -Value $message }
    exit 1
} finally {
    if ($server -and !$server.HasExited) {
        # A Windows venv executable can spawn the base interpreter as a child.
        & "$env:SystemRoot\System32\taskkill.exe" /PID $server.Id /T /F 2>&1 | Out-Null
    }
    if ($installer) { Remove-Item -LiteralPath $installer -Force -ErrorAction SilentlyContinue }
}
