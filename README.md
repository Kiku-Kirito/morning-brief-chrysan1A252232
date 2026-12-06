# 朝ブリーフ

毎朝のブリーフを読むための個人用 Web アプリ（PWA）です。ビルド不要の静的サイトで、GitHub Pages で公開します。

- `index.html` / `style.css` / `app.js` … アプリ本体
- `tasks.js` … タスク管理。タスクは端末の中に保存します。同期を設定した場合は、利用者自身の private リポジトリにある `tasks.json` と同期します。このリポジトリにはタスクを書きません。
- `sw.js` … オフラインでも直近に読んだブリーフを開けるようにする Service Worker
- `briefs/index.json` … ブリーフの一覧（新しい順）
- `briefs/YYYY-MM-DD.json` … 1日分のブリーフ（形式は既存のファイルを参照）

ブリーフのデータは、毎朝 Claude の定期実行が `briefs/` に追加してコミットします。
