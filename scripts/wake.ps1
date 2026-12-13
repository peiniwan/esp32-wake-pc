# 叫醒那台电脑（Windows / PowerShell 版）
#
#   .\scripts\wake.ps1 -Esp 192.168.1.60 -Token change-me
#   .\scripts\wake.ps1 -Esp 192.168.1.60 -Token change-me -After 60   # 60 秒后再按（自测用）
#
# 注意：唤醒棒要在电脑睡着时有效，靠的是「先拉 USB 总线、再敲键」，所以这里只能
# 调它的 /wake 接口，别自己发 HID 报告 —— 总线挂起时发过去是丢的。

param(
    [Parameter(Mandatory = $true)][string]$Esp,
    [Parameter(Mandatory = $true)][string]$Token,
    [int]$After = 0
)

$ProgressPreference = "SilentlyContinue"
$path = if ($After -gt 0) { "/wakeafter?sec=$After&token=$Token" } else { "/wake?token=$Token" }
try {
    $r = (Invoke-WebRequest -UseBasicParsing -TimeoutSec 10 "http://$Esp$path").Content.Trim()
    Write-Host "唤醒棒：$r" -ForegroundColor Green
} catch {
    Write-Host "连不上唤醒棒 $Esp ：$($_.Exception.Message)" -ForegroundColor Red
    Write-Host "检查：棒子通电了吗、和电脑在同一个 WiFi 吗、token 对不对（/status 不需要 token）" -ForegroundColor DarkGray
    exit 1
}
