[CmdletBinding()]
param(
    [Parameter(Mandatory)][string]$ConfigPath,
    [switch]$Apply,
    [string]$VerifyPage
)
$ErrorActionPreference = 'Stop'
$repository = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
$config = Get-Content -LiteralPath $ConfigPath -Raw -Encoding UTF8 | ConvertFrom-Json
. (Join-Path $config.runtime_directory 'windows\Common.ps1')
$stateDir = Initialize-MigrationPrivateDirectory (Join-Path $config.state_directory 'expense-reconcile') $repository
$names = @('NOTION_TOKEN', 'EXPENSES_DB_ID', 'DAILY_LOG_DB_ID', 'DAILY_LOG_UPSERT_URL', 'WORKERS_BEARER_TOKEN')
$secrets = Read-MigrationSecrets $config.secret_directory $names $repository
$old = @{}
$lock = $null
$code = 1
try {
    try {
        $lock = [IO.File]::Open((Join-Path $stateDir 'reconcile.lock'), 'OpenOrCreate', 'ReadWrite', 'None')
    } catch [IO.IOException] {
        if (($_.Exception.HResult -band 65535) -eq 32) { exit 0 }
        throw
    }
    foreach ($name in $names) {
        if (-not $secrets[$name]) { throw 'expense_reconcile_missing_config' }
        $old[$name] = [Environment]::GetEnvironmentVariable($name, 'Process')
        [Environment]::SetEnvironmentVariable($name, $secrets[$name], 'Process')
    }
    $argsForPython = @('-m','scripts.reconcile_expenses','--state-dir',$stateDir)
    if ($Apply) { $argsForPython += '--apply' }
    if ($VerifyPage) { $argsForPython += @('--verify-page',$VerifyPage) }
    Push-Location -LiteralPath $repository
    try {
        & $config.python_path @argsForPython
        $code = $LASTEXITCODE
        if ($code -ne 0) { Write-MigrationFailure $stateDir 'expense-reconcile' $code }
    } finally {
        Pop-Location
    }
} finally {
    foreach ($name in $old.Keys) { [Environment]::SetEnvironmentVariable($name, $old[$name], 'Process') }
    $secrets.Clear()
    if ($lock) { $lock.Dispose() }
}
exit $code
