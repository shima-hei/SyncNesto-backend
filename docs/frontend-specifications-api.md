# API設計書・画面設計書API

2026-10-14。専用の構造化設計書をProject内で管理する。既存の要件詳細・自由記述リンク・Markdown文書は保持する。MCPの既存ツール・審査用データは変更しない。

## 権限とデータ境界

- 共通prefix: `/projects/{project_id}/specifications`。
- Cookie認証、サーバーセッション、CSRF、組織・Project所属判定は既存Dependencyを使う。
- 読取 `document:read`、作成 `document:create`、編集・指摘・関連変更 `document:update`、削除 `document:delete`。
- 承認・修正依頼は上記の編集権限に加えて `requirement:review`。運営権限だけでは業務データを操作できない。
- 関連先は同一Projectの未削除資源だけ。要件は `requirement:read`、タスクは `task:read`、テスト項目は `test_plan:read`、設計書・参考文書は `document:read` も必要。読めない関連先は名前も返さない。
- 匿名デモでも既存の組織境界と件数制限が適用される。4表をOWNERSへ登録し、既存のデモ終了・期限切れ回収、組織回収、ごみ箱の回収計画に含める。

## エンドポイント

| Method | suffix | 内容 |
| --- | --- | --- |
| GET / POST | 空文字 | 一覧 / 下書き作成 |
| GET / PATCH / DELETE | `/{id}` | 現在版 / 本文更新 / ごみ箱へ移動 |
| PATCH | `/{id}/status` | 確認状況を変更。承認依頼中に依頼先以外が承認する場合は `proxy_reason` が必須 |
| GET | `/{id}/approval-request` | 対応待ちの承認依頼（なければ `null`）。`requires_proxy_reason` で理由の要否を返す。`document:update` が必要 |
| GET | `/{id}/revisions` | 最新100版のメタデータのみ |
| GET | `/{id}/revisions/{number}` | 選択した1版のsnapshot |
| GET / POST | `/{id}/comments` | 指摘一覧 / 1件投稿 |
| PATCH | `/{id}/comments/{comment_id}` | 解決・再オープン |
| GET / POST | `/{id}/links` | 関連一覧 / 関連追加 |
| DELETE | `/{id}/links/{link_id}` | 関連だけ解除 |
| GET | `/link-candidates` | 閲覧可能な関連候補（最大50件） |
| GET | `/related` | 指定資源から設計書を逆引き（最大100件） |

一覧query: `kind=api|screen`（省略で両方）、`q`（名前・目的、200文字以内）、`page`（1以上）、`page_size`（1〜100、既定20）。応答は `items,total,page,page_size`。一覧・逆引きでは本文JSONBを取得しない。
候補は `target_type` と `q`、逆引きは `target_type,target_id` を使う。型は `requirement|task|test_item|specification|document`。test_itemのIDはUUID、他は正の32bit整数の文字列表現。親文書・親テスト設計が削除済みの子やスペーサーは候補に含めない。

## 本文と更新

```json
{
  "title": "ログインAPI",
  "summary": "登録済みの利用者がログインできる",
  "content": {
    "type": "api",
    "method": "POST",
    "path": "/auth/login",
    "authentication": "未ログインでも呼び出し可能",
    "authorization": "有効な通常アカウント",
    "request_fields": [],
    "response_fields": [],
    "responses": [],
    "notes": ""
  }
}
```

初回はtitleのみ必須。`content.type` は `api|screen`、後からの種類変更は拒否する。screenは `route,audience,reference_url,fields,actions,states,notes` を持つ。参考URLはHTTP/HTTPSのみ。

項目は `id`（UUID）, `name,data_type,required,description,example,validation,location`。locationは `path|query|header|body|display`。応答・操作・状態の行は `id,name,description,destination`。行IDは並べ替えでも保持し、本文内の重複IDは422。未知の本文・項目キーも422。

各項目配列は200行、ルール配列は100行まで。本文合計はUTF-8で500KB以内、notesは2万文字、summaryは1万文字まで。OpenAPIが項目ごとの上限の正。本文更新は作成payloadに `version` を追加する。成功時は版を増やしてsnapshotを保持。競合は既存の `409 VERSION_CONFLICT` と最新 `current` を返す。Frontendは安定UUIDによる3方向比較で独立した変更を結合し、同じ項目の変更・削除対編集は利用者が選ぶ。

