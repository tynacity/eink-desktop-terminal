param([switch]$StageOnly)
$ErrorActionPreference = 'Stop'
$projectDir = Split-Path -Parent $PSScriptRoot
$pythonExe = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
$buildDir = Join-Path $projectDir '.cache\desktop-build'
$distDir = Join-Path $buildDir 'dist'
$homeArtwork = (Join-Path $PSScriptRoot 'home-base-648x480.png') + ';.'
New-Item -ItemType Directory -Force -Path $buildDir | Out-Null
$rendererDll = Join-Path $buildDir 'term-preview.dll'
& (Join-Path $PSScriptRoot 'build-term-preview.ps1') -Destination $rendererDll
$offlineRenderer = $rendererDll + ';.'
$avatars = foreach ($state in 'idle','working','confirm') {
    '--add-data'
    (Join-Path $PSScriptRoot "avatars\$state.png") + ';avatars'
}
& $pythonExe -m PyInstaller --noconfirm --clean --paths $projectDir --onefile --add-binary $offlineRenderer --add-data $homeArtwork --windowed --name EInkTerminal @avatars --icon (Join-Path $PSScriptRoot 'app.ico') --distpath $distDir --workpath (Join-Path $buildDir 'work') --specpath $buildDir (Join-Path $PSScriptRoot 'app.py')
if ($LASTEXITCODE -ne 0) { throw 'Desktop packaging failed.' }
& $pythonExe -m PyInstaller --noconfirm --clean --paths $projectDir --onefile --add-binary $offlineRenderer --add-data $homeArtwork --console --name einkctl --icon (Join-Path $PSScriptRoot 'app.ico') --distpath $distDir --workpath (Join-Path $buildDir 'work') --specpath $buildDir (Join-Path $PSScriptRoot 'einkctl.py')
if ($LASTEXITCODE -ne 0) { throw 'CLI packaging failed.' }
if ($StageOnly) { return }
foreach ($name in 'EInkTerminal.exe', 'einkctl.exe') {
    Copy-Item -LiteralPath (Join-Path $distDir $name) -Destination (Join-Path $PSScriptRoot $name) -Force
}
$parallelGui = Join-Path $PSScriptRoot 'EInkTerminal-CLI.exe'
if (Test-Path -LiteralPath $parallelGui) {
    Copy-Item -LiteralPath (Join-Path $distDir 'EInkTerminal.exe') -Destination $parallelGui -Force
}
$shortcutShell = New-Object -ComObject WScript.Shell
foreach ($entry in '桌面终端', '墨水屏控制台', '今日小窗') {
    $shortcut = $shortcutShell.CreateShortcut((Join-Path $projectDir ($entry + '.lnk')))
    $shortcut.TargetPath = Join-Path $PSScriptRoot 'EInkTerminal.exe'
    $shortcut.WorkingDirectory = $projectDir
    $shortcut.IconLocation = $shortcut.TargetPath
    $shortcut.Arguments = switch ($entry) {
        '墨水屏控制台' { '--page device' }
        '今日小窗' { '--compact' }
        default { '--page todos' }
    }
    $shortcut.Description = $entry
    $shortcut.Save()
}
