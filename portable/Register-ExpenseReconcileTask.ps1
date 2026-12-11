[CmdletBinding()]
param([Parameter(Mandatory)][string]$ConfigPath, [switch]$PlanOnly)
$ErrorActionPreference = 'Stop'
$taskPath = '\CodexMigrationBatch\notion-diary-automation\'
$taskName = 'expense-reconcile'
$configFile = (Resolve-Path -LiteralPath $ConfigPath).Path
$launcher = Join-Path $PSScriptRoot 'Invoke-ExpenseReconcile.ps1'
$repository = Split-Path -Parent $PSScriptRoot
$shell = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
$argsForTask = '-NoLogo -NoProfile -NonInteractive -WindowStyle Hidden -File "' + $launcher + '" -ConfigPath "' + $configFile + '" -Apply'
$escape = { param($value) [Security.SecurityElement]::Escape($value) }
$sid = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
$start = [DateTime]::UtcNow.AddHours(9).Date.ToString('yyyy-MM-dd') + 'T03:20:00+09:00'
$xml = @"
<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.4" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo><Description>Reconcile Notion expense totals and relations without publishing diary mail</Description></RegistrationInfo>
  <Triggers>
    <CalendarTrigger><Repetition><Interval>PT6H</Interval><Duration>P1D</Duration></Repetition><StartBoundary>$start</StartBoundary><Enabled>true</Enabled><ScheduleByDay><DaysInterval>1</DaysInterval></ScheduleByDay></CalendarTrigger>
    <EventTrigger><Enabled>true</Enabled><Subscription>&lt;QueryList&gt;&lt;Query Id="0" Path="System"&gt;&lt;Select Path="System"&gt;*[System[Provider[@Name='Microsoft-Windows-Kernel-Power'] and EventID=507]]&lt;/Select&gt;&lt;/Query&gt;&lt;/QueryList&gt;</Subscription><Delay>PT2M</Delay></EventTrigger>
    <LogonTrigger><Enabled>true</Enabled><UserId>$sid</UserId><Delay>PT2M</Delay></LogonTrigger>
  </Triggers>
  <Principals><Principal id="Owner"><UserId>$sid</UserId><LogonType>InteractiveToken</LogonType><RunLevel>LeastPrivilege</RunLevel></Principal></Principals>
  <Settings><MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy><DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries><StopIfGoingOnBatteries>false</StopIfGoingOnBatteries><StartWhenAvailable>true</StartWhenAvailable><ExecutionTimeLimit>PT45M</ExecutionTimeLimit></Settings>
  <Actions Context="Owner"><Exec><Command>$(& $escape $shell)</Command><Arguments>$(& $escape $argsForTask)</Arguments><WorkingDirectory>$(& $escape $repository)</WorkingDirectory></Exec></Actions>
</Task>
"@
if ($PlanOnly) { $xml; return }
if (Get-ScheduledTask -TaskPath $taskPath -TaskName $taskName -ErrorAction SilentlyContinue) { throw 'existing_expense_reconcile_task' }
Register-ScheduledTask -TaskPath $taskPath -TaskName $taskName -Xml $xml
