# ガントの案件内API

既存の `GET /projects/{project_id}/gantt`、タスク更新、工程、見積、マイルストーン、MCPは従来の入出力を使う。下記は `/projects/{project_id}/gantt` 配下に追加した操作。既存のテナント選択、案件権限、Cookie、BFF、CSRFを利用する。

| 操作 | 用途と条件 |
| --- | --- |
| `GET /events?start=YYYY-MM-DD&end=YYYY-MM-DD` | 案件内の定例・会議・休暇・非稼働日を取得。期間は両端を含む。 |
| `POST /events`、`PUT /events/{event_id}`、`DELETE /events/{event_id}?version=...` | 種別・件名・暦日を保存。更新・削除は版を照合。 |
| `GET /assumptions`、`POST /assumptions`、`PUT /assumptions/{assumption_id}`、`DELETE /assumptions/{assumption_id}?version=...` | 前提を表示・更新する。影響先は同じ案件の有効なTask ID。出典は同じ案件の閲覧可能なタスク、要件または案件文書。閲覧権限を失った出典のIDは返さない。 |
| `POST /planning-preview` → `PATCH /planning` | 最大100行の担当・開始・終了・工数を同じトランザクションで更新する。 |
| `POST /export` | サーバー確定データから社内向け.xlsxを返す。社外向けは403。 |

カレンダー、前提、Excelは社内ユーザー向け。読み取りには `task:read`、予定・前提の書き込みには `task:update` が必要。ガントからの一括編集には既存タスク更新と同じ `task:update` が必要。

一括編集中の `rows` はタスクID・版と変更対象。省略された値を保持し、`null` は明示解除、`0` は0分として扱う。まずプレビューで日付と担当、版を検証する。返却された `expires_at` と `confirmation_hash` を、確認済みの同じ `rows` とともに `preview` へ送る。有効期限は15分。確認情報は案件・利用者・デモ領域・内容に結び付ける。競合は `current.task_ids` のタスクを確認する。結果不明の際は各タスクの版と現在値を照合する。予定の確定で実績や依存先の日程を動かさない。

Excelの入力は `audience`（`internal` または `external`）、`scope`（`visible` または `all`）、期間の `start` と `end`、表示対象の `task_ids`。期間は1〜366日。ブックはガント、WBS、前提・依存、祝日の4シート。ガントの予定日は両端を含めて静的に着色する。業務入力は型付きの値または文字列として格納する。
