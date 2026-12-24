$ErrorActionPreference = 'Stop'
$env:WSA_INTERACTION_MODE = 'workbuddy'
$env:PYTHONUTF8 = '1'
$runtime = Join-Path $PSScriptRoot 'bridge.py'
$ops = $args
$OutputEncoding = [System.Text.UTF8Encoding]::new($false)
$candidates = @()
if ($env:WSA_PYTHON) { $candidates += $env:WSA_PYTHON }
if ($env:VIRTUAL_ENV) { $candidates += (Join-Path $env:VIRTUAL_ENV 'Scripts\python.exe') }
foreach ($name in 'py.exe','python.exe','python3.exe') {
    $cmd = Get-Command $name -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($cmd) { $candidates += $cmd.Source }
}
foreach ($exe in $candidates) {
    if (-not (Test-Path -LiteralPath $exe -PathType Leaf)) { continue }
    $prefix = @()
    if ((Split-Path $exe -Leaf) -eq 'py.exe') { $prefix = @('-3') }
    & $exe @prefix -I -B -S -X utf8 -c 'import sys,sqlite3;sys.exit(sys.version_info<(3,11))'
    if ($LASTEXITCODE -ne 0) { continue }
    if ($ops.Count -eq 2 -and $ops[1] -eq '-') {
        $input | & $exe @prefix -I -B -S -X utf8 $runtime @ops
    } else {
        & $exe @prefix -I -B -S -X utf8 $runtime @ops
    }
    exit $LASTEXITCODE
}
'{"ok":false,"code":"PYTHON_REQUIRED","error":"Use the host Python 3.11+ with sqlite3 and the bundled bridge.py."}'
exit 70
