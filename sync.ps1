param(
    [string]$ChatId = "",
    [int]$Days = 7,
    [switch]$AllHistory,
    [switch]$NoDownload,
    [switch]$ListChats,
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
    Set-Location $ProjectDir

    $ArchiveArgs = @("archive.py")
    if ($ChatId) {
        $ArchiveArgs += @("--chat-id", $ChatId)
    }
    if ($AllHistory) {
        $ArchiveArgs += "--all-history"
    }
    else {
        $ArchiveArgs += @("--days", $Days)
    }
    if ($NoDownload) {
        $ArchiveArgs += "--no-download"
    }
    if ($ListChats) {
        $ArchiveArgs += "--list-chats"
    }

    & $VenvPython @ArchiveArgs
    if ($LASTEXITCODE -ne 0) {
        throw "同步工具执行失败，退出码：$LASTEXITCODE"
    }
}
finally {
    Remove-Item Env:FEISHU_APP_SECRET -ErrorAction SilentlyContinue
    Remove-Item Env:FEISHU_APP_ID -ErrorAction SilentlyContinue
    $SecretPlainText = $null
    $Credential = $null
}
