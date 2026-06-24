$ErrorActionPreference = "Stop"

$ProjectDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$VenvPython = Join-Path $ProjectDir ".venv\Scripts\python.exe"

Set-Location $ProjectDir

if (-not (Test-Path $VenvPython)) {
    Write-Host "正在创建 Python 虚拟环境..."
    python -m venv .venv
}

Write-Host "正在安装飞书官方 Python SDK..."
& $VenvPython -m pip install --upgrade pip
& $VenvPython -m pip install -r requirements.txt

Write-Host ""
Write-Host "安装完成。下一步运行："
Write-Host "  .\start.ps1"

