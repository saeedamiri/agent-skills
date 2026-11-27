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
$previousRole = [Environment]::GetEnvironmentVariable('AGENT_ROLE', 'Process')
$previousCap = [Environment]::GetEnvironmentVariable('CONTEXT_CAP_MAIN', 'Process')
try {
    if ($args.Count -eq 0 -or ($args.Count -eq 1 -and $args[0] -notmatch '^-' -and $args[0] -notin @('resume', 'fork', 'agents', 'exec', 'review', 'login', 'logout', 'mcp', 'plugin', 'app-server', 'remote-control', 'app', 'cloud', 'features', 'help', 'update', 'doctor', 'sandbox', 'debug', 'queue', 'archive', 'delete', 'unarchive'))) {
        $python = (Get-Command python -ErrorAction Stop).Source
        $threadId = & $python (Join-Path $PSScriptRoot 'gpt_thread.py') --codex $cli --profile (Join-Path $base 'gpt.config.toml')
        if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
        & $cli --remote 'unix://' --approve-for-me --profile gpt resume $threadId @args
    }
    elseif ($args.Count -gt 0 -and $args[0] -eq 'resume') {
        $env:AGENT_ROLE = $null
        $env:CONTEXT_CAP_MAIN = $null
        & $cli app-server daemon start | Out-Null
        if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
        & $cli --remote 'unix://' --approve-for-me --profile gpt @args
    }
    else {
        $env:AGENT_ROLE = 'router'
        $env:CONTEXT_CAP_MAIN = '185'
        & $cli --no-daemon --approve-for-me --profile gpt @args
    }
    $result = $LASTEXITCODE
}
finally {
    [Environment]::SetEnvironmentVariable('AGENT_ROLE', $previousRole, 'Process')
    [Environment]::SetEnvironmentVariable('CONTEXT_CAP_MAIN', $previousCap, 'Process')
}
exit $result
