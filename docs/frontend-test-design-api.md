# テスト設計・テストケースAPI

## 方針と既存機能との整合

テスト設計書はプロジェクト配下のリソースとして扱う。既存のCookie認証、サーバーセッション、CSRF、`require_project_permission`、業務例外、監査ログを利用する。既存の要件・タスクAPI契約は変更しない。

Routerは認可と入出力、Serviceは所属・参照整合性・排他制御とトランザクション、RepositoryはSQLAlchemyでの読み書きを担当する。ケースのスナップショット生成・影響判定は`services/test_design_cases.py`に分離している。

## データモデル

| エンティティ | テーブル | 責務・関連 |
| --- | --- | --- |
| TestDesign | test_designs | プロジェクト、名前、説明、version、作成者・更新者・日時 |
| PatternTable | test_pattern_tables | 用途ごとの独立した表。名称・表示順 |
| TestItem | test_items | 項目ID表示コード、観点、内容、前提、データ、手順、期待結果、備考、任意列値 |
| Factor | test_factors | 設計書内の因子 |
| FactorLevel | test_factor_levels | 1つの因子に属する水準 |
| TestPattern | test_patterns | 再利用可能な組み合わせ、表示コード、説明、備考、有効・無効 |
| TestPatternValue | test_pattern_values | パターン×因子ごとの水準。nullは対象外 |
| ExpectedValue | test_expected_values | 因子とは独立した期待値候補 |
| TestPatternExpectedValue | test_pattern_expected_values | パターンごとに選択した期待値。パターン単位で一意 |
| TestItemPattern | test_item_patterns | 項目×パターンの多対多関連。組み合わせは一意 |
| TestCase | test_cases | 紐付けから生成した独立ケース、生成時内容、個別結果、version |
| TestDesignColumn | test_design_columns | 任意列のキー・名称・表示順 |
| TestDesignLayout | test_design_layouts | セル書式・列幅・行高。業務データとは別保存 |

子エンティティはクライアント生成のUUIDを安定IDとして持ち、`position`で並べる。行・列の移動や追加で、内容と書式の対応が変わらない。項目・因子・水準・パターン・紐付けの参照は、設計書IDを含む複合外部キーと入力グラフ検証で保護する。

任意列キーは`custom_`で始まる。値は`TestItem.custom_values`に保持し、未定義のキーを拒否する。固定項目の列は削除しない。パターンと因子の組み合わせは一意で、指定水準はその因子に属する必要がある。

## APIと権限

共通プレフィックス: `/projects/{project_id}/test-designs`

| Method | Path | 権限 | 内容 |
| --- | --- | --- | --- |
| GET | 共通プレフィックス | test_plan:read | 設計書一覧 |
| POST | 共通プレフィックス | test_plan:create | 名前・説明から空の設計書を作成 |
| GET | /{design_id} | test_plan:read | 構造化設計全体を取得 |
| PUT | /{design_id} | test_plan:update | version付きで設計全体を原子的に保存 |
| DELETE | /{design_id}?version=N | test_plan:delete | 設計書を論理削除し、履歴を保持 |
| GET | /{design_id}/cases | test_case:read | ケース一覧・変更影響 |
| POST | /{design_id}/cases/generate | test_case:create | 有効な紐付けから未生成ケースを追加 |
| PATCH | /{design_id}/cases/{case_id} | test_case:execute | 実行結果・備考を更新 |
| POST | /{design_id}/cases/{case_id}/refresh | test_case:update | 最新設計内容を明示的に取り込む |

既存RBACの通り、memberは設計編集とケース実行が可能だが、ケース生成・設計内容の取り込みはmanager以上。viewerは閲覧のみ。設計書削除はproject_adminまたはsystem_admin。

## 保存契約

用途別管理では`pattern_tables: [{id, name, position}]`を追加した。項目は任意の`pattern_table_id`、因子・組み合わせ（TestPattern）・期待値は`table_id`を保持する。同一設計書内のみ参照でき、別表の因子や期待値を組み合わせに選ぶと422。同じ因子名・組み合わせコードは別表で再利用可能。表を使う新形式では`links`を空配列にする。

ケース生成は、表なし項目を1件、表あり項目を有効な組み合わせ数だけ展開する。空の表は0件。設計全体の展開上限は20,000件。ケースのsource_keyは項目UUID、または項目UUID:組み合わせUUIDで、再生成時の重複を防止する。source.patternは単独ケースではnull。表を利用する場合はsource.pattern_tableに表のスナップショットを追加する。表の解除や組み合わせの削除でも過去のケース・実行結果を保持する。