状態は `draft|in_review|changes_requested|approved`。確認依頼・承認には目的とパス（API）または画面URL（screen）が必要。未解決指摘がある承認は409。承認済み本文を変更するとdraftへ戻す。状態変更もversion必須・版履歴へ記録する。自己承認の禁止や多段階の承認者割当は初版に含めない。

状態不備のcodeは `SPECIFICATION_UNRESOLVED_COMMENTS`（409、未解決指摘）と `SPECIFICATION_REVIEW_FIELDS_REQUIRED`（400、目的/パス/画面URL不足）。Frontendは各codeで次の操作を案内する。取得後の背景再取得で編集の基準versionを変更しない。

## 指摘の位置と変更検知

投稿は `specification_version,field_path,body`。pathは `title` / `summary` / `content/path` / `content/request_fields/{UUID}/validation` など、実在するスカラー項目を指定する。配列全体・存在しない行・キーは400。確認版が古ければ409。

本文5000文字、1設計書につき指摘500件まで。投稿時の値を800文字までsnapshotし、値全体のSHA256を保存する。読取応答の `anchor_changed` は全文digestで判定するため、800文字以降の変更・削除も検知し、並べ替えだけでは変更扱いにしない。`author_name`、投稿日時、投稿時の版も返す。

一覧は `page,page_size`（最大100・既定100）による段階読込。解決・再オープンはコメント自身の `version` が必要。コメントで親本文の版は増やさない。監査ログは操作種別・設計書ID・版だけを記録し、本文や指摘内容は入れない。

## 削除・検索・リリース

DELETEにはquery `version` が必要。30日保持の既存ごみ箱で復元できる。横断検索は既存のdocumentカテゴリ内の `kind=specification` として名前・目的・本文を検索する。旧Frontendとの互換のため、Backendを先行配布する期間には新しい設計書をまだ作成しない。

Migration `e5a9c2f7b103`（親 `d4f8b1e6a902`）は4表と索引・FKを追加するだけで、既存データ・所属・Role割当を変更しない。適用順は通常/デモDBの事前backup・revision確認 → 両DBmigrationとruntime roleの新表/sequence権限確認 → Backend → Frontend。既存Terraformのdefault privilegesを利用し、追加サービス・課金設定は不要。downgradeは新設計書を削除するため、公開後のロールバックはコードを戻して表を保持する。今回は本番適用していない。

## 設計ワークスペース（2026-11-28）

案件ナビゲーションの「設計」から、設計概要、画面設計、API設計、DB設計を選択する。既存の詳細・作成・編集URLを保持する。設計対象の種類に `database` を追加し、従来の番号は `SCR` と `API`、DB設計は `DB` で表示する。

| 方法 | `/projects/{project_id}/design-workspace` 配下 | 用途 |
| --- | --- | --- |
| GET | `/overview` | 種類・状態、グループ、最近の更新 |
| GET / POST | `/review-requests` | 自分宛てと送った依頼の一覧 / 対象版を束ねて依頼 |
| GET | `/review-requests/candidates` | 案件内のレビュー・設計権限を持つ依頼先 |
| POST | `/review-requests/{request_id}/decision` | 固定版の確認・一括承認・修正依頼・取消 |
| GET / POST / PATCH | `/collections` / `/collections/{id}` | 機能グループ・API仕様セット・DBモデル |
| GET | `/collections/{id}/api-usage` | 指定の共通コンポーネントを使用するAPIと版 |
| PUT | `/memberships/{specification_id}` | 設計の版を指定してグループ所属を置換 |
| GET | `/diagram` | 本文を除いた図・一覧の共通データ。画面遷移、外部キー、論理関連を投影 |
| GET | `/screen-list` | 検索・グループ・状態・担当者で絞り込める画面一覧と、関連要件・APIのリンク |
| GET | `/screen-list/members` | 画面に割り当てられる案件内のメンバー |
| POST | `/screen-list/edits` | 画面一覧の新規作成と既存行編集を最大100件まとめて保存 |
| PUT | `/placements` | 全体・グループごとの配置。配置版0は新規、`hidden` は図からの配置解除 |
| POST | `/mockup-preview` | HTML・CSS原本から許可リストを通した iframe 専用文書を生成 |
| GET / POST | `/wireframe-parts` | 案件共通部品の最新メタデータ一覧 / 初版を登録 |
| GET / PATCH | `/wireframe-parts/{part_id}` | 最新または `version` 指定の部品を取得 / 最新版を指定して新版を追加 |
| POST | `/openapi/import` | 差分確認と、版を指定した選択操作の下書き取込 |
| GET | `/openapi`, `/ddl` | 仕様セット・DBモデルの出力、または設計IDと版を指定した出力 |
| GET / PUT | `/impact/{specification_id}` | 過去版との比較と、確認結果の保存 |

