# Launch an isolated router session; all remaining arguments go to the CLI.
$ErrorActionPreference = 'Stop'
$base = if ($env:CODEX_HOME) { $env:CODEX_HOME } else { Join-Path $HOME '.codex' }
if (-not (Test-Path -LiteralPath (Join-Path $base 'gpt.config.toml'))) {
    python (Join-Path $PSScriptRoot '..\install.py') codex | Out-Null
    if ($LASTEXITCODE -ne 0) { throw 'Router setup failed.' }
}
$cli = Join-Path $env:LOCALAPPDATA 'Programs\OpenAI\Codex\bin\codex.exe'
if (-not (Test-Path -LiteralPath $cli)) {
    $cli = (Get-Command codex.exe -ErrorAction Stop).Source
}
$python = (Get-Command python -ErrorAction Stop).Source
& $python (Join-Path $PSScriptRoot 'gpt_thread.py') --codex $cli --profile (Join-Path $base 'gpt.config.toml') --dispatch -- @args
exit $LASTEXITCODE
