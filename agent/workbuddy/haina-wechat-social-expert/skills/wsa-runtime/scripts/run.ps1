$ErrorActionPreference = 'Stop'
$env:WSA_INTERACTION_MODE = 'workbuddy'
$env:PYTHONUTF8 = '1'
$runtime = Join-Path $PSScriptRoot 'bridge.py'
if (Get-Command py.exe -ErrorAction SilentlyContinue) {
    & py.exe -3 -I -B -S -X utf8 $runtime @args
} else {
    & python.exe -I -B -S -X utf8 $runtime @args
}
exit $LASTEXITCODE
