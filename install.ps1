# Preflight kit installer for Windows (PowerShell).
#   .\install.ps1 -DryRun     show what would change, change nothing
#   .\install.ps1             install (backs up your settings first)
# Run it yourself in a normal PowerShell window. The real work is in install.py.
# NOTE: written without access to a Windows machine, so it is UNTESTED.
param([switch]$DryRun, [switch]$WithAskRules, [string]$ClaudeDir, [string[]]$OwnOrigin)

$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$script = Join-Path $here 'install.py'
$extra = @()
if ($DryRun) { $extra += '--dry-run' }
if ($WithAskRules) { $extra += '--with-ask-rules' }
if ($ClaudeDir) { $extra += @('--claude-dir', $ClaudeDir) }
foreach ($o in $OwnOrigin) { $extra += @('--own-origin', $o) }

$candidates = @(@('py', '-3'), @('python'), @('python3'))
foreach ($c in $candidates) {
    if (Get-Command $c[0] -ErrorAction SilentlyContinue) {
        $pre = @()
        if ($c.Length -gt 1) { $pre = $c[1..($c.Length - 1)] }
        & $c[0] @pre $script @extra
        exit $LASTEXITCODE
    }
}
Write-Host 'Python 3 is needed (the guard is a Python script). Install it from https://www.python.org/ and run this again.'
exit 1
