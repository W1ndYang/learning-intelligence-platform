function Get-FeishuCredentialFile {
    param(
        [string]$Path = ""
    )

    if ($Path) {
        return [System.IO.Path]::GetFullPath($Path)
    }

    $AppData = [Environment]::GetFolderPath("ApplicationData")
    if (-not $AppData) {
        throw "无法确定当前 Windows 用户的 AppData 目录。"
    }
    return Join-Path $AppData "FeishuChatCollector\credentials.xml"
}

function Protect-FeishuCredentialFile {
    param(
        [Parameter(Mandatory = $true)]
        [string]$Path
    )

    try {
        $CurrentSid = [System.Security.Principal.WindowsIdentity]::GetCurrent().User
        $Acl = New-Object System.Security.AccessControl.FileSecurity
        $Acl.SetOwner($CurrentSid)
        $Acl.SetAccessRuleProtection($true, $false)

        $Rule = New-Object System.Security.AccessControl.FileSystemAccessRule(
            $CurrentSid,
            [System.Security.AccessControl.FileSystemRights]::FullControl,
            [System.Security.AccessControl.AccessControlType]::Allow
        )
        [void]$Acl.AddAccessRule($Rule)
        [System.IO.File]::SetAccessControl($Path, $Acl)
    }
    catch {
        Write-Warning "无法收紧凭证文件 ACL，但 App Secret 仍受 Windows DPAPI 加密保护：$($_.Exception.Message)"
    }
}

function Save-FeishuAppCredential {
    param(
        [string]$Path = "",
        [string]$AppId = "",
        [Security.SecureString]$SecureSecret
    )

    if ($env:OS -ne "Windows_NT") {
        throw "DPAPI 凭证保存仅支持 Windows。"
    }

    if (-not $AppId) {
        $AppId = (Read-Host "请输入飞书 App ID").Trim()
    }
    if (-not $AppId) {
        throw "App ID 不能为空。"
    }

    if ($null -eq $SecureSecret) {
        $SecureSecret = Read-Host "请输入飞书 App Secret（输入内容不会显示）" -AsSecureString
    }
    if ($SecureSecret.Length -eq 0) {
        throw "App Secret 不能为空。"
    }

    $CredentialFile = Get-FeishuCredentialFile -Path $Path
    $CredentialDir = Split-Path -Parent $CredentialFile
    New-Item -ItemType Directory -Path $CredentialDir -Force | Out-Null

    $Credential = New-Object System.Management.Automation.PSCredential(
        $AppId,
        $SecureSecret
    )
    $Credential | Export-Clixml -LiteralPath $CredentialFile -Force
    Protect-FeishuCredentialFile -Path $CredentialFile

    Write-Host "凭证已使用 Windows DPAPI 加密保存："
    Write-Host "  $CredentialFile"
    Write-Host "该文件只能由当前 Windows 用户在这台电脑上解密。"
    return $CredentialFile
}

function Get-FeishuAppCredential {
    param(
        [string]$Path = "",
        [switch]$ForcePrompt
    )

    $CredentialFile = Get-FeishuCredentialFile -Path $Path
    if (-not $ForcePrompt -and (Test-Path -LiteralPath $CredentialFile -PathType Leaf)) {
        try {
            $Credential = Import-Clixml -LiteralPath $CredentialFile
            if ($Credential -isnot [System.Management.Automation.PSCredential]) {
                throw "文件内容不是 PSCredential。"
            }
            if (-not $Credential.UserName -or $Credential.Password.Length -eq 0) {
                throw "凭证内容不完整。"
            }
            Write-Host "已读取 Windows DPAPI 加密凭证：$CredentialFile"
            return $Credential
        }
        catch {
            throw "无法解密凭证文件。它可能来自其他电脑或 Windows 用户。请运行 .\save-credentials.ps1 重新保存。原始错误：$($_.Exception.Message)"
        }
    }

    if (-not $ForcePrompt) {
        Write-Host "未找到已保存凭证，将临时读取。若要免输入，请先运行 .\save-credentials.ps1"
    }
    $AppId = (Read-Host "请输入飞书 App ID").Trim()
    $SecureSecret = Read-Host "请输入飞书 App Secret（输入内容不会显示）" -AsSecureString
    if (-not $AppId -or $SecureSecret.Length -eq 0) {
        throw "App ID 和 App Secret 不能为空。"
    }
    return New-Object System.Management.Automation.PSCredential(
        $AppId,
        $SecureSecret
    )
}

function Remove-FeishuAppCredential {
    param(
        [string]$Path = ""
    )

    $CredentialFile = Get-FeishuCredentialFile -Path $Path
    if (Test-Path -LiteralPath $CredentialFile -PathType Leaf) {
        Remove-Item -LiteralPath $CredentialFile -Force
        Write-Host "已删除凭证文件：$CredentialFile"
    }
    else {
        Write-Host "未找到凭证文件：$CredentialFile"
    }
}
