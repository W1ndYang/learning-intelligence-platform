param(
    [int]$SyncMinutes = 30,
    [int]$LookbackHours = 48,
    [switch]$NoAutoDownload,
    [string]$CredentialFile = ""
)

$ErrorActionPreference = "Stop"
$ProjectDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$VenvPython = Join-Path $ProjectDir ".venv\Scripts\python.exe"
$LogsDir = Join-Path $ProjectDir "logs"
$LogFile = Join-Path $LogsDir "collector.log"

. (Join-Path $ProjectDir "credentials.ps1")

New-Item -ItemType Directory -Path $LogsDir -Force | Out-Null

if (-not (Test-Path -LiteralPath $VenvPython -PathType Leaf)) {
    Add-Content -LiteralPath $LogFile -Encoding UTF8 -Value (
        "$(Get-Date -Format o) [启动失败] 未找到 Python：$VenvPython"
    )
    exit 2
}

try {
    $Credential = Get-FeishuAppCredential -Path $CredentialFile
}
catch {
    Add-Content -LiteralPath $LogFile -Encoding UTF8 -Value (
        "$(Get-Date -Format o) [启动失败] $($_.Exception.Message)"
    )
    exit 3
}

$SecretPlainText = $null
$ExitCode = 1

try {
    $env:FEISHU_APP_ID = $Credential.UserName
    $SecretPlainText = $Credential.GetNetworkCredential().Password
    $env:FEISHU_APP_SECRET = $SecretPlainText
    $env:FEISHU_SYNC_INTERVAL_MINUTES = $SyncMinutes
    $env:FEISHU_SYNC_LOOKBACK_HOURS = $LookbackHours
    $env:FEISHU_AUTO_DOWNLOAD = if ($NoAutoDownload) { "0" } else { "1" }
    $env:FEISHU_LOG_FILE = $LogFile

    Set-Location $ProjectDir
    & $VenvPython collector.py
    $ExitCode = $LASTEXITCODE
}
catch {
    Add-Content -LiteralPath $LogFile -Encoding UTF8 -Value (
        "$(Get-Date -Format o) [运行异常] $($_.Exception.Message)"
    )
    $ExitCode = 1
}
finally {
    Remove-Item Env:FEISHU_APP_SECRET -ErrorAction SilentlyContinue
    Remove-Item Env:FEISHU_APP_ID -ErrorAction SilentlyContinue
    Remove-Item Env:FEISHU_SYNC_INTERVAL_MINUTES -ErrorAction SilentlyContinue
    Remove-Item Env:FEISHU_SYNC_LOOKBACK_HOURS -ErrorAction SilentlyContinue
    Remove-Item Env:FEISHU_AUTO_DOWNLOAD -ErrorAction SilentlyContinue
    Remove-Item Env:FEISHU_LOG_FILE -ErrorAction SilentlyContinue
    $SecretPlainText = $null
    $Credential = $null
}

exit $ExitCode
