# プロジェクト概要 API

`GET /projects/{project_id}/overview` は `project:read` 権限で利用する。要件、タスク、テスト、Issue、Q&A はそれぞれ `requirement:read`、`task:read`、`test_case:read`、`task:read`、`qa:read` に応じて集計し、権限のない領域は `null` を返す。対応行と履歴も同じ権限で除外する。

- `requirements`: 有効な要件数と、現在有効なテスト項目の関連を持つ／持たない要件数。「カバー」は検証の十分性ではなく関連の有無。
- `tasks`: 不具合種別を除く有効タスクの件数、完了、期限超過、ブロック。
- `tests`: 有効な設計から生成済みの現在有効なケースだけの最新状態。過去の実行履歴、削除／無効化された組み合わせのケースは加算しない。実施済みは OK と NG の和。
- `issues`: 不具合種別の有効タスク件数と未解決件数。NG ケースとは別に数える。
- `qa`: 閲覧できるQ&Aの件数。`unresolved` は回答待ちと確認待ちの和、`overdue` は未解決で回答期限が過ぎたもの、`blocks_approval` は未解決で「承認前に解決」が付くもの。ゲスト種別は顧客公開だけを数え、`blocks_approval` は `null`。
- `today`: 期限の判定に使った暦日。引数 `timezone`（初期値 `Asia/Tokyo`）の今日。一覧側の期限超過の絞り込みはサーバーの日付を使うため、サーバーがUTCで動く環境では日本時間0時〜9時に1日ずれることがある。
- `attention_groups`: 止まっていることを種類ごとに返す。1件以上ある種類だけを、次の順で並べる。
  1. `qa_blocks_approval`（ゲスト種別には返さない）
  2. `task_blocked`
  3. `task_overdue`
  4. `test_failed_no_issue`
  5. `qa_overdue`
  6. `issue_open`
  7. `test_failed`（Issue登録済みのNG）
  8. `requirement_uncovered`

  `total` は条件に合う全件数で、上の各指標と一致する。`oldest_due_date` はその全件で一番早い期限。`items` は最大3件で、先の種類にも当たる項目の行は後の種類に含めない（`total` には両方で数えるため、`items` が空になることがある）。行の `owner_name` は、タスクとIssueは担当者、Q&Aは回答待ちなら回答者、確認待ちなら質問者。テストと要件には担当者を持たせない。
- `attention`: 以前の画面との互換のために残す。期限超過、ブロック、Issue未登録NG、NG、未解決Issue、テスト未カバー要件の順に最大10件。期限超過かつブロックのタスク、Issue未登録かつNGのケースは重複しない。
- `activities`: 直近8件。要件変更履歴、タスク変更履歴、テスト設計監査ログ、テスト実行履歴を日時順に統合する。

`GET /projects/{project_id}/activities?page=1&page_size=20` は同じ権限規則で履歴全体をページングする。`has_more` で次ページの有無を判断する。履歴は既存データの読み取り専用投影であり、新たな履歴テーブルやマイグレーションは必要ない。

`GET /projects/{project_id}/qa-items` と `/summary`・`/export` は、絞り込み `blocks_approval` を受け付ける。ゲスト種別が指定しても条件に使わない。
