param(
    [string]$TaskName = "FeishuChatCollector"
)

$ErrorActionPreference = "Stop"
$Task = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
if ($null -eq $Task) {
    Write-Host "未找到计划任务：$TaskName"
    exit 0
}

Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
Write-Host "已卸载计划任务：$TaskName"
Write-Host "此操作不会删除凭证、数据库、事件、归档或日志。"
