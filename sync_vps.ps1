<#
.SYNOPSIS
    Sync data/, logs/, and reports/ from the VPS to the local workspace.

.EXAMPLE
    .\sync_vps.ps1
    .\sync_vps.ps1 -Folder data
    .\sync_vps.ps1 -VpsHost 187.127.138.189 -VpsUser ujjwal
#>
param(
    [string]$VpsUser   = "ujjwal",
    [string]$VpsHost   = "187.127.138.189",
    [string]$VpsPath   = "/home/ujjwal/src/dhanTradehull",
    [string[]]$Folder  = @("data", "logs", "reports"),
    [switch]$SkipMarkBackup
)

$ErrorActionPreference = "Stop"
$LocalRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
$allSucceeded = $true

Write-Host "============================================================" -ForegroundColor Cyan
Write-Host "  Syncing from ${VpsUser}@${VpsHost}:${VpsPath}" -ForegroundColor Cyan
Write-Host "  Local target: $LocalRoot" -ForegroundColor Cyan
Write-Host "============================================================" -ForegroundColor Cyan

foreach ($f in $Folder) {
    $localDir = Join-Path $LocalRoot $f
    if (-not (Test-Path $localDir)) {
        New-Item -ItemType Directory -Path $localDir | Out-Null
    }

    $remoteSrc = "${VpsUser}@${VpsHost}:${VpsPath}/${f}/*"
    Write-Host "`n[$f] Downloading $remoteSrc -> $localDir ..." -ForegroundColor Yellow

    & scp -r $remoteSrc "$localDir\"
    if ($LASTEXITCODE -ne 0) {
        Write-Warning "[$f] scp exited with code $LASTEXITCODE (folder may be empty or unreachable)."
        $allSucceeded = $false
    } else {
        Write-Host "[$f] Sync complete." -ForegroundColor Green
    }
}

if (-not $SkipMarkBackup) {
    if ($allSucceeded) {
        $backupTs = Get-Date -Format "yyyy-MM-dd HH:mm:ss"
        Write-Host "`n[backup] Marking backup timestamp on VPS ($backupTs)..." -ForegroundColor Yellow
        & ssh "${VpsUser}@${VpsHost}" "echo '$backupTs' > ${VpsPath}/.last_backup"
        if ($LASTEXITCODE -eq 0) {
            Write-Host "[backup] Updated ${VpsPath}/.last_backup on VPS." -ForegroundColor Green
        } else {
            Write-Warning "[backup] Failed to update .last_backup on VPS (ssh exited with $LASTEXITCODE)."
        }
    } else {
        Write-Warning "`n[backup] Skipping .last_backup update because one or more folders failed to sync."
    }
}

Write-Host "`nAll requested folders processed." -ForegroundColor Cyan
