# 場中（8:55〜15:35）に、集中銘柄の板と歩み値を記録する（読み取り専用。発注は一切しません）。
# マーケットスピード II にログインし、RSS を「接続中」にしておく必要があります。
#
# 手動で実行:   powershell -ExecutionPolicy Bypass -File run_tape.ps1
# 毎日自動実行: powershell -ExecutionPolicy Bypass -File run_tape.ps1 -Register   （平日 8:50 に登録。スリープからも起こす）

param([switch]$Register)

Set-Location $PSScriptRoot
$env:PYTHONIOENCODING = "utf-8"
[Console]::OutputEncoding = [Text.Encoding]::UTF8

if ($Register) {
    $action = New-ScheduledTaskAction -Execute "powershell.exe" `
        -Argument "-ExecutionPolicy Bypass -File `"$PSCommandPath`"" -WorkingDirectory $PSScriptRoot
    $trigger = New-ScheduledTaskTrigger -Weekly -DaysOfWeek Monday, Tuesday, Wednesday, Thursday, Friday -At 08:50
    $settings = New-ScheduledTaskSettingsSet -WakeToRun -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
        -ExecutionTimeLimit (New-TimeSpan -Hours 7)
    Register-ScheduledTask -TaskName "trade_tape" -Action $action -Trigger $trigger -Settings $settings -Force | Out-Null
    Write-Host "平日 8:50 に自動実行するよう登録しました（タスク名: trade_tape）"
    exit
}

$base = "https://raw.githubusercontent.com/Kiku-Kirito/morning-brief-chrysan1A252232/claude/project-thread-2jm203/trader"
foreach ($f in @("tape_recorder.py", "stock_profile.py", "rss.py", "loader.py", "daily_strategies.py", "preflight.py", "market_open.py", "paper_trade.py", "config.py", "avoid_list.py", "jquants_fetch.py")) {
    try { Invoke-WebRequest "$base/$f" -OutFile $f -UseBasicParsing } catch { Write-Host "更新できず: $f" }
}
New-Item -ItemType Directory -Force reports | Out-Null
python market_open.py | Out-Null
if ($LASTEXITCODE -eq 7) { Write-Host "今日は休場日なので記録しません"; exit }
python -u preflight.py tape 2>&1 | Out-File ("reports\preflight_tape_log_{0}.txt" -f (Get-Date -Format "yyyyMMdd")) -Encoding utf8
function Show-Toast([string]$title, [string]$body) {
    # Windows の画面右下の通知（外には何も送らない）。失敗しても処理は止めない
    try {
        [Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] | Out-Null
        [Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType = WindowsRuntime] | Out-Null
        $t = [Security.SecurityElement]::Escape($title)
        $b = (($body -split "`r?`n") | ForEach-Object { "<text>$([Security.SecurityElement]::Escape($_))</text>" }) -join ""
        $xml = New-Object Windows.Data.Xml.Dom.XmlDocument
        $xml.LoadXml("<toast scenario='reminder'><visual><binding template='ToastGeneric'><text>$t</text>$b</binding></visual><actions><action content='閉じる' arguments='dismiss' activationType='system'/></actions></toast>")
        $app = '{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\WindowsPowerShell\v1.0\powershell.exe'
        [Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier($app).Show([Windows.UI.Notifications.ToastNotification]::new($xml))
    } catch { Write-Host "通知を出せませんでした: $_" }
}
$log = "reports\tape_{0}.txt" -f (Get-Date -Format "yyyyMMdd")
# 9:05 を過ぎても楽天につながっていなければ、ログインを促す通知を 1 回だけ出す（記録は別の窓で続く）
Start-Job -ArgumentList $PSScriptRoot, $log -ScriptBlock {
    param($dir, $log)
    Set-Location $dir
    $until = (Get-Date).Date.AddHours(9).AddMinutes(5)
    if ((Get-Date) -lt $until) { Start-Sleep -Seconds ([int]($until - (Get-Date)).TotalSeconds) }
    $txt = Get-Content $log -Raw -Encoding UTF8 -ErrorAction SilentlyContinue
    $ok = $txt -and ($txt -match "値段が届いています|つながりました")
    if (-not $ok -and (Get-Date).TimeOfDay -lt [TimeSpan]"15:00:00") {
        try {
            [Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] | Out-Null
            [Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType = WindowsRuntime] | Out-Null
            $xml = New-Object Windows.Data.Xml.Dom.XmlDocument
            $xml.LoadXml("<toast scenario='reminder'><visual><binding template='ToastGeneric'><text>株の自動処理：楽天につながっていません</text><text>マーケットスピード II に PIN でログインしてください（板と歩み値の記録のため）</text></binding></visual><actions><action content='閉じる' arguments='dismiss' activationType='system'/></actions></toast>")
            $app = '{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\WindowsPowerShell\v1.0\powershell.exe'
            [Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier($app).Show([Windows.UI.Notifications.ToastNotification]::new($xml))
        } catch { }
    }
} | Out-Null
python -u tape_recorder.py 2>&1 | Out-File $log -Encoding utf8
# Excel が確認の窓で固まり、見張り役が止めた（終了コード 3）ときは、1 分待ってやり直す（場が終わるまで）
while ($LASTEXITCODE -eq 3 -and (Get-Date).TimeOfDay -lt [TimeSpan]"15:25:00") {
    Start-Sleep -Seconds 60
    python -u tape_recorder.py 2>&1 | Out-File $log -Encoding utf8 -Append
}
