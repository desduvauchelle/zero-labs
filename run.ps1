<#
.SYNOPSIS
  Run the app from source in your default browser (Windows 10/11 x64, PowerShell 5.1 or newer).
  First run creates a Python environment and installs everything (needs internet); later runs start in seconds.
.PARAMETER Cpu         PyTorch on the CPU. Default when no NVIDIA GPU is found.
.PARAMETER Gpu         PyTorch with CUDA (NVIDIA). Default when nvidia-smi works.
.PARAMETER NoOpen      Do not open the browser.
.PARAMETER Port        Listen on this port (default: a free port).
.PARAMETER SetupOnly   Install everything, check the imports, exit 0 without starting the server.
.PARAMETER Reinstall   Delete the environment first and install from scratch.
.NOTES
  Environment: VOICEAPP_DATA_DIR, VOICEAPP_TORCH_INDEX (for example https://download.pytorch.org/whl/cu128).
#>
param(
    [switch]$Cpu,
    [switch]$Gpu,
    [switch]$NoOpen,
    [int]$Port = 0,
    [switch]$SetupOnly,
    [switch]$Reinstall
)

$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
$CudaIndexDefault = 'https://download.pytorch.org/whl/cu130'
$CpuIndex = 'https://download.pytorch.org/whl/cpu'

function Fail([string]$Message) {
    Write-Host ("Error: " + $Message) -ForegroundColor Red
    exit 1
}

function Invoke-Native([string]$What, [string]$Exe, [string[]]$ArgList) {
    # Runs a native command with its output going straight to the console; stops on a non-zero exit code.
    & $Exe @ArgList
    if ($LASTEXITCODE -ne 0) { Fail ("$What failed (exit code $LASTEXITCODE). See the messages above.") }
}

if ($Cpu -and $Gpu) { Fail 'Use either -Cpu or -Gpu, not both.' }
if ($env:PROCESSOR_ARCHITECTURE -ne 'AMD64' -and $env:PROCESSOR_ARCHITEW6432 -ne 'AMD64') {
    Write-Host ("Warning: this is " + $env:PROCESSOR_ARCHITECTURE + ", not x64. Only Windows x64 is supported; trying anyway.") -ForegroundColor Yellow
}

if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
    Write-Host "Error: 'uv' (the Python package manager this app uses) was not found on your PATH." -ForegroundColor Red
    Write-Host 'Install it with the official command, open a NEW terminal, and run this again:'
    Write-Host '    powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"'
    Write-Host 'More options: https://docs.astral.sh/uv/getting-started/installation/'
    exit 1
}

$ProductFile = Join-Path $Root 'product.json'
$Product = Get-Content -Raw -Encoding UTF8 $ProductFile | ConvertFrom-Json
$Slug = $Product.slug
if (-not $Slug) { Fail "cannot read the slug from $ProductFile" }

if ($env:VOICEAPP_DATA_DIR) { $DataDir = $env:VOICEAPP_DATA_DIR }
else {
    $base = $env:LOCALAPPDATA
    if (-not $base) { $base = Join-Path $env:USERPROFILE 'AppData\Local' }
    $DataDir = Join-Path $base $Slug
}
$Venv = Join-Path $DataDir 'venv'
$Marker = Join-Path $Venv '.setup-ok'
New-Item -ItemType Directory -Force -Path $DataDir | Out-Null

# ---- which torch build ---------------------------------------------------------------------------------
$HasNvidia = $false
if (Get-Command nvidia-smi -ErrorAction SilentlyContinue) {
    try {
        & nvidia-smi -L *> $null
        if ($LASTEXITCODE -eq 0) { $HasNvidia = $true }
    } catch { $HasNvidia = $false }
}
if ($Gpu) { $Flavour = 'cuda' } elseif ($Cpu) { $Flavour = 'cpu' } elseif ($HasNvidia) { $Flavour = 'cuda' } else { $Flavour = 'cpu' }
if ($Flavour -eq 'cuda' -and -not $HasNvidia) {
    Fail "-Gpu was requested but 'nvidia-smi' does not work here (no NVIDIA driver/GPU found). Use -Cpu, or install the NVIDIA driver."
}
if ($env:VOICEAPP_TORCH_INDEX) { $TorchIndex = $env:VOICEAPP_TORCH_INDEX }
elseif ($Flavour -eq 'cuda') { $TorchIndex = $CudaIndexDefault }
else { $TorchIndex = $CpuIndex }

$MainReq = Join-Path $Root 'requirements-torch-windows.lock'
if (-not (Test-Path $MainReq)) { $MainReq = Join-Path $Root 'requirements-torch.txt' }
$NoDepsReq = Join-Path $Root 'requirements-torch-nodeps.txt'
foreach ($f in @($MainReq, $NoDepsReq)) { if (-not (Test-Path $f)) { Fail "missing requirements file $f" } }

$hashes = @()
foreach ($f in @($MainReq, $NoDepsReq)) { $hashes += (Get-FileHash -Algorithm SHA256 -LiteralPath $f).Hash.Substring(0, 16) }
$WantBuild = "build=$Flavour $TorchIndex"
$WantMarker = $WantBuild + "`n" + 'reqs=' + ($hashes -join '-')

function Read-Marker {
    if (Test-Path $Marker) { return ((Get-Content -Raw -Encoding UTF8 $Marker) -replace "`r", '').Trim() }
    return $null
}