実装状態 `implementation_status` は、レビュー状態 `status` とは別に設計ごとに持つ。`not_implemented`（未実装）、`implemented`（実装済み）、`deprecated`（廃止）と、未設定の `null`。画面・MCPで新規作成した設計は未実装、OpenAPI取込で作った設計と列の追加前からある設計は未設定とする。`PUT /projects/{project_id}/specifications/implementation-status` に `specification_ids`（最大100件）と `implementation_status` を渡すと、全件をまとめて変える。権限は `document:update`。本文・版・レビュー状態・更新日時は変えず、変わった設計ごとに監査ログ `specification.implementation_changed` を残す。一覧・図・画面一覧の `implementation` で絞り込める。`active` は未設定を含む廃止以外、`unset` は未設定、`planned` は改修予定、`needed` は実装が必要なもの（未実装と改修予定）。

### 実装済みの版と改修予定

実装済みの設計は、今動いている内容の版 `implemented_version` と、そこから変わった項目の数 `change_count` を持つ。`implementation_status` が `implemented` で `change_count` が1以上なら「改修予定」と表示する。人が選ぶ状態ではなく、保存のたびにBackendが数え直す。`change_count` が0のまま版だけが進んだとき（承認、グループの変更、同じ内容へ戻した保存）は、`implemented_version` も最新版へ進む。

- **保存**：`PATCH /{id}` の `change_kind` で、`revision`（改修案。既定）と `wording`（実装を変えない記載の直し）を区別する。`wording` は保存した版を今の実装とし、`change_count` を0のまま保つ。改修予定がある間は `wording` を400で拒否する。実装済み以外では区別しない。
- **実装済みにする**：`PUT /implementation-status` は現在の版を今の実装として記録する。`versions`（設計IDごとの確認した版）を渡すと、1件でも違えば409 `VERSION_CONFLICT` とし、全件を変えない。`implemented_version` は1件だけのとき、最新より前の版を記録する場合に使う。未実装・未設定に戻すと記録を消し、廃止では最後に動いていた版として残す。
- **変更点**：`GET /{id}/changes` は `base`（省略時は `implemented_version`）から現在までの違いを、利用者が読む項目の単位で返す。`section` は `basic`・`layouts`・`operation`・本文の一覧名。項目の追加・削除は `before` / `after` に項目全体、変更は `details` に値の違う場所を持つ。`@order` は並び順の変更。同じ状態のHTML・ワイヤーフレーム・参考画像は `layouts` の1件にまとめ、原本は返さない。図の配置、所属、代表プレビュー、番号の印の位置は数えない。
- **取りやめる**：`POST /{id}/withdraw-revision` に確認した `version` を渡すと、今の実装の名前・概要・本文を新しい版として保存する。途中の版は残る。改修案がなければ400。
- **版履歴**：`change_kind` に `revision`・`wording`・`withdrawn`、それ以外は `null` を返す。

既存設計は従来の下書きと版履歴を維持する。新しい画面遷移・カラム・制約・要素はUUIDを持つ。図の座標は本文とは別に保存し、設計書とグループに案件ID込みの外部キーを持つ。保存は明示操作、テキストは下書き復元時にも元の版を保持する。固定版作成時にグループ、配置、API仕様セット設定をスナップショットする。共有コメントは従来の固定公開基盤を使用する。

