param(
    [string]$ExePath = ""
)

$ExeCandidates = @()
if ($ExePath) { $ExeCandidates += $ExePath }
$ExeCandidates += @(
    "$PSScriptRoot\TPSourceSync.exe",
    "$PSScriptRoot\dist\TPSourceSync\TPSourceSync.exe",
    "$PSScriptRoot\dist\TPSourceSync.exe"
)

$ResolvedExe = $null
foreach ($c in $ExeCandidates) {
    if ($c -and (Test-Path -LiteralPath $c)) {
        $ResolvedExe = $c
        break
    }
}

if (-not $ResolvedExe) {
    Write-Error "Không tìm thấy TPSourceSync.exe. Hãy đặt script cạnh TPSourceSync.exe hoặc chạy 'python build_exe.py' trước."
    exit 1
}

$IconCandidates = @(
    "$PSScriptRoot\_internal\assets\icon.ico",
    "$PSScriptRoot\assets\icon.ico"
)
$IconPath = $null
foreach ($ic in $IconCandidates) {
    if (Test-Path -LiteralPath $ic) {
        $IconPath = $ic
        break
    }
}

$WshShell = New-Object -ComObject WScript.Shell
$ShortcutDesc = "TP Source Sync — Đồng bộ căn hộ LDPlayer & Google Sheets lên Website"

# 1. Shortcut ngoài Desktop
$Desktop = [Environment]::GetFolderPath("Desktop")
$DesktopLink = Join-Path $Desktop "TP Source Sync.lnk"
$sc1 = $WshShell.CreateShortcut($DesktopLink)
$sc1.TargetPath = $ResolvedExe
$sc1.WorkingDirectory = Split-Path $ResolvedExe -Parent
$sc1.Description = $ShortcutDesc
if ($IconPath) { $sc1.IconLocation = $IconPath }
$sc1.Save()

# 2. Shortcut trong Start Menu
$StartMenu = Join-Path ([Environment]::GetFolderPath("Programs")) "TP Source Sync.lnk"
$sc2 = $WshShell.CreateShortcut($StartMenu)
$sc2.TargetPath = $ResolvedExe
$sc2.WorkingDirectory = Split-Path $ResolvedExe -Parent
$sc2.Description = $ShortcutDesc
if ($IconPath) { $sc2.IconLocation = $IconPath }
$sc2.Save()

Write-Host "[OK] Đã tạo shortcut:"
Write-Host "  - Exe       : $ResolvedExe"
Write-Host "  - Desktop   : $DesktopLink"
Write-Host "  - Start Menu: $StartMenu"
