param(
    [ValidateSet("Install", "Uninstall", "Status", "Start", "Stop")]
    [string]$Action = "Install"
)

$TaskName = "InstaKgramAutoReels"
$ProjectDir = Split-Path -Parent $PSScriptRoot
$PythonW = Join-Path $ProjectDir ".venv\Scripts\pythonw.exe"
$Runner = Join-Path $ProjectDir "run_background.py"
$PidFile = Join-Path $ProjectDir "data\server.pid"

switch ($Action) {
    "Install" {
        if (-not (Test-Path $PythonW)) {
            throw "pythonw.exe not found at $PythonW"
        }
        $taskAction = New-ScheduledTaskAction -Execute $PythonW -Argument "`"$Runner`"" -WorkingDirectory $ProjectDir
        $trigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
        $settings = New-ScheduledTaskSettingsSet `
            -AllowStartIfOnBatteries `
            -DontStopIfGoingOnBatteries `
            -StartWhenAvailable `
            -ExecutionTimeLimit (New-TimeSpan -Days 0) `
            -RestartCount 3 `
            -RestartInterval (New-TimeSpan -Minutes 1) `
            -MultipleInstances IgnoreNew
        $principal = New-ScheduledTaskPrincipal -UserId $env:USERNAME -LogonType Interactive -RunLevel Limited

        Register-ScheduledTask `
            -TaskName $TaskName `
            -Action $taskAction `
            -Trigger $trigger `
            -Settings $settings `
            -Principal $principal `
            -Description "Runs InstaKgram Auto-Reels FastAPI server silently in the background at user logon." `
            -Force | Out-Null

        Write-Output "Scheduled task '$TaskName' installed successfully."
    }
    "Uninstall" {
        Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false -ErrorAction SilentlyContinue
        Write-Output "Scheduled task '$TaskName' removed."
    }
    "Start" {
        Start-ScheduledTask -TaskName $TaskName
        Write-Output "Scheduled task '$TaskName' started."
    }
    "Stop" {
        Stop-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
        if (Test-Path $PidFile) {
            $serverPid = Get-Content $PidFile -ErrorAction SilentlyContinue
            if ($serverPid) {
                Stop-Process -Id ([int]$serverPid) -Force -ErrorAction SilentlyContinue
            }
        }
        Write-Output "Scheduled task '$TaskName' stopped."
    }
    "Status" {
        Get-ScheduledTask -TaskName $TaskName | Select-Object TaskName, State
        Get-ScheduledTaskInfo -TaskName $TaskName | Select-Object LastRunTime, LastTaskResult, NextRunTime
    }
}