OpenAPI GUIと出力は操作オブジェクトを共有する。旧項目は原文を残し、旧データから定義を起こす操作を提供する。3.1系を対象とし、Path Itemの説明、サーバー、共通パラメータ、拡張を仕様セット設定に保存する。共通パラメータは操作の検証時に継承し、出力時にPath Itemへ戻す。外部参照、Path Item自体の参照、対応外のバージョンは取り込み時に明示する。JSONとYAMLは同じバックエンド検証に通す。DDLはPostgreSQL 17向けにスキーマ、テーブル、制約、インデックスを生成し、外部キーをテーブル定義の後に並べる。

プレビューのHTMLはサーバーの許可リストを通し、空のsandbox属性を持つiframeで表示する。CSSの外部参照は除外し、CSPで読み込みを制限する。新しいPNG・JPEG・WebPは既存の非公開本文画像ストレージに保存し、HTMLには案件内の参照だけを持つ。権限を検証した画像をサーバーがプレビュー用のデータに変換する。既存の小さな埋め込み画像も表示できる。原本のダウンロードはプレーンテキスト拡張子を使う。

画面の `representative_preview` はワイヤーフレーム、HTML、参考画像から一つを指定する。`target_id` は画面内のアートボード／モックアップ、または案件内で認可された本文画像を指す。公開固定版の参考画像は、固定公開資料で認可された参照から配信する。

MCPの `list_design_artifacts` と `get_design_artifact` は一覧、必要な構成、履歴、出力を取得する。原本は `section=mockups` の明示指定で取得する。下書きの作成・更新は `create_design_artifact`、`update_design_artifact` を使い、既存の認可・再送防止・版競合検出を適用する。`list_design_collections` と `get_design_diagram` でコレクションと図を取得する。追加ツールは `MCP_DESIGN_TOOLS_ENABLED` のローカルOAuthクライアントに限定し、公開プラグインの既存カタログを維持する。

`get_design_items` では構成と項目UUIDで絞り、現行または指定した固定版をページ取得する。`patch_design_artifacts` は最大20件の設計に、版と項目UUIDを指定して差分を一括適用する。いずれかの版競合や入力不備があれば、設計の変更と再送結果をまとめて取り消す。仕様セット・モデルの設定取得と更新、権限のある関連、影響の確認と判断、本人宛てまたは本人が送った固定版レビューの取得にも対応する。

共通部品は案件ごとに版を追加する。画面には部品・版の識別子、配置元と画面内のレイヤーID対応、実体のレイアウトを保存する。画面項目やイベントは各画面で関連付ける。新版を登録しても配置済みの別画面と過去版はそのまま読み出せる。配置に新版を適用すると、残るレイヤーは画面内のIDと関連を引き継ぐ。

公開版の画面遷移図・ER図は同じ公開資料に含まれる承認済みの設計から作る。接続の `target_ordinal` はその公開資料内の表示順を指す。閲覧時は公開済みの本文から読み出し、元設計や内部の共通部品カタログは参照しない。公開済みの既存資料は従来の本文・内容ハッシュを保持する。

承認後に下書きを改訂した設計も、元の承認版番号を指定して固定公開用に準備できる。新しい固定版では、参照先として同じ資料内に含めた設計の版が固定した参照版と一致する場合に接続線を投影する。承認時の全体図配置を公開図に使う。

HTMLモックアップの原本はそのまま保存し、プレビューでは次の範囲だけを描画する。

