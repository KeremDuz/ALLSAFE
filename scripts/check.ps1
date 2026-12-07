$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path -Parent $PSScriptRoot
Set-Location -LiteralPath $projectRoot
$testDirectory = Join-Path '.local' ('pytest-' + [guid]::NewGuid().ToString('N'))
$python = '.\.venv\Scripts\python.exe'

# Windows PowerShell 5.1 turns a native command's stderr into error records when the output
# is captured; with 'Stop' that ends the script although the command succeeded (unittest
# writes its report to stderr). Success is decided by the exit code alone.
function Invoke-Check {
    param([Parameter(Mandatory)][string[]]$Arguments)
    $previous = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        & $python @Arguments 2>&1 | ForEach-Object {
            if ($_ -is [System.Management.Automation.ErrorRecord]) { "$($_.TargetObject)" } else { "$_" }
        }
        $code = $LASTEXITCODE
    } finally {
        $ErrorActionPreference = $previous
    }
    if ($code -ne 0) { exit $code }
}

$paths = @('apps/api', 'scripts/demo_enrollment.py', 'scripts/home_server.py', 'deploy/home/tests')
Invoke-Check (@('-m', 'ruff', 'check') + $paths)
Invoke-Check (@('-m', 'ruff', 'format', '--check') + $paths)
Invoke-Check @('-m', 'pytest', 'apps/api/tests', '-q', "--basetemp=$testDirectory")
Invoke-Check @('-m', 'unittest', 'discover', '-s', 'deploy/home/tests', '-v')
exit 0
