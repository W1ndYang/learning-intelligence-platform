param(
    [int]$SyncMinutes = 30,
    [int]$LookbackHours = 48,
    [switch]$NoAutoDownload,
    [switch]$PromptCredentials,
    [string]$CredentialFile = ""
)

$ErrorActionPreference = "Stop"

$ProjectDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$VenvPython = Join-Path $ProjectDir ".venv\Scripts\python.exe"
. (Join-Path $ProjectDir "credentials.ps1")

if (-not (Test-Path $VenvPython)) {
    throw "尚未安装依赖，请先运行 .\setup.ps1"
}

$Credential = Get-FeishuAppCredential `
    -Path $CredentialFile `
    -ForcePrompt:$PromptCredentials
$SecretPlainText = $null

try {
    $env:FEISHU_APP_ID = $Credential.UserName
    $SecretPlainText = $Credential.GetNetworkCredential().Password
    $env:FEISHU_APP_SECRET = $SecretPlainText
    $env:FEISHU_SYNC_INTERVAL_MINUTES = $SyncMinutes
    $env:FEISHU_SYNC_LOOKBACK_HOURS = $LookbackHours
    $env:FEISHU_AUTO_DOWNLOAD = if ($NoAutoDownload) { "0" } else { "1" }
    Set-Location $ProjectDir
    & $VenvPython collector.py
}
finally {
    Remove-Item Env:FEISHU_APP_SECRET -ErrorAction SilentlyContinue
    Remove-Item Env:FEISHU_APP_ID -ErrorAction SilentlyContinue
    Remove-Item Env:FEISHU_SYNC_INTERVAL_MINUTES -ErrorAction SilentlyContinue
    Remove-Item Env:FEISHU_SYNC_LOOKBACK_HOURS -ErrorAction SilentlyContinue
    Remove-Item Env:FEISHU_AUTO_DOWNLOAD -ErrorAction SilentlyContinue
    $SecretPlainText = $null
    $Credential = $null
}
