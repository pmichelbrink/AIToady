<#
.SYNOPSIS
  Sets up and starts the AIToady Email Archive.
.PARAMETER Setup
  Install Python, Node.js and Ollama with winget (if missing), create the venv, install
  packages, build the UI and pull the recommended models.
.PARAMETER Build
  Rebuild the UI (frontend\dist) before starting.
.PARAMETER Port
  Port for the web UI and API. Default 8020.
.PARAMETER LocalOnly
  Listen on localhost only instead of all network interfaces.
#>
param(
    [switch]$Setup,
    [switch]$Build,
    [int]$Port = 8020,
    [switch]$LocalOnly
)
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

$models = @("qwen3-embedding:0.6b", "gemma4:12b", "gpt-oss:20b")

function Test-Command($name) { [bool](Get-Command $name -ErrorAction SilentlyContinue) }
function Update-SessionPath {
    $env:Path = [Environment]::GetEnvironmentVariable("Path", "Machine") + ";" +
                [Environment]::GetEnvironmentVariable("Path", "User")
}
function Invoke-Checked([scriptblock]$command, [string]$what) {
    & $command
    if ($LASTEXITCODE -ne 0) { throw "$what failed (exit code $LASTEXITCODE)." }
}

if ($Setup) {
    foreach ($tool in @(@("py", "Python.Python.3.12"), @("node", "OpenJS.NodeJS.LTS"), @("ollama", "Ollama.Ollama"))) {
        if (-not (Test-Command $tool[0])) {
            winget install --id $tool[1] -e --accept-source-agreements --accept-package-agreements
            Update-SessionPath
        }
    }
    if (-not (Test-Path ".venv")) { Invoke-Checked { py -3.12 -m venv .venv } "Creating the virtual environment" }
    Invoke-Checked { & .\.venv\Scripts\python.exe -m pip install --upgrade pip } "Upgrading pip"
    Invoke-Checked { & .\.venv\Scripts\python.exe -m pip install -r requirements.txt } "Installing Python packages"
    Push-Location frontend
    try { Invoke-Checked { npm install --no-audit --no-fund } "npm install" } finally { Pop-Location }
    $Build = $true
    foreach ($m in $models) { Invoke-Checked { ollama pull $m } "Pulling $m" }
}

if ($Build -or -not (Test-Path "frontend\dist\index.html")) {
    Push-Location frontend
    try { Invoke-Checked { npm run build } "Building the UI" } finally { Pop-Location }
}

if (-not (Test-Path ".venv\Scripts\python.exe")) {
    throw "Virtual environment not found. Run: .\run.ps1 -Setup"
}

$bindHost = if ($LocalOnly) { "127.0.0.1" } else { "0.0.0.0" }
$env:EMAIL_PORT = "$Port"
Write-Host "UI on this machine: http://localhost:$Port/"
if (-not $LocalOnly) {
    $ips = Get-NetIPAddress -AddressFamily IPv4 -ErrorAction SilentlyContinue |
           Where-Object { $_.IPAddress -notlike "127.*" -and $_.IPAddress -notlike "169.254.*" } |
           Select-Object -ExpandProperty IPAddress
    foreach ($ip in $ips) { Write-Host "UI on the network:  http://${ip}:$Port/" }
    $rule = Get-NetFirewallRule -DisplayName "AIToady Email Archive" -ErrorAction SilentlyContinue
    if (-not $rule) {
        Write-Host ""
        Write-Host "Other machines need a firewall rule. In an administrator PowerShell, run:" -ForegroundColor Yellow
        Write-Host "  New-NetFirewallRule -DisplayName 'AIToady Email Archive' -Direction Inbound -Protocol TCP -LocalPort $Port -Action Allow -Profile Private" -ForegroundColor Yellow
        Write-Host ""
    }
}
Push-Location backend
try {
    & ..\.venv\Scripts\python.exe -m uvicorn app.main:app --host $bindHost --port $Port
} finally { Pop-Location }
