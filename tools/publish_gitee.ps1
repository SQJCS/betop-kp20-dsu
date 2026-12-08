# 把某个 tag 的 GitHub Release 附件同步到 Gitee 发行版
# 用法：双击 发布到Gitee.bat，或在仓库根目录执行：
#   powershell -NoProfile -ExecutionPolicy Bypass -File tools\publish_gitee.ps1 -Tag v0.8.0
param(
    [string]$Tag = "",
    [string]$Token = $env:GITEE_TOKEN
)

$ErrorActionPreference = 'Stop'
$repo = 'SQJCS/betop-kp20-dsu'

if (-not $Tag) {
    $Tag = (git describe --tags --abbrev=0 2>$null)
}
if (-not $Tag) {
    $Tag = Read-Host "请输入要发布的 tag（例如 v0.8.0）"
}

if (-not $Token) {
    $tf = Join-Path $env:LOCALAPPDATA 'SwitchBridge\gitee_token.txt'
    if (Test-Path $tf) {
        $Token = (Get-Content $tf -Raw).Trim()
    }
}
if (-not $Token) {
    $tf = Join-Path $PSScriptRoot '..\.gitee_token'
    if (Test-Path $tf) {
        $Token = (Get-Content $tf -Raw).Trim()
    }
}
if (-not $Token) {
    $Token = Read-Host "请输入 Gitee 私人令牌"
}

$zip = Join-Path $PSScriptRoot '..\dist\SwitchBridge-win64.zip'
if (-not (Test-Path $zip)) {
    $url = "https://github.com/$repo/releases/download/$Tag/SwitchBridge-win64.zip"
    $zip = Join-Path $env:TEMP "SwitchBridge-$Tag.zip"
    Write-Host "本地没有构建包，从 GitHub 下载：$url"
    Invoke-WebRequest -Uri $url -OutFile $zip -UseBasicParsing
}

$api = "https://gitee.com/api/v5/repos/$repo"
$payload = @{
    access_token = $Token
    tag_name = $Tag
    name = "SwitchBridge $Tag"
    body = "由 GitHub Actions 构建，本地脚本同步到 Gitee。"
    prerelease = $Tag.Contains('-')
    target_commitish = 'main'
} | ConvertTo-Json -Compress

try {
    $rel = Invoke-RestMethod -Method Post -Uri "$api/releases" `
        -ContentType 'application/json; charset=utf-8' `
        -Body ([Text.Encoding]::UTF8.GetBytes($payload)) -TimeoutSec 60
    Write-Host "Gitee 发行版已创建：id=$($rel.id)"
} catch {
    Write-Host "创建失败，复用已有发行版：$($_.Exception.Message)"
    $rel = Invoke-RestMethod -Uri "$api/releases/tags/$Tag`?access_token=$Token" -TimeoutSec 60
}
if (-not $rel.id) { throw "Gitee 发行版不可用" }

$out = curl.exe -sS --max-time 600 -X POST "$api/releases/$($rel.id)/attach_files" `
    --form-string "access_token=$Token" -F "file=@$zip"
Write-Host $out
Write-Host "完成：https://gitee.com/$repo/releases/tag/$Tag"
