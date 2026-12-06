param([switch]$StageOnly)
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$python = Join-Path $root 'desktop\.venv\Scripts\python.exe'
$stage = Join-Path $root '.cache\agenda-build'
$dist = Join-Path $stage 'dist'
$icon = Join-Path $PSScriptRoot 'agenda.ico'
New-Item -ItemType Directory -Force -Path $stage | Out-Null
$common = @('--noconfirm', '--onefile', '--paths', $root, '--distpath', $dist, '--workpath', (Join-Path $stage 'work'), '--specpath', $stage, '--icon', $icon)
& $python -m PyInstaller @common --console --name agendactl (Join-Path $PSScriptRoot 'agendactl.py')
if ($LASTEXITCODE -ne 0) { throw 'Timetable CLI packaging failed.' }
& $python -m PyInstaller @common --windowed --name DesktopAgenda (Join-Path $PSScriptRoot 'app.py')
if ($LASTEXITCODE -ne 0) { throw 'Timetable desktop packaging failed.' }
if ($StageOnly) { return }
foreach ($name in 'agendactl.exe', 'DesktopAgenda.exe') {
    Copy-Item -LiteralPath (Join-Path $dist $name) -Destination (Join-Path $PSScriptRoot $name) -Force
}
