param(
    [string]$TaskName = "FeishuChatCollector",
    [int]$LogTail = 30
)

$ErrorActionPreference = "Stop"
$ProjectDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$VenvPython = Join-Path $ProjectDir ".venv\Scripts\python.exe"
$LogFile = Join-Path $ProjectDir "logs\collector.log"
$DatabaseFile = Join-Path $ProjectDir "data\feishu.db"

. (Join-Path $ProjectDir "credentials.ps1")
$CredentialPath = Get-FeishuCredentialFile

function Get-AcPowerTimeout {
    param(
        [Parameter(Mandatory = $true)]
        [string]$SettingAlias
    )

    $Output = powercfg /query SCHEME_CURRENT SUB_SLEEP $SettingAlias 2>$null |
        Out-String
    if ($Output -match "(?:当前交流电源设置索引|Current AC Power Setting Index):\s+0x([0-9a-fA-F]+)") {
        return [Convert]::ToInt64($Matches[1], 16)
    }
    return $null
}

Write-Host "项目目录：$ProjectDir"
Write-Host "DPAPI 凭证：$(if (Test-Path -LiteralPath $CredentialPath) { '存在' } else { '不存在' })"
Write-Host "数据库：$(if (Test-Path -LiteralPath $DatabaseFile) { '存在' } else { '不存在' })"

$SleepSeconds = Get-AcPowerTimeout -SettingAlias "STANDBYIDLE"
$HibernateSeconds = Get-AcPowerTimeout -SettingAlias "HIBERNATEIDLE"
Write-Host "交流电自动睡眠：$(if ($SleepSeconds -eq 0) { '已关闭' } elseif ($null -eq $SleepSeconds) { '无法识别' } else { \"$SleepSeconds 秒\" })"
Write-Host "交流电自动休眠：$(if ($HibernateSeconds -eq 0) { '已关闭' } elseif ($null -eq $HibernateSeconds) { '无法识别' } else { \"$HibernateSeconds 秒\" })"

$Task = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
if ($null -eq $Task) {
    Write-Host "计划任务：未安装"
}
else {
    $Info = Get-ScheduledTaskInfo -TaskName $TaskName
    Write-Host "计划任务：$($Task.State)"
    Write-Host "上次运行：$($Info.LastRunTime)"
    Write-Host "上次结果：$($Info.LastTaskResult)"
    Write-Host "下次运行：$($Info.NextRunTime)"
}

$Processes = Get-Process python -ErrorAction SilentlyContinue |
    Where-Object { $_.Path -eq $VenvPython }
if ($Processes) {
    Write-Host "采集进程：运行中"
    $Processes | Select-Object Id, StartTime, Path | Format-Table -AutoSize
}
else {
    Write-Host "采集进程：未发现"
}

if (Test-Path -LiteralPath $LogFile -PathType Leaf) {
    Write-Host ""
    Write-Host "最近日志：$LogFile"
    Get-Content -LiteralPath $LogFile -Encoding UTF8 -Tail $LogTail
}
else {
    Write-Host "日志：尚未生成"
}
