param(
    [string]$CredentialFile = ""
)

$ErrorActionPreference = "Stop"
$ProjectDir = Split-Path -Parent $MyInvocation.MyCommand.Path
. (Join-Path $ProjectDir "credentials.ps1")

Save-FeishuAppCredential -Path $CredentialFile | Out-Null
