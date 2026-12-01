param([string]$TaskName = 'Atlas AI - Runtime recovery')
$ErrorActionPreference = 'Stop'
$atlasRoot = (Resolve-Path -LiteralPath (Split-Path -Parent $PSScriptRoot)).Path
$atlasPython = Join-Path $atlasRoot '.venv\Scripts\pythonw.exe'
$atlasRegistration = Join-Path $atlasRoot 'storage\runtime_recovery_registration.json'
if (!(Test-Path -LiteralPath $atlasPython) -or !(Test-Path -LiteralPath $atlasRegistration)) {
    throw 'Pinned Python and explicit runtime recovery registration are required.'
}
$atlasAction = New-ScheduledTaskAction -Execute $atlasPython -Argument '-m tools.runtime_recovery' -WorkingDirectory $atlasRoot
$atlasLogon = New-ScheduledTaskTrigger -AtLogOn
$atlasPeriodic = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(5) -RepetitionInterval (New-TimeSpan -Minutes 5)
$atlasPrincipal = New-ScheduledTaskPrincipal -UserId ([Security.Principal.WindowsIdentity]::GetCurrent().Name) -LogonType Interactive -RunLevel Limited
# The process lock permits one monitor. A periodic launch can replace a dead
# monitor even when a service it previously spawned remains alive.
$atlasSettings = New-ScheduledTaskSettingsSet -MultipleInstances Parallel -Priority 4 -ExecutionTimeLimit ([TimeSpan]::Zero) -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
try {
    Register-ScheduledTask -TaskName $TaskName -Action $atlasAction -Trigger @($atlasLogon,$atlasPeriodic) -Principal $atlasPrincipal -Settings $atlasSettings -Description 'Sleep-aware, bounded recovery of missing Atlas services. Never stops a running process or submits a broker order.' -Force -ErrorAction Stop | Out-Null
    Start-ScheduledTask -TaskName $TaskName -ErrorAction Stop
    Get-ScheduledTask -TaskName $TaskName -ErrorAction Stop | Select-Object TaskName,State,@{Name='Priority';Expression={$_.Settings.Priority}},@{Name='ExecutionTimeLimit';Expression={$_.Settings.ExecutionTimeLimit}}
} catch {
    if ($_.Exception.Message -notmatch 'Access is denied') { throw }
    $atlasStartup = [Environment]::GetFolderPath('Startup')
    $atlasShortcutPath = Join-Path $atlasStartup 'Atlas Runtime Recovery.lnk'
    $atlasShell = New-Object -ComObject WScript.Shell
    $atlasShortcut = $atlasShell.CreateShortcut($atlasShortcutPath)
    $atlasShortcut.TargetPath = $atlasPython
    $atlasShortcut.Arguments = '"' + (Join-Path $atlasRoot 'tools\runtime_recovery.py') + '"'
    $atlasShortcut.WorkingDirectory = $atlasRoot
    $atlasShortcut.WindowStyle = 7
    $atlasShortcut.Description = 'Atlas missing-service recovery; respects sleep and interface preferences.'
    $atlasShortcut.Save()
    Start-Process -FilePath $atlasShortcutPath -WindowStyle Hidden
    [pscustomobject]@{State='User startup shortcut installed';TaskRegistration='Access denied';Shortcut=$atlasShortcutPath}
}
