<#
Runs SetupBench cases in batches of five with cleanup after every case and batch.
    .\scripts\run_batches.ps1 -Model <model-name>            # one batch of 5
    .\scripts\run_batches.ps1 -Model <model-name> -Batches 3 # up to three batches
Cleanup (inside setupbench_batch.py): after each case its results are written to
reports/summary.json, then the case container is removed (kept if a completed case
lacks its BOM). After each batch the base images pulled for that batch are removed.
BOMs, reports, runs (task result, time, tokens) are never deleted.
Stops early if free space drops below -MinFreeGb on the results drive or Docker's drive.
#>
param(
  [Parameter(Mandatory)][string]$Model,
  [int]$Batches = 1,
  [int]$BatchSize = 5,
  [double]$MinFreeGb = 5,
  [string]$DockerDrive = "E:\",
  [switch]$RetryBlocked
)
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root
$py = Join-Path $root ".venv\Scripts\python.exe"
if (-not (Test-Path $py)) { $py = "python" }
$out = Join-Path $root "experiment-results\setupbench-study"
$backup = Join-Path $out "reports\summary.backup.json"
for ($i = 1; $i -le $Batches; $i++) {
  Copy-Item (Join-Path $out "reports\summary.json") $backup -Force
  $runArgs = @("setupbench_batch.py","--output",$out,"--model",$Model,"--batch-size",$BatchSize,
            "--docker-data-drive",$DockerDrive,"--min-free-gb",$MinFreeGb)
  if ($RetryBlocked) { $runArgs += "--retry-blocked" }
  "=== Batch $i of $Batches ==="
  & $py @runArgs 2>&1 | Tee-Object -Variable lines
  $text = $lines -join "`n"
  "Containers still present after batch: " + @(docker ps -a -q).Count
  if ($text -match "Started 0 case") { "No eligible cases left."; break }
  if ($text -match "stopping before") { "Low disk space; stopping."; break }
}
$s = Get-Content (Join-Path $out "reports\summary.json") | ConvertFrom-Json
"Tested: $($s.tested)  Successful: $($s.successful)  BOMs: $($s.cases_with_bom)"
