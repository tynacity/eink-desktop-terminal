param([string]$Destination = (Join-Path $PSScriptRoot 'term-preview.dll'))
$ErrorActionPreference = 'Stop'
$source = Join-Path $PSScriptRoot '..\firmware\src\term_home.cpp'
& g++ -std=c++11 -O2 -Wall -Wextra -shared -static -o $Destination $source
if ($LASTEXITCODE -ne 0) { throw 'Offline home renderer build failed.' }
