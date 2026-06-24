[CmdletBinding(SupportsShouldProcess = $true)]
param(
    [string]$TaskName = "FeishuChatCollector",
    [int]$SyncMinutes = 30,
    [int]$LookbackHours = 48,
    [switch]$NoAutoDownload,
    [switch]$StartNow
)

$ErrorActionPreference = "Stop"
$ProjectDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$Runner = Join-Path $ProjectDir "run-background.ps1"
$CredentialHelper = Join-Path $ProjectDir "credentials.ps1"

. $CredentialHelper

if (-not (Test-Path -LiteralPath $Runner -PathType Leaf)) {
    throw "未找到后台启动脚本：$Runner"
}

$CredentialPath = Get-FeishuCredentialFile
if (-not (Test-Path -LiteralPath $CredentialPath -PathType Leaf)) {
    throw "尚未保存 DPAPI 凭证，请先运行 .\save-credentials.ps1"
}

$CurrentUser = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name
$PowerShellPath = Join-Path $PSHOME "powershell.exe"
if (-not (Test-Path -LiteralPath $PowerShellPath)) {
    $PowerShellPath = "powershell.exe"
}

$RunnerArguments = @(
    "-NoProfile"
    "-WindowStyle Hidden"
    "-ExecutionPolicy Bypass"
    "-File `"$Runner`""
    "-SyncMinutes $SyncMinutes"
    "-LookbackHours $LookbackHours"
)
if ($NoAutoDownload) {
    $RunnerArguments += "-NoAutoDownload"
}

$Action = New-ScheduledTaskAction `
    -Execute $PowerShellPath `
    -Argument ($RunnerArguments -join " ") `
    -WorkingDirectory $ProjectDir
$Trigger = New-ScheduledTaskTrigger -AtLogOn -User $CurrentUser
$Principal = New-ScheduledTaskPrincipal `
    -UserId $CurrentUser `
    -LogonType Interactive `
    -RunLevel Limited
$Settings = New-ScheduledTaskSettingsSet `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -StartWhenAvailable `
    -DontStopOnIdleEnd `
    -RestartCount 999 `
    -RestartInterval (New-TimeSpan -Minutes 1) `
    -ExecutionTimeLimit ([TimeSpan]::Zero) `
    -MultipleInstances IgnoreNew

if (-not $PSCmdlet.ShouldProcess($TaskName, "安装或更新飞书采集计划任务")) {
    Write-Host "计划任务配置检查通过，未执行安装。"
    exit 0
}

Register-ScheduledTask `
    -TaskName $TaskName `
    -Action $Action `
    -Trigger $Trigger `
    -Principal $Principal `
    -Settings $Settings `
    -Description "飞书教辅群消息采集、历史补采和媒体下载" `
    -Force | Out-Null

Write-Host "已安装计划任务：$TaskName"
Write-Host "运行账号：$CurrentUser"
Write-Host "触发方式：该 Windows 用户登录时启动"
Write-Host "异常退出：1 分钟后自动重启"
Write-Host "日志文件：$(Join-Path $ProjectDir 'logs\collector.log')"
Write-Host ""
Write-Host "注意：电脑重启后必须登录该账号一次；锁屏不影响采集。"

if ($StartNow) {
    try {
        Start-ScheduledTask -TaskName $TaskName
        Write-Host "已请求立即启动。"
    }
    catch {
        Write-Warning "计划任务已安装，但立即启动失败：$($_.Exception.Message)"
    }
}
