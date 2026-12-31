# 朝 8:30 の処理：前夜の米国データを取り、今日のペーパートレードのシグナルを出す（発注は一切しません）。
# マーケットスピード II は不要です（前日 16:00 に取った日足を使います）。
#
# 手動で実行:   powershell -ExecutionPolicy Bypass -File run_morning.ps1
# 毎朝自動実行: powershell -ExecutionPolicy Bypass -File run_morning.ps1 -Register   （平日 8:30 に登録）

param([switch]$Register)

Set-Location $PSScriptRoot
$env:PYTHONIOENCODING = "utf-8"
[Console]::OutputEncoding = [Text.Encoding]::UTF8

if ($Register) {
    $action = New-ScheduledTaskAction -Execute "powershell.exe" `
        -Argument "-ExecutionPolicy Bypass -File `"$PSCommandPath`"" -WorkingDirectory $PSScriptRoot
    $trigger = New-ScheduledTaskTrigger -Weekly -DaysOfWeek Monday, Tuesday, Wednesday, Thursday, Friday -At 08:30
    Register-ScheduledTask -TaskName "trade_morning" -Action $action -Trigger $trigger -Force | Out-Null
    Write-Host "平日 8:30 に自動実行するよう登録しました（タスク名: trade_morning）"
    exit
}

$base = "https://raw.githubusercontent.com/Kiku-Kirito/morning-brief-chrysan1A252232/claude/project-thread-2jm203/trader"
foreach ($f in @("paper_trade.py", "daily_strategies.py", "fetch_us_data.py", "config.py", "loader.py", "rss.py", "market_regime.py", "jquants_fetch.py", "avoid_list.py", "preflight.py", "tape_recorder.py", "stock_profile.py", "market_open.py")) {
    try { Invoke-WebRequest "$base/$f" -OutFile $f -UseBasicParsing } catch { Write-Host "更新できず: $f" }
}

New-Item -ItemType Directory -Force reports | Out-Null
python market_open.py | Out-Null
if ($LASTEXITCODE -eq 7) {
    # 休場日（年末年始・祝日）は、前の日の付け合わせだけして、シグナルや寄りの点検は出さない
    python paper_trade.py catchup 2>&1 | Out-File ("reports\signals_{0}.txt" -f (Get-Date -Format "yyyyMMdd")) -Encoding utf8
    exit
}
$report = "reports\signals_{0}.txt" -f (Get-Date -Format "yyyyMMdd")
$out = (python fetch_us_data.py 2>&1 | Out-String) + (python jquants_fetch.py fill 2>&1 | Out-String) + (python paper_trade.py catchup 2>&1 | Out-String) + (python preflight.py 2>&1 | Out-String) + (python market_regime.py today 2>&1 | Out-String) + "`n" + (python paper_trade.py signals 2>&1 | Out-String)
$out | Out-File $report -Encoding utf8
Write-Host $out
