# ポートフォリオ公開環境の保護

初期の保護実装はAI支援から分離したworktreeで行い、本体へ統合済み。以降はユーザー指示に従い本体で作業する。
この資料のローカル検証結果は初期実装時点の記録。現在の公開状態・CI・実通信検証の正は
[デモ機能の決定・公開記録](decisions/2026-10-08-demo-mode.md)を参照する。

## 環境設定による迂回を防ぐ

`Settings.is_public_environment` に公開判定を集約し、`APP_ENV=production` に
BFF共有キー、Secure Cookie、Cookie-only認証、明示的なHost、DB TLS検証、
SQLログ無効、メールorigin/SMTP検証、レート制限、OpenAPI非公開を適用する。

`development` / `test` はローカル互換を維持する。未対応環境名は拒否し、Vercel上では
`production` 以外を拒否する。Previewでも公開用の安全な設定を用意する。
Terraformの現在の `APP_ENV=production` は変更不要。
デモは `APP_ENV=production` + `DEMO_MODE=true` とし、公開保護と機能設定を分離する。
2026-10-08の修正理由と検証は[決定記録](decisions/2026-10-08-demo-mode.md)に残す。

`tests/core/test_ingress.py` でproductionの通常・デモ両モードの共有キー・Host・CSRF・回数制限・
共有カウンター障害・起動設定・メール設定・API docs非公開を確認する。
他の認証・認可・tenancyテストも実行し、変更の影響を検証する。

## 同時アクセス時のDB接続

- 1プロセスで同時に処理するDB利用の要求は15件までとし、接続の上限と同じにする。超えた要求はスレッドを使わずに順番を待つ。
- 要求の途中で開く別transaction・回数制限・MCP・メール配送は、要求用と別の接続枠（用途ごとに最大4本）を使う。同じ枠から2本目を取ると、全員が1本目を持ったまま互いを待つ。
- 1つの要求で`get_db`と`get_normal_db`を併用しない。`tests/core/test_connection_slots.py`が全経路を確認する。
- 接続の空きを待ちきれない場合は`503 SERVICE_UNAVAILABLE`を返す。

## 依存関係

BackendのPR CIで、ロック済みの本番依存（`mcp` extraを含む）を `uv audit` で監査する。
監査で依存解決やアプリの実行を行わず、既知の脆弱性・収集エラーでは失敗する。
`uv audit` は試験的機能のため、監査jobのuvは `0.13.8` に固定する。

修正版がなく、アプリが影響を受けないと確認した脆弱性だけ、IDを指定して
`--ignore-until-fixed` で除外する。修正版が公開されると除外は自動で終わり、監査が失敗する。
現在の対象はPillowの `GHSA-rr9w-vmjp-9cg9`。整数の除算・剰余を行うImageMathだけの問題で、
Backendは画像の形式・寸法の検査にだけPillowを使い、ImageMathを使わない。

`.github/dependabot.yml` でuvとGitHub Actionsの更新PRを用意する。
`.github/workflows/dependency-audit.yml` は週次と手動で本番依存を監査し、デプロイしない。
workflowが実行されるのはGitHubへ反映した後で、ローカルでファイルを作るだけでは有効にならない。

Frontendでは修正版へロックを更新し、Production依存の監査、開発依存の週次監査、
install lifecycle scriptの自動実行抑止、nonce付きCSPとProduction HTMLの検証を行う。開発依存に残る未修正のbracesは
Frontendの `docs/deployment.md` に記録する。既知脆弱性の監査はコード監査を代替しない。

## 次の段階

[デモ分離・破棄](portfolio-demo-design.md)と文書・添付の境界は実装済み。
運営・Vercel・GitHub・DB管理アカウントのMFA/Passkey、最小権限とsecret rotation、
backupからの復元確認はクラウドアカウント設定・運用の確認として別に扱う。
コードだけの変更で、これらを設定済みとは扱わない。

AI支援とEveへの変更は取りやめ。既存stashを保持する。MCPの実装と権限境界は [MCP仕様](mcp.md) と [決定記録](decisions/2026-10-08-mcp.md) に記録する。
現在は既存Backendの公開HTTPS MCPを有効化済みで、ローカルサーバーの常時起動は不要。
Codexのプラグイン公開は未完了。本人確認はVerifiedになった。公開審査の未決事項と次の作業は[申請進捗](../plugins/publication-status.ja.md)を参照する。

2026-10-10、Syncnestoの通常ユーザー全員へのMFA強制と、運営/業務権限の分離を確認した。
匿名デモはMFA対象外。MFAは実装済みで、公開適用と検証の状態は[MFA運用手順](mfa.md)を正とする。
クラウド管理者のMFA設定とは区別する。現行認可・ローカルDBの兼任状況・合意は[決定記録](decisions/2026-10-10-mfa-authorization.md)を参照する。

## ローカル検証結果（2026-10-07）

| 対象 | 結果 |
| --- | --- |
| Backend ruff / pyright | 成功 |
| Backend pytest | 666 passed、5 skipped、3 xfailed |
| Backend本番依存のpip-audit | 既知脆弱性0件 |
| Frontend format / typecheck / lint / build | 成功 |
| Frontend Nodeテスト | 29 passed（KaTeX安全性の回帰テストを含む） |
| Frontend本番依存のnpm audit | 既知脆弱性0件 |
| Production HTMLのCSP | SSR/テーマnonceの一致・偽装拒否・キャッシュ制限を確認 |
| ブラウザ | Mermaidの図と数式、危険なリンク拒否、HTML内の未許可scriptの実行拒否を確認 |
| Actions workflow | actionlintで成功 |

ブラウザ確認はローカルのProduction buildで行い、Backend接続を伴うログインの
E2E確認と公開環境の確認は含まない。公開環境・GitHub CIへの反映はまだ行っていない。

## 一次資料

- [uv auditのコマンド仕様](https://docs.astral.sh/uv/reference/cli/#uv-audit)
- [GitHub Dependabotの対応ecosystem](https://docs.github.com/en/code-security/reference/supply-chain-security/supported-ecosystems-and-repositories)
- [Next.jsのCSP](https://nextjs.org/docs/app/guides/content-security-policy)