`8d9e0f1a2b3c_pattern_tables.py`は旧データを設計書ごとの「既存パターン表」に移し、旧紐付けがある項目に設定する。旧ケースID・結果を保持し、既存組み合わせとの対応をsource_keyへ移行する。旧形式のAPIデータは表を持たない場合のみ互換処理する。

マトリクス対応で`expected_values: [{id, name, position}]`と`expected_selections: [{id, pattern_id, expected_value_id, position}]`を追加。省略時は空配列として扱うため、全体保存時は取得した配列も必ず送信する。各配列は10,000件まで。同一設計書の参照のみ許可する。期待値の名称変更・選択変更はケースの変更検知対象となる。ケースの`source.expected_value`に生成時の期待値を保存し、既存の実行結果は上書きしない。

追加migrationは`7c8d9e0f1a2b_add_pattern_expected_values.py`。従来の項目・パターン・ケースは保持する。

作成リクエスト例:

```json
{ "name": "ログイン設計", "description": "ユーザー種別と入力値を確認" }
```

PUTは`name`、`description`、`version`、`items`、`factors`、`levels`、`patterns`、`values`、`links`、`columns`、`layout`を受け取る。配列から除いた項目・パターン表・因子・水準・組み合わせ・期待値は論理削除対象となるため、部分配列を送ってはいけない。既存UUIDを維持して保存すれば行挿入・再採番・並べ替えでも関連、コメント、ケースを保持する。GETレスポンスの`id`、`project_id`、`updated_at`は更新本文から除く。

`layout`の構造例:

```json
{
  "cells": {
    "items:項目UUID:content": {
      "bold": true, "align": "left", "background": "#ffff00", "color": "#000000"
    }
  },
  "widths": { "items:content": 280 },
  "heights": { "items:項目UUID": 72 }
}
```

保存は設計書行をロックした後にversionを検証し、全体を一つのトランザクションで処理する。成功時はversionを1増やす。競合は`409 VERSION_CONFLICT`で最新の設計全体を`current`に返す。別設計のUUID再利用などDB制約違反はロールバックし`409 DUPLICATE_RESOURCE`、グラフ不整合は422を返す。

既存の紐付けUUIDの参照先を変更することはできない。紐付け先変更は旧関連を除いて新しいUUIDの関連を追加する。生成済みケースの意味を後からすり替えないためのルールである。

## ケースと変更影響

`TestItem`には`target_feature`（対象画面・機能）と`is_spacer`（明示的な区切り行）を追加した。区切り行は独立IDとpositionを持ち、保存・再表示で位置を維持する。内部codeは保持するが項目数・ケース数に含めず、ケースを生成しない。migrationは`0f1a2b3c4d5e`。

設計書PUTのトランザクション内でケースを同期する。新しい組み合わせ・単独項目にはケースを追加し、既存ケースのsourceは最新の設計に更新する。`source_hash`と`acknowledged_source`は実行者が変更を確認するまで以前の基準を保持し、`stale`で影響を示す。`acknowledged_source`は最後に確認済みとなった設計内容で、APIは変更前後の比較に利用できる。状態・実行結果・備考は変えない。消えた生成元のケースは削除せず`active=false`とする。旧`/cases/generate`は互換APIとして残るが画面からは呼ばない。`refresh`は実行者が設計変更を確認した際に影響表示の基準と`acknowledged_source`を更新する。設計の更新でsourceが変わるとケースversionも増える。

`acknowledged_source`追加前にすでに影響ありとなっていたケースは旧値を復元できず、nullを返す。影響がなかった既存ケースは、次の設計変更直前に旧内容を記録する。表示用項目番号だけが変わった場合は、影響を発生させず確認済み内容の番号も更新する。

設計一覧の`item_count`は項目数、`expanded_case_count`は有効な組み合わせを展開した生成予定ケース数。過去のケース履歴は件数に含めない。表なしは1件、表ありは有効な組み合わせ数（空の表は0件）として集計する。

`expected_selections`は同一組み合わせに複数の期待値を設定可能。同一(pattern_id, expected_value_id)の重複は禁止。ケースsourceは単一期待値では従来の`expected_value`、複数では`expected_values`配列を返す。表示側は両方に対応する。選択順のみの変更でstaleにしない。

ケース状態は`not_run` / `in_progress`（実施中） / `passed` / `failed` / `blocked` / `not_applicable`（対象外）。更新APIは実行結果・備考も受け取るため、一覧で状態だけを変更するときも既存の`actual_result`と`notes`を送信する。ケース更新時に認証ユーザーを`executed_by`、更新時刻を`executed_at`へ自動記録する。既存ケースは両方nullで、対象外も同じ記録方式を使う。各ケース更新は`TestExecution`を新規作成し、その時点の状態、実際の結果、備考、実行者、実行日時を保持する。Evidenceはその実行UUIDに属する独立データであり、source内の設計スナップショットに格納しない。