# ---- environment ------------------------------------------------------------------------------------------
if ($Reinstall -and (Test-Path $Venv)) {
    Write-Host "Removing the old environment in $Venv ..."
    Remove-Item -Recurse -Force $Venv
}
$Have = Read-Marker
if ($Have) {
    $haveBuild = ($Have -split "`n")[0]
    if ($haveBuild -ne $WantBuild) {
        Write-Host "The PyTorch build changed ($haveBuild -> $WantBuild); recreating the environment ..."
        Remove-Item -Recurse -Force $Venv
        $Have = $null
    }
}
$VenvPy = Join-Path $Venv 'Scripts\python.exe'
if (-not (Test-Path $VenvPy)) {
    Write-Host "Creating Python 3.12 environment in $Venv ..."
    Invoke-Native 'Creating the Python environment' 'uv' @('venv', '--python', '3.12', $Venv)
}

if ($Have -ne $WantMarker) {
    if (Test-Path $Marker) { Remove-Item -Force $Marker }
    Write-Host "Installing dependencies (torch, $Flavour) - first run only, needs internet; this can take several minutes ..."
    Invoke-Native 'Installing PyTorch' 'uv' @('pip', 'install', '--python', $VenvPy, 'torch==2.11.0', 'torchaudio==2.11.0',
        '--index-url', $TorchIndex, '--extra-index-url', 'https://pypi.org/simple', '--index-strategy', 'unsafe-best-match')
    Invoke-Native 'Installing dependencies' 'uv' @('pip', 'install', '--python', $VenvPy, '-r', $MainReq)
    Invoke-Native 'Installing qwen-tts' 'uv' @('pip', 'install', '--python', $VenvPy, '--no-deps', '-r', $NoDepsReq)
    Write-Host 'Checking the installation ...'
    $env:PYTHONUTF8 = '1'
    Invoke-Native 'The import check' $VenvPy @('-c', 'import torch, qwen_tts; print(''torch'', torch.__version__, ''cuda available:'', torch.cuda.is_available())')
    [System.IO.File]::WriteAllText($Marker, $WantMarker, (New-Object System.Text.UTF8Encoding($false)))
    Write-Host 'Setup complete.'
}

if ($SetupOnly) {
    Write-Host "Setup only: done. Environment: $Venv"
    exit 0
}

# ---- start the server ---------------------------------------------------------------------------------------
$env:PYTHONUTF8 = '1'
$env:PYTHONUNBUFFERED = '1'
$env:HF_HUB_DISABLE_SYMLINKS_WARNING = '1'
$env:PYTHONPATH = Join-Path $Root 'server'
if ($Flavour -eq 'cpu' -and -not $env:VOICEAPP_DEVICE) { $env:VOICEAPP_DEVICE = 'cpu' }

$Tmp = Join-Path ([System.IO.Path]::GetTempPath()) ('voiceapp-run-' + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Force -Path $Tmp | Out-Null
$OutFile = Join-Path $Tmp 'out.txt'
$ErrFile = Join-Path $Tmp 'err.txt'
$ServerArgs = '-m voiceapp --port ' + $Port +
    ' --data-dir "' + $DataDir + '" --web-dir "' + (Join-Path $Root 'web') + '"' +
    ' --presets-dir "' + (Join-Path $Root 'voices\presets') + '" --product "' + $ProductFile + '" --no-stdin-watch'

$script:ErrPos = 0
function Show-ServerLog {
    # Copy new bytes of the server's stderr to the console.
    try {
        $fs = [System.IO.File]::Open($ErrFile, 'Open', 'Read', 'ReadWrite')
        try {
            if ($fs.Length -gt $script:ErrPos) {
                [void]$fs.Seek($script:ErrPos, 'Begin')
                $buf = New-Object byte[] ($fs.Length - $script:ErrPos)
                $n = $fs.Read($buf, 0, $buf.Length)
                $script:ErrPos += $n
                [Console]::Error.Write([System.Text.Encoding]::UTF8.GetString($buf, 0, $n))
            }
        } finally { $fs.Dispose() }
    } catch { }
}

$proc = Start-Process -FilePath $VenvPy -ArgumentList $ServerArgs -PassThru -NoNewWindow `
    -RedirectStandardOutput $OutFile -RedirectStandardError $ErrFile
try {
    $ready = $null
    $deadline = (Get-Date).AddSeconds(180)  # importing PyTorch on a cold disk can be slow
    while (-not $ready) {
        Show-ServerLog
        if (Test-Path $OutFile) {
            $line = Get-Content -Encoding UTF8 $OutFile -ErrorAction SilentlyContinue | Where-Object { $_ -like 'READY *' } | Select-Object -First 1
            if ($line) { $ready = $line; break }
        }
        if ($proc.HasExited) { Show-ServerLog; Fail 'the server exited before it was ready (see messages above).' }
        if ((Get-Date) -gt $deadline) { Fail 'the server did not become ready within 3 minutes.' }
        Start-Sleep -Milliseconds 200
    }
    $info = $ready.Substring(6) | ConvertFrom-Json
    $Url = 'http://127.0.0.1:' + $info.port + '/?token=' + $info.token
    Write-Host $ready
    Write-Host "Open: $Url   (Ctrl-C to stop)"
    if (-not $NoOpen) { Start-Process $Url }
    while (-not $proc.HasExited) {
        Show-ServerLog
        Start-Sleep -Milliseconds 300
    }
    Show-ServerLog
} finally {
    if ($proc -and -not $proc.HasExited) {
        try { Stop-Process -Id $proc.Id -Force } catch { }
    }
    Remove-Item -Recurse -Force $Tmp -ErrorAction SilentlyContinue
}
