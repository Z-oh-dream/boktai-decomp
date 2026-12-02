# SPDX-License-Identifier: MPL-2.0
param(
    [Parameter(Mandatory)][string]$Repo,
    [Parameter(Mandatory)][string]$Out
)

$ErrorActionPreference = 'Stop'
$Repo = (Resolve-Path -LiteralPath $Repo).Path
$Out = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($Out)
$locator = Join-Path ${env:ProgramFiles(x86)} 'Microsoft Visual Studio/Installer/vswhere.exe'
$compiler = & $locator -latest -products '*' -find 'MSBuild\**\Bin\Roslyn\csc.exe' | Select-Object -First 1
if (-not $compiler) { throw 'VS Roslyn csc.exe was not found.' }

$resources = @(foreach ($game in 'boktai2', 'boktai3', 'boktaids') {
    $save = Join-Path $Repo "src/assets/$game.sav"
    "/resource:$save,battle.$game.sav"
    if ($game -eq 'boktaids') {
        foreach ($seat in 1..4) {
            $entry = Join-Path $Repo "src/assets/$game.wireless.$seat.ml1.gz"
            "/resource:$entry,battle.$game.wireless.$seat.ml1"
        }
    } else {
        $entry = Join-Path $Repo "src/assets/$game.start.sgm"
        "/resource:$entry,battle.$game.start"
    }
})
$resources += @(Get-ChildItem -LiteralPath (Join-Path $Repo 'src/localization') -File |
    Where-Object Extension -in '.tsv', '.bin' |
    ForEach-Object { "/resource:$($_.FullName),boksol.text.$($_.Name)" })
$sources = (Get-ChildItem -LiteralPath (Join-Path $Repo 'src') -Filter '*.cs' -File).FullName
& $compiler /nologo /target:exe /platform:x64 /optimize+ /utf8output /codepage:65001 /main:GoldenBattle `
    /reference:System.Windows.Forms.dll /reference:System.Drawing.dll /reference:Microsoft.VisualBasic.dll `
    "/out:$Out" @resources @sources (Join-Path $PSScriptRoot 'GoldenBattle.cs')
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