互換用の生成リクエストは`{"version": 設計書version}`。同じ紐付けから何度生成してもケースは重複しない。無効パターンは対象外。項目内容・選択水準の名前・説明・任意列情報を`source`へ保存する。通常の画面操作では設計保存時に自動同期する。

ケース一覧は次を返す。

- `active`: 生成元の関連が存在し、パターンが有効か。
- `stale`: 生成元が削除・無効、または現在の設計内容がスナップショットと異なるか。
- `source`: 最新の設計保存時点の内容。生成元を削除した場合は最後の内容。
- `acknowledged_source`: 影響ありで生成元が有効なケースに限り、最後に確認済みとなった設計内容を返す。影響のないケースと、旧値を復元できない既存ケースではnull。通常のケース一覧でスナップショットを重複転送しない。
- `status`: `not_run` / `in_progress` / `passed` / `failed` / `blocked` / `not_applicable`。
- `actual_result`、`notes`: ケースごとの実行記録。
- `executed_by`、`executed_by_name`、`executed_at`: 最後に結果を保存した認証ユーザーと日時。設計変更確認の`refresh`では更新しない。
- ケースと実行履歴の `executed_by_avatar_url` には、実行者が現在設定している画像の署名付きURLが入る。実行者なし・画像未設定・既定画像の場合は `null`。デモでは専用ストレージの短期URLを返す。

書式・表示順だけの変更ではstaleにならない。項目・関連・パターンを削除しても、ケースのスナップショットと実行結果は残る。関連削除時の`item_pattern_id`はnullとなる。項目や設計書を削除しても関連、コメント、ケース、実行履歴、証跡メタデータを保持し、有効な一覧とカバレッジからは除く。

実行結果の更新と設計変更確認にはケース自身のversionを指定する。古いversionは409。`refresh`は実行結果を保持して影響表示の基準を更新する。削除・無効な生成元は確認済みにできない。

## 要件追跡・設計コメント・実行証跡

解決と再開の前後は操作記録の `previous_resolved` と `next_resolved` を参照する。記録がない時は操作名から直前の状態を推測しない。

「すべて」の時系列には `GET /projects/{project_id}/test-designs/{design_id}/comment-activity?comment_ids=12&comment_ids=15` を使う。閲覧には `test_plan:read` が必要。表示中の変更があるコメントのIDを1〜50件指定し、同じIDの重複はまとめる。範囲外は422、他の設計書のIDや存在しないIDが混ざると全体が404になる。

投稿と返信は従来のコメント一覧から表示する。このAPIは投稿後の操作だけを日時・操作IDの降順で返す。`current_comment_version` は取得時のコメントの版で、設計書の版や操作時点の版を表さない。未削除コメントの本文編集で前後が両方とも160文字以内の場合のみ `previous_body` と `next_body` を返す。長文や削除済みコメントの本文、メンション、画像は一覧に含めない。個別コメントの履歴取得と書き込みの契約は従来どおり。

要件と項目は`RequirementTestItem`で多対多に結び付ける。要件IDは既存の整数主キー、項目IDは安定UUIDを利用し、表示用項目番号は関連キーにしない。要件から項目への取得は`GET /projects/{project_id}/requirements/{requirement_id}/test-items`、設計書から要件への取得は`GET /projects/{project_id}/test-designs/{design_id}/requirement-links`。追加・解除は後者の`POST {requirement_id, item_id}`および`DELETE /{link_id}`。要件一覧の関連件数は`GET /projects/{project_id}/requirement-test-coverage?document_id=N`で取得する。`has_tests`は有効なテスト項目が1件以上関連することだけを示し、要件の検証完了を意味しない。削除済み項目の関連は履歴として取得できるが件数には含めない。

設計コメントは`/projects/{project_id}/test-designs/{design_id}/comments`で一覧・投稿し、`/{comment_id}`で更新・論理削除、`/{comment_id}/changes`で変更履歴を取得する。削除済みコメントの履歴は操作と日時だけを残し、本文は「削除されたコメント」、メンションは空で返す。対象は`target_type`、`target_id`（設計書以外はUUID）、`field`で指定する。項目フィールドやパターン表、因子、水準、組み合わせ、期待値にアンカーできる。マトリクス選択セルは組み合わせUUIDと`level:<factor UUID>`または`expected:<expected value UUID>`で特定する。返信は`parent_comment_id`、更新・削除は`version`を指定する。レスポンスの`target_status`は`current` / `changed` / `missing`で、変更・削除後も投稿時`target_snapshot`と履歴を保持する。コメント解決、設計レビュー、ケースの設計変更確認、実行結果は別の状態である。

