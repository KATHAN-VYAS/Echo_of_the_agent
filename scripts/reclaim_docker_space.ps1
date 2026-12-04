<#
Shrinks Docker Desktop's WSL virtual disk and returns the space to its drive.
Run from an ADMINISTRATOR PowerShell:
    powershell -ExecutionPolicy Bypass -File .\scripts\reclaim_docker_space.ps1
Touches only Docker data. Never touches experiment-results (BOMs, reports, runs).
Add -Prune to also delete every Docker container/image/volume/build cache first.
#>
param(
  [string]$Vhdx = "E:\DockerDesktopData\New folder\DockerDesktopWSL\disk\docker_data.vhdx",
  [switch]$Prune
)
$ErrorActionPreference = "Stop"
$admin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole("Administrator")
if (-not $admin) { throw "Run this from an Administrator PowerShell." }
if (-not (Test-Path -LiteralPath $Vhdx)) { throw "Virtual disk not found: $Vhdx" }
$drive = (Split-Path -Qualifier $Vhdx)
function Report($label) {
  $size = (Get-Item -LiteralPath $Vhdx).Length / 1GB
  $free = (Get-PSDrive ($drive.TrimEnd(':'))).Free / 1GB
  "{0}: vhdx = {1:N2} GiB, free on {2} = {3:N2} GiB" -f $label, $size, $drive, $free
}
Report "Before"
$docker = (Get-Command docker -ErrorAction SilentlyContinue)
if ($docker) {
  try {
    docker info *> $null
    if ($LASTEXITCODE -eq 0) {
      "Docker contents:"; docker system df
      if ($Prune) { docker system prune -a --volumes -f }
    }
  } catch { "Docker engine not running; skipping prune." }
}
"Stopping Docker Desktop and WSL..."
Get-Process -Name "Docker Desktop","com.docker.backend","com.docker.build" -ErrorAction SilentlyContinue | Stop-Process -Force
wsl --shutdown
Start-Sleep -Seconds 10
if (Get-Command Optimize-VHD -ErrorAction SilentlyContinue) {
  Optimize-VHD -Path $Vhdx -Mode Full
} else {
  $script = Join-Path $env:TEMP "compact_docker_vhdx.txt"
  @("select vdisk file=`"$Vhdx`"", "attach vdisk readonly", "compact vdisk", "detach vdisk", "exit") | Set-Content -Encoding ASCII $script
  try { diskpart /s $script } finally { Remove-Item $script -ErrorAction SilentlyContinue }
}
Report "After"
$exe = Join-Path $env:LOCALAPPDATA "Programs\DockerDesktop\Docker Desktop.exe"
if (Test-Path $exe) { Start-Process $exe; "Docker Desktop restarting." }
