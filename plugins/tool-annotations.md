# MCPツールのannotation根拠

## 0.1.4 公開後の追加2操作（2027-01-01、公開プラグインの再スキャン未実施）

`update_requirement`、`update_requirement_section` は既存の要件・章の文面を取得版と照合して上書きする。readOnlyHint=false、destructiveHint=true、idempotentHint=true、openWorldHint=false。状態・承認・担当は受け付けない。権限と案件同意に応じた操作数は最大103になる。

## 0.1.4 追加分（2026-12-26、未公開）

公開49操作に設計27操作と作業管理・関連25操作を加える。権限と案件同意に応じて最大101操作を返す。

### 作業管理・関連の追加25操作

対象は同意済み案件内に限る。外部URLへのアクセスや任意宛先への送信は行わず openWorldHint=false。業務上の通知や顧客公開は発生し得る。参照は状態を変えず、書込みは既存の接続単位の再送キー・入力照合・監査を経由するので idempotentHint=true。

- 参照7操作は readOnlyHint=true、destructiveHint=false。`list_todos`、`get_todo`、`list_qa_items`、`get_qa_item`、`list_qa_comments`、`list_qa_links`、`get_task_phase`。所属・可視性を確認し、削除済みは対象外とする。
- 追加専用3操作は readOnlyHint=false、destructiveHint=false。`create_todo`、`add_qa_link`、`link_requirement_to_design` は既存の本文を変更せず新規行・関連を追加する。
- 残り15操作は readOnlyHint=false、destructiveHint=true。`update_todo`、`set_todo_completion`、`promote_todo_to_task` は既存値や完了状態を変更する。`delete_todo`、`delete_qa_item` は利用者確認と版の一致後にごみ箱へ移動する。`remove_qa_link`、`unlink_requirement_from_design` は指定した関連を削除する。
- `create_qa_item`、`update_qa_item`、`create_qa_comment`、`answer_qa_item`、`accept_qa_answer`、`return_qa_answer`、`withdraw_qa_item`、`reopen_qa_item` は質問や判断を変更したり、取り消せない通知・顧客への情報開示を伴ったりする。既定は社内限定。顧客公開は別途確認する。確認フラグはホストが利用者の意思を確認したことを伝えるもので、会話そのものをサーバーで検証するものではない。

### 設計の追加27操作
すべて `openWorldHint=false`。同意済み案件内の設計データだけを扱い、HTMLやAPI定義の宛先に接続しない。
すべて `idempotentHint=true`。参照は業務状態を変更せず、書込みは同じ接続・同じキー・同じ引数での再送時に保存済み結果を返す。別のキーによる再作成まで防ぐものではない。

### 参照9操作（readOnlyHint=true、destructiveHint=false）

- `list_design_collections`、`get_design_collection`、`list_design_screens` はグループ・仕様セット・DBモデルや所属画面を返す。
- `list_design_comments`、`list_screen_diagram_comments`、`list_design_review_requests` は指摘と依頼の状態を返す。
- `get_design_impact`、`get_design_group_removal_impact`、`preview_design_api_merge` は影響や参照元を計算する。統合プレビューは日程案と異なり保存しない。

### 書込み18操作（readOnlyHint=false）