コメント閲覧・履歴には`test_plan:read`、投稿・返信・編集・削除・解決には`test_plan:comment`を要求する。後者はsystem_admin、project_admin、manager、memberに付与し、viewerには付与しない。本文編集・削除は投稿者本人またはシステム管理者に限る。要件関連の追加・解除は`requirement:link`、要件側の関連閲覧は`requirement:read`、設計書側の関連閲覧は`test_plan:read`。実行証跡の閲覧・ダウンロードは`test_case:read`、登録・削除は`test_case:execute`。

結果保存で作成した実行履歴は`GET /projects/{project_id}/test-designs/{design_id}/cases/{case_id}/executions`で新しい順に取得する。実行ごとの証跡は`/executions/{execution_id}/evidence`で一覧・multipartアップロードし、`/{evidence_id}/download`から短期の署名付きURLを取得、`DELETE /{evidence_id}`で論理削除する。許可形式はPNG、JPEG、WebP、PDF、UTF-8テキスト、JSON、ZIP。1ファイル20MB・1実行20件まで。ファイル本体は非公開S3に保存し、DBは用途が実行証跡であることと所属実行、名前、MIME、容量、保存キー、投稿者、日時を保持する。アップロード・閲覧・削除はケースと実行が要求プロジェクトの設計書に属することを検証する。過去実行の証跡は新しい実行へ引き継がない。

## 不具合連携と進捗集計

不具合は既存Taskの`task_type=bug`で表す。要件定義の未決事項とは別リソース。`test_case_issues`でTestCaseとTaskを多対多で結び、`origin_execution_id`には発見時の実行履歴を任意で保存する。関連を解除してもTaskと実行履歴は削除しない。同一プロジェクトの不具合Taskのみ関連でき、関連ケースが残る間はTaskの種別を変更できない。

- `GET /projects/{project_id}/test-designs/{design_id}/issues`: 設計書内の全関連。`test_case:read`と`task:read`。
- `GET/POST /projects/{project_id}/test-designs/{design_id}/cases/{case_id}/issues`: ケースの関連一覧と追加。POST本文は`{task_id, origin_execution_id?}`。追加は`test_case:execute`と`task:read`。
- `DELETE /projects/{project_id}/test-designs/{design_id}/cases/{case_id}/issues/{link_id}`: 関連のみ解除。`test_case:execute`と`task:read`。
- `GET /projects/{project_id}/tasks/{task_id}/test-cases`: 不具合Taskから関連ケースを逆引き。`task:read`と`test_case:read`。
- `GET /projects/{project_id}/test-designs/{design_id}/progress?target_feature=...`: 最新状態の集計。`test_case:read`と`task:read`。

集計対象は設計書の有効なケースのみ。`total`は全有効ケース、`progress_numerator`は`passed+failed`、`progress_denominator`は`total-not_applicable`。`ng_numerator`は`failed`、`ng_denominator`は`passed+failed`。分母0の率は画面で「－」と表示する。`issue_count`は対象ケースに関連する重複を除いた有効な不具合Task数、`failed_without_issue`は不具合Taskが一件もないNGケース数。過去のTestExecutionは加算しない。`target_feature`で対象画面・機能単位へ絞り込める。

実行証跡の既存multipart APIはクリップボード画像から生成したFileも受け付ける。エビデンス一覧では`uploaded_by_name`を追加して投稿者を表示する。画像プレビューは既存ダウンロードAPIの短期署名付きURLを利用する。

## 制限と将来拡張

設計書あたり項目10,000件、因子100件、水準10,000件、パターン10,000件、選択水準100,000件、紐付け20,000件、任意列100列。セル本文は20,000文字。幅60〜1,200px、行高28〜300px。

全組み合わせ追加はフロントエンドで事前に件数を制限し、既存組み合わせ（無効も含む）を除く。個別追加・除外・無効化は構造化データのまま保存する。将来のpairwise生成や制約式はパターン生成サービスを追加して拡張できる。

現在は設計書全体を取得・保存する。さらに大きい設計書や複数人の同時編集を優先する場合は、行単位の差分APIとversionスコープの細分化が次の拡張点になる。

## 適用・検証

最新Alembic revision: `4d5e6f708192`（親: `3c4d5e6f7081`）。`uv run alembic upgrade head`で適用する。`test_plan:comment` permissionと既存ロールへの付与は親migrationで行う。

`uv run pytest tests/routers/test_test_designs.py`で実DBへのmigration、認可、別設計参照、競合、ケース保持を検証する。OpenAPI変更後はfrontendの`OPENAPI_TARGET=... npm run api:generate`で再生成する。
