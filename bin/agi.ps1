# Launch an Antigravity (agy) cycle router session; remaining arguments pass through.
$ErrorActionPreference = 'Stop'
$base = if ($env:ANTIGRAVITY_CONFIG_DIR) { $env:ANTIGRAVITY_CONFIG_DIR } else { Join-Path $HOME '.gemini\config' }
if (-not (Test-Path -LiteralPath (Join-Path $base 'agi.config.json')) -or
    -not (Test-Path -LiteralPath (Join-Path $base 'agents\agi-router.md'))) {
    python (Join-Path $PSScriptRoot '..\install.py') agy | Out-Null
    if ($LASTEXITCODE -ne 0) { throw 'Antigravity router setup failed.' }
}
$python = (Get-Command python -ErrorAction Stop).Source
& $python (Join-Path $PSScriptRoot 'agi_launcher.py') @args
exit $LASTEXITCODE