[MCP仕様](https://modelcontextprotocol.io/specification/2025-11-25/schema#toolannotations)と[OpenAI審査](https://developers.openai.com/plugins/deploy/app-review)を参照し、初版を追加するだけの先頭2操作は destructiveHint=false、上書き・削除・取り消せない投稿などを伴う残り16操作はtrueとする。

- `create_design_artifact`、`create_design_collection` は設計やグループ等の初版を永続化する。既存の設計本文は上書きしない。
- `update_design_artifact`、`patch_design_artifacts`、`create_related_design_draft` は全文置換、項目変更・削除、関連元の遷移・利用変更を伴う。
- `save_design_screen_list`、`set_design_memberships`、`update_design_collection`、`save_screen_diagram_route` は一覧、所属、設定、経路を変更する。
- `create_design_comment`、`create_screen_diagram_comment`、`create_design_review_request` は他の参加者が読める指摘・依頼を記録する。投稿を取り消すMCP操作はない。
- `update_design_comment`、`resolve_screen_diagram_comment`、`save_design_impact_decision` は解決状態や影響判断を保存する。
- `decide_design_review_request` は依頼の判断を確定する。承認・差戻しでは対象設計の状態も変わる。レビュー済み・取消では対象の状態を変えない。依頼者による取消とレビュー担当者の判断を区別し、承認時の未確定APIを事前確認する。
- `remove_design_group` は版一致かつ所属・子がない場合だけグループと図の配置・経路を削除する。影響取得後に利用者が確認する。設計自体は削除しない。
- `apply_design_api_merge` は仮APIに統合先を記録し、画面の参照を付け替える。利用要求を保留に戻し契約パス・版を消す。手動対応が残る場合やプレビューのfingerprint不一致時は拒否する。実行前に利用者へ影響を提示する。

根拠は `app/services/` の `mcp_operations.py`、`mcp_design.py`、`design_review_request.py`、`design_workspace.py`、`design_api_merge.py`。利用者確認はホストの手順であり、サーバーが会話内容を検証するものではない。

## 旧版の照合記録（2026-10-12、基本28操作）
定義は `app/services/mcp_catalog.py`、公開値は `McpOperationsService.catalog()` にある。
利用者の現在の権限と接続で許可したProjectにより、表示されるツールはこの28件の一部になる。

## 参照ツール（14件）

`list_projects`、`get_project_context`、`list_requirement_documents`、`list_requirements`、
`get_requirement_target`、`list_requirement_sections`、`list_requirement_comments`、
`list_test_designs`、`get_test_design`、`list_test_design_comments`、`list_tasks`、`get_task`、
`list_task_dependencies`、`list_milestones`。

| annotation | 値 | 根拠 |
| --- | --- | --- |
| `readOnlyHint` | `true` | 許可されたProject内の現在値を参照し、業務データや操作receiptを保存しない。 |
| `destructiveHint` | `false` | 業務データの作成・変更・削除を行わない。 |
| `idempotentHint` | `true` | 同じ参照を繰り返しても業務状態に追加の変更を加えない。他者の更新により返却値は変わり得る。 |
| `openWorldHint` | `false` | Syncnestoの接続・Project権限内の資源だけを対象とし、任意の外部URL・宛先を操作しない。 |

## 業務データを書き込むツール（13件）

`create_requirement_document`、`create_requirement_section`、`create_requirement`、
`comment_requirement`、`create_test_design`、`append_test_design`、`comment_test_design`、
`link_requirement_test_item`、`create_task`、`update_task`、`create_task_dependency`、
`create_milestone`、`apply_task_schedule`。

| annotation | 値 | 根拠 |
| --- | --- | --- |
| `readOnlyHint` | `false` | 要件・設計・コメント・タスク・依存・マイルストーン・日程のいずれかを永続化する。 |
| `destructiveHint` | `true` | 現行実装では正式な業務書込みを保守的に一律分類する。作成系も含み、全件が削除操作という意味ではない。公開審査のtool scanでこの根拠も提示する。 |
| `idempotentHint` | `true` | 接続IDと必須の `idempotency_key` で直列化する。同じキー・同じ入力は保存した結果を再送し、入力を変えたキーの使い回しは拒否する。新しいキーは別操作として扱う。 |
| `openWorldHint` | `false` | 書込みはSyncnesto内の許可Projectに限定し、任意の外部送信先を受け付けない。 |

## 日程プレビュー（1件）

`preview_task_schedule`。

| annotation | 値 | 根拠 |
| --- | --- | --- |
| `readOnlyHint` | `false` | 日程の前後・前提・確認ハッシュを後続の適用に使うreceiptへ保存し、監査も記録する。 |
| `destructiveHint` | `false` | プレビュー作成だけでは既存タスクの開始日・期限を変更しない。日程変更には別の `apply_task_schedule` が必要。 |
| `idempotentHint` | `true` | 業務書込みと同じ再送キーの検証・receiptの再送を使い、同じ案を重複保存しない。 |
| `openWorldHint` | `false` | 許可ProjectのタスクとSyncnesto内の保存済み案だけを対象とする。 |

以前はpreviewを読み取り扱いしていたが、receipt保存という副作用に合わせて `readOnlyHint=false` へ修正した。
日程案の適用期限は15分で、対象のversionが変われば適用を拒否する。
annotationはホスト向けのヒントであり、実行時の権限・version・確認ハッシュの検証を代替しない。

根拠: [OpenAIのMCP審査要件](https://developers.openai.com/plugins/deploy/app-review)、
`app/services/mcp_operations.py`、`app/repositories/mcp.py`、`tests/routers/test_mcp.py`。

## 2026-10-12のOpenAI実ホストとの照合

本人が許可した審査用1 ProjectのOAuth接続後、OpenAI管理画面で28件のScanned definition JSONを取得した。
各description・inputSchema・4 annotationを現行catalogと比較し、28件すべてが一致した。
`preview_task_schedule` は `readOnlyHint=false`、`destructiveHint=false`、
`idempotentHint=true`、`openWorldHint=false` として検出された。
最新scanのFindingsはNo findings。比較結果と画面証跡はGit外の審査準備用ディレクトリに保存した。
この照合はホスト上の8ケースの実行結果や、認証・認可全体の安全性を保証するものではない。

`set_design_implementation_status` は選んだ設計（最大100件）の実装状態を上書きする。readOnlyHint=false、destructiveHint=true、idempotentHint=true、openWorldHint=false。本文・版・レビュー状態は変えず、一件でも対象外なら全件を変更しない。実装済みにすると現在の版を今の実装として記録し、改修予定を消す。

`withdraw_design_revision` は確認した版の改修案をすべて取りやめ、今の実装と同じ内容を新しい版として保存する。readOnlyHint=false、destructiveHint=true、idempotentHint=true、openWorldHint=false。途中の版は残る。`get_design_changes` は今の実装と現在の設計の違いを返す読取りで、readOnlyHint=true、destructiveHint=false、idempotentHint=true、openWorldHint=false。権限と案件同意に応じた操作数は最大106になる。
