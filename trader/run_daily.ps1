# 毎日の作業をまとめて実行する（発注は一切しません）。
#
# 1. GitHub から最新のツールを取ってくる
# 2. 日足・1分足・米国データを取る（マーケットスピード II にログインしている必要があります）
# 3. 銘柄の癖のレポートと、各手法の検証を実行する
# 4. 結果を reports\daily_YYYYMMDD.txt にまとめる
#
# 手動で実行:   powershell -ExecutionPolicy Bypass -File run_daily.ps1
# 毎日自動実行: powershell -ExecutionPolicy Bypass -File run_daily.ps1 -Register   （平日 16:00 に登録）

param([switch]$Register, [switch]$NoUpdate, [switch]$SelfUpdated)

Set-Location $PSScriptRoot
$env:PYTHONIOENCODING = "utf-8"
[Console]::OutputEncoding = [Text.Encoding]::UTF8

if ($Register) {
    $action = New-ScheduledTaskAction -Execute "powershell.exe" `
        -Argument "-ExecutionPolicy Bypass -File `"$PSCommandPath`"" -WorkingDirectory $PSScriptRoot
    $trigger = New-ScheduledTaskTrigger -Weekly -DaysOfWeek Monday, Tuesday, Wednesday, Thursday, Friday -At 16:00
    Register-ScheduledTask -TaskName "trade_daily" -Action $action -Trigger $trigger -Force | Out-Null
    Write-Host "平日 16:00 に自動実行するよう登録しました（タスク名: trade_daily）"
    exit
}

$base = "https://raw.githubusercontent.com/Kiku-Kirito/morning-brief-chrysan1A252232/claude/project-thread-2jm203/trader"
$files = @("rss.py", "loader.py", "config.py", "collect_daily_bars.py", "collect_minute_bars.py",
           "analyze_habits.py", "backtest.py", "screen_universe.py", "fetch_us_data.py", "intraday_lab.py", "market_regime.py", "daily_lab.py", "stock_profile.py", "sanity_check.py", "tape_recorder.py", "run_tape.ps1", "jquants_fetch.py", "stock_lab.py", "ideas_lab.py", "avoid_list.py", "preflight.py", "portfolio_lab.py", "free_data.py", "uptrend_lab.py", "index_bucket.py", "late_entry_lab.py", "wake_alert_lab.py", "exhaust_filter_lab.py", "notify_summary.py", "selloff_etf_lab.py",
           "daily_strategies.py", "disclosure_scorer.py", "paper_trade.py", "run_daily.ps1", "run_morning.ps1")
if (-not $NoUpdate -and -not $SelfUpdated) {
    # まずこのスクリプト自身を最新にして、最新版で最初からやり直す（新しいファイルや手順もその日から反映される）
    try {
        Invoke-WebRequest "$base/run_daily.ps1" -OutFile "run_daily.ps1" -UseBasicParsing
        & powershell.exe -ExecutionPolicy Bypass -File "$PSScriptRoot\run_daily.ps1" -SelfUpdated
        exit
    } catch { Write-Host "更新できず: run_daily.ps1" }
}
if (-not $NoUpdate) {
    foreach ($f in $files) {
        try { Invoke-WebRequest "$base/$f" -OutFile $f -UseBasicParsing } catch { Write-Host "更新できず: $f" }
    }
}

New-Item -ItemType Directory -Force reports | Out-Null
$report = "reports\daily_{0}.txt" -f (Get-Date -Format "yyyyMMdd")
"=== 実行日時 $(Get-Date -Format 'yyyy-MM-dd HH:mm') ===" | Out-File $report -Encoding utf8

# 対象銘柄の候補表（reports\screen.csv）がなければ、前回取った日足で作る。config.py がここから銘柄を足す
if (-not (Test-Path "reports\screen.csv")) {
    Write-Host "▶ 銘柄候補表の作成"
    "`n===== 銘柄候補表の作成 =====" | Out-File $report -Append -Encoding utf8
    python screen_universe.py --cached 2>&1 | Out-String | Out-File $report -Append -Encoding utf8
}
"`n対象銘柄: $(python -c "import config; print(len(config.SYMBOLS), ' '.join(config.SECTORS))")" | Out-File $report -Append -Encoding utf8

# Excel と RSS が使えるかを、時間を区切って確かめる（12/15：ライセンス切れの Excel で取得が 16 時間止まった）。
# 使えなければ、楽天から取る手順は飛ばす（J-Quants の日足で補う手順は動く）
$excelOk = $false
try {
    $p = Start-Process python -ArgumentList "preflight.py excel" -NoNewWindow -PassThru -RedirectStandardOutput "reports\excel_check.txt"
    $null = $p.Handle  # PowerShell 5.1 では、これを読まないと終了コードが空のまま（12/21 に Excel が正常でも手順を飛ばした）
    if ($p.WaitForExit(120000)) {
        $p.WaitForExit(); $p.Refresh()
        if ($null -ne $p.ExitCode) { $excelOk = ($p.ExitCode -eq 0) }
        else { $excelOk = -not (Select-String -Path "reports\excel_check.txt" -Pattern "★" -Quiet) }
    } else { $p.Kill(); "Excel の確認が 2 分で終わらず止めました" | Out-File "reports\excel_check.txt" -Append -Encoding utf8 }
} catch { }
$rssSteps = @("collect_daily_bars.py", "collect_minute_bars.py")
if (-not $excelOk) {
    $msg = "★ Excel と RSS が使えないため、楽天から取る手順（日足・分足）は飛ばします。日足は J-Quants で補います"
    Write-Host $msg
    "`n$msg`n$(Get-Content reports\excel_check.txt -Raw -ErrorAction SilentlyContinue)" | Out-File $report -Append -Encoding utf8
}

