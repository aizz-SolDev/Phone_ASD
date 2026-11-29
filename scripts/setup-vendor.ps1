# SolDev-Mirror - vendor bootstrap
# Downloads: Android platform-tools (adb), scrcpy server jar, and Python deps.
# Idempotent: safe to re-run.
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12

$root = Split-Path -Parent $PSScriptRoot
$vendor = Join-Path $root 'vendor'
New-Item -ItemType Directory -Force -Path $vendor | Out-Null
$log = Join-Path $vendor 'setup.log'

function Log($msg) {
    $line = "[{0}] {1}" -f (Get-Date -Format 'HH:mm:ss'), $msg
    Write-Host $line
    $line | Out-File -LiteralPath $log -Append -Encoding utf8
}

"=== SolDev-Mirror vendor bootstrap ===" | Out-File -LiteralPath $log -Encoding utf8

try {
    # ---------- 1. Android platform-tools (adb) ----------
    $adbExe = Join-Path $vendor 'platform-tools\adb.exe'
    if (Test-Path -LiteralPath $adbExe) {
        Log "SKIP platform-tools (already present)"
    }
    else {
        Log "GET platform-tools-latest-windows.zip"
        $zip = Join-Path $vendor 'platform-tools.zip'
        Invoke-WebRequest -UseBasicParsing -Uri 'https://dl.google.com/android/repository/platform-tools-latest-windows.zip' -OutFile $zip
        Log ("downloaded {0} MB" -f [math]::Round((Get-Item -LiteralPath $zip).Length / 1MB, 1))
        Expand-Archive -LiteralPath $zip -DestinationPath $vendor -Force
        Remove-Item -LiteralPath $zip -Force
        Log "OK  platform-tools"
    }
    Log ("adb => " + (& $adbExe version 2>&1 | Select-Object -First 1))

    # ---------- 2. scrcpy server ----------
    $srvDir = Join-Path $vendor 'scrcpy'
    $srv = Join-Path $srvDir 'scrcpy-server'
    if (Test-Path -LiteralPath $srv) {
        Log "SKIP scrcpy-server (already present)"
    }
    else {
        Log "GET scrcpy latest release metadata"
        $rel = Invoke-RestMethod -Headers @{ 'User-Agent' = 'SolDev-Mirror' } -Uri 'https://api.github.com/repos/Genymobile/scrcpy/releases/latest'
        $asset = $rel.assets | Where-Object { $_.name -like 'scrcpy-win64-*.zip' } | Select-Object -First 1
        if (-not $asset) { throw "no scrcpy-win64 asset in release $($rel.tag_name)" }
        $ver = $rel.tag_name -replace '^v', ''
        Log ("scrcpy {0} => {1}" -f $ver, $asset.name)

        $zip = Join-Path $vendor 'scrcpy.zip'
        Invoke-WebRequest -UseBasicParsing -Uri $asset.browser_download_url -OutFile $zip
        $tmp = Join-Path $vendor '_scrcpy_tmp'
        Remove-Item -LiteralPath $tmp -Recurse -Force -ErrorAction SilentlyContinue
        Expand-Archive -LiteralPath $zip -DestinationPath $tmp -Force
        $inner = Get-ChildItem -LiteralPath $tmp -Directory | Select-Object -First 1
        if (-not $inner) { $inner = Get-Item -LiteralPath $tmp }

        New-Item -ItemType Directory -Force -Path $srvDir | Out-Null
        $srvFile = Get-ChildItem -LiteralPath $inner.FullName -Filter 'scrcpy-server*' -File | Select-Object -First 1
        if (-not $srvFile) { throw "scrcpy-server not found in $($inner.FullName)" }
        Copy-Item -LiteralPath $srvFile.FullName -Destination $srv -Force
        foreach ($n in @('adb.exe', 'AdbWinApi.dll', 'AdbWinUsbApi.dll', 'scrcpy.exe', 'SDL2.dll', 'avcodec-*.dll', 'avformat-*.dll', 'avutil-*.dll', 'swresample-*.dll')) {
            Get-ChildItem -LiteralPath $inner.FullName -Filter $n -File -ErrorAction SilentlyContinue | ForEach-Object {
                Copy-Item -LiteralPath $_.FullName -Destination (Join-Path $srvDir $_.Name) -Force
            }
        }
        $ver | Out-File -LiteralPath (Join-Path $srvDir 'version.txt') -Encoding ascii -NoNewline
        Remove-Item -LiteralPath $tmp -Recurse -Force
        Remove-Item -LiteralPath $zip -Force
        Log "OK  scrcpy-server (version $ver)"
    }

    # ---------- 3. Python dependencies ----------
    Log "pip install -r requirements.txt"
    & python -m pip install --no-input --disable-pip-version-check -r (Join-Path $root 'requirements.txt') 2>&1 |
        Out-File -LiteralPath $log -Append -Encoding utf8
    Log ("pip exit code = " + $LASTEXITCODE)

    "=== DONE ===" | Out-File -LiteralPath $log -Append -Encoding utf8
    Write-Host "=== DONE ==="
}
catch {
    Log ("ERROR: " + $_.Exception.Message)
    "=== FAILED ===" | Out-File -LiteralPath $log -Append -Encoding utf8
    exit 1
}