- `style` 属性：CSSの検査を通る値だけ。通らない属性は、その属性だけを除く。
- SVG：`svg`・`g`・`path`・`circle`・`ellipse`・`line`・`polyline`・`polygon`・`rect`・`text`・`tspan` と、図形・線・色・文字の属性。`use`・`image`・`foreignObject`・グラデーションなど、参照を持てるものは除く。
- CSS：`@` で始まる規則は `@media` だけ。`@import`・`@font-face`、`url()`、コメント、`\`、`@media` の条件以外の `<` `>`（子結合子を含む）が1つでもあれば、CSS全体を除いて `css_blocked=true` を返す。

いずれもスクリプト・通信・フォーム送信を禁止したCSPと `sandbox` の中で表示する。公開固定版も同じ処理で描画するため、原本に残っていた `style` 属性やSVGは表示されるようになる。

共有画面のHTMLプレビューには `GET /shared/publications/{publication_id}/nodes/{node_id}/mockups/{mockup_id}/preview?revision=...` を使う。現在の閲覧許可と認可版が一致した場合に、公開固定本文のHTML・CSSから生成した隔離プレビューを返す。

HTML・CSSのコード範囲を指摘する場合、設計のコメント作成に `quote` と Unicode code point 単位の `quote_start` を渡す。応答の `field_snapshot` は選択した原文で、`specification_version` は照合した設計の版を指す。

レビュー・承認依頼は最大30件の固定版を保存する。レビューは対象の下書きを提出してから版を固定する。承認はレビュー中の対象を固定する。依頼された本人が判断し、対象に版競合があれば同じ依頼の全対象を未反映のまま保持する。

承認依頼中の設計は、`requirement:review` を持つ依頼先以外の人も `PATCH /{id}/status` で承認できる。口頭で承認を受けた場合などの代理の記録として扱い、次の処理を同じトランザクションで行う。

- `proxy_reason`（前後の空白を除いて1〜2000文字）を必須とし、ない場合は `400 BAD_REQUEST` で何も変更しない。依頼後に設計の版が進んでいても、依頼が対応待ちの間は同じ扱いにする。
- 依頼の対象に `approved_by_name`・`approved_at`・`approved_version`・`proxy_reason` を残す。承認版の `GET /{id}/revisions/{number}` は `proxy_approval`（依頼先と記録者の名前・理由・日時）を返す。
- 依頼先へ `design_proxy_approved` を通知する。
- 全対象が承認済みになった依頼は `approved` で閉じる。複数の設計を束ねた依頼では残りの対象だけが対応待ちになり、依頼先の判断も残りだけに反映する。

依頼先本人が設計画面から承認した場合は理由を求めず、同じように依頼を閉じる。種別が「レビュー」の依頼と、修正依頼などの承認以外の変更は対象外。

レビューに出した版には直接参照する設計のID・版・名前と、図ごとの配置を保存する。承認版ではレビュー時点の情報を引き継ぐ。固定版の遷移図・ER図は保存時の参照から表示し、設計リンクは元の版を開く。テーブル単体の固定DDLは外部キーの参照先の版からテーブル名とカラム名を取り出す。

変更影響では直接・逆方向の項目対応と、画面イベント・処理・外部キーなどの参照を確認する。型や既知の上限が対応先に収まらない場合はエラー、変換を伴う場合は要確認として表示する。共通部品や仕様セットの新版は画面・APIの現在版から別の候補として提示し、固定した本文と参照版を保つ。

画面一覧の既存行を編集する時は、一覧で取得した設計版を指定する。名前・画面種別・URLや識別子・担当者・所属グループをまとめて更新できる。関連要件・APIは現在の関連を読み出す。保存では案件・操作者ごとに `idempotency_key` を記録し、同じ内容の再送には初回の結果を返す。版競合・所属不備があれば一括操作を取り消す。

移行は `d84b9a6e2f10 → f31a8d7c620e → 7c19d8ab502e → 4ce61bd208af → 714f7bb23d31 → 18a73641dbe5 → 7e3a920bc5f4`。代理承認の記録は `a9c4e2d7b518` で依頼の対象に列を追加し、既存の依頼は未記録のまま残す。既存の設計行・版・リンク・指摘は書き換えない。配備時に事前バックアップと権限・件数の照合を行う。部品を含む画面が保存された後は、切り戻し時も部品の版情報を読めるバックエンドと追加表を保全する。

参照資料 [OpenAPI 3.1.1](https://spec.openapis.org/oas/v3.1.1.html) ・ [PostgreSQL 17の制約](https://www.postgresql.org/docs/17/ddl-constraints.html) ・ [HTMLのsandbox属性](https://html.spec.whatwg.org/multipage/iframe-embed-object.html#attr-iframe-sandbox)