$steps = @(
    @("日足の取得", "collect_daily_bars.py"),
    @("選別銘柄（約 200）の直近日足の更新", "collect_daily_bars.py --screen"),
    @("1分足の取得", "collect_minute_bars.py"),
    @("5分足の取得（約50営業日分）", "collect_minute_bars.py 5M"),
    @("15分足の取得（約150営業日分）", "collect_minute_bars.py 15M"),
    @("米国データの取得", "fetch_us_data.py"),
    @("ペーパートレードの答え合わせ（発注なし）", "paper_trade.py settle"),
    @("銘柄の癖", "analyze_habits.py"),
    @("前夜の米国市場からの寄り付き戦略", "daily_strategies.py overnight"),
    @("急落日の反発（12年分・対象銘柄）", "daily_strategies.py panic"),
    @("窓の行き過ぎ（米国の材料から見込める窓とのずれを取る）", "daily_strategies.py surprise"),
    @("寄り付き後レンジブレイク（1分足）", "backtest.py orb"),
    @("VWAP 押し目（1分足）", "backtest.py vwap"),
    @("手法ラボ（ザラ場の 8 手法をまとめてペーパー検証、発注なし）", "intraday_lab.py"),
    @("手法ラボ・5分足（約50営業日分で同じ手法を検証）", "intraday_lab.py --tf 5"),
    @("手法ラボ・15分足（約150営業日分。相場が違う時期でも勝てるか）", "intraday_lab.py --tf 15"),
    @("日足の手法ラボ（20 銘柄・12 年）", "daily_lab.py"),
    @("日足の手法ラボ（約 500 銘柄・1 年）", "daily_lab.py --dir screen"),
    @("集中銘柄のカルテ（8035・6323・5803・9984、reports\profile_コード.md）", "stock_profile.py"),
    @("地合い別の成績（守り・普通・攻めの日で手法の成績がどう違うか）", "market_regime.py backtest"),
    @("J-Quants の直近データ（日足・信用残・空売りの報告）", "jquants_fetch.py recent"),
    @("Excel が使えなかった日の日足を J-Quants で補う（値段の基準が合う銘柄だけ）", "jquants_fetch.py fill"),
    @("付け合わせできなかった過去の日を、日足がそろってから付け合わせる", "paper_trade.py catchup"),
    @("指数を持つ枠（1306 を持ち続けたら、ペーパー）", "index_bucket.py"),
    @("朝起きていなくても回せるか（10:00・12:30 に入る／前の晩に予約、1 分足 2 年。結果が出たら外す）", "late_entry_lab.py"),
    @("全体が売られる日を朝 7 時までに当てられるか（起こす知らせ、10 年。結果が出たら外す）", "wake_alert_lab.py"),
    @("寄り天売りが踏まれる日を避けられるか（米国・TOPIX・寄りの地合い／確かめてから売る、10 年＋1 分足。結果が出たら外す）", "exhaust_filter_lab.py"),
    @("全体が売られた日に指数の ETF を買ったら（1306・1321・1570、10 年。結果が出たら外す）", "selloff_etf_lab.py"),
    @("J-Quants の銘柄ごとの日足を作り直す", "jquants_fetch.py build"),
    @("無料データ（決算予定・大口の空売り。J-Quants をやめたあと用）", "free_data.py all"),
    @("買わない銘柄リスト（スイング枠、次の営業日用）", "avoid_list.py")
)
foreach ($s in $steps) {
    if (-not $excelOk -and ($rssSteps -contains ($s[1] -split " ")[0])) {
        "`n===== $($s[0]) =====`n（Excel が使えないため飛ばしました）" | Out-File $report -Append -Encoding utf8
        continue
    }
    Write-Host "▶ $($s[0])"
    "`n===== $($s[0]) =====" | Out-File $report -Append -Encoding utf8
    $out = Invoke-Expression "python $($s[1]) 2>&1" | Out-String
    $out | Out-File $report -Append -Encoding utf8
}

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
try {
    $sum = (python notify_summary.py $report 2>$null | Out-String).Trim()
    Show-Toast "株の自動処理：夕方の結果" $sum
} catch { }
Write-Host "`n完了しました。結果: $report"
Get-Content $report -Encoding UTF8 | Set-Clipboard
Write-Host "結果はコピー済みです。チャットに Ctrl + V で貼り付けてください。"
