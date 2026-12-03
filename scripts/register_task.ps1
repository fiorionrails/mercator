param(
    [switch]$WakeToRun
)

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$python = (Get-Command python.exe -CommandType Application | Select-Object -First 1).Source
$recorder = Join-Path $root 'recorder.py'
$taskName = 'PadariaAnalyticsRecorder'

& $python $recorder check
if ($LASTEXITCODE -ne 0) {
    throw 'A verificação do gravador falhou. Confira o volume, as ferramentas e o .env.'
}

$user = [Security.Principal.WindowsIdentity]::GetCurrent().Name
$action = New-ScheduledTaskAction -Execute $python -Argument ('"{0}" run' -f $recorder) -WorkingDirectory $root
$firstRun = [datetime]::Today.AddHours(5)
if ($firstRun -le (Get-Date)) {
    $firstRun = $firstRun.AddDays(1)
}
$trigger = New-ScheduledTaskTrigger -Daily -At $firstRun
$principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited
$options = @{
    MultipleInstances = 'IgnoreNew'
    ExecutionTimeLimit = [timespan]::Zero
    StartWhenAvailable = $true
    RestartCount = 3
    RestartInterval = [timespan]::FromMinutes(5)
    AllowStartIfOnBatteries = $true
    DontStopIfGoingOnBatteries = $true
    WakeToRun = $WakeToRun
}
$settings = New-ScheduledTaskSettingsSet @options

Register-ScheduledTask -TaskName $taskName -Action $action -Trigger $trigger -Principal $principal -Settings $settings
Get-ScheduledTaskInfo -TaskName $taskName | Select-Object NextRunTime, LastRunTime, LastTaskResult
