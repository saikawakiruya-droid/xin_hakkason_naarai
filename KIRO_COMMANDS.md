# Kiro スラッシュコマンド 使い方

cc-sdd v3.0.2 で導入した Kiro 流 Spec-Driven Development 用コマンド一覧（`.claude/commands/kiro/`）。

## コマンド一覧

| コマンド | 引数 | 何をするか | 生成/更新されるもの |
|---|---|---|---|
| `/kiro:steering` | なし | 既存コードベースを読んで永続的なプロジェクト知識を作成・更新 | `.kiro/steering/product.md`, `tech.md`, `structure.md` |
| `/kiro:steering-custom` | `<作りたい観点>` | 上記3つ以外の専門領域向け steering を追加 | `.kiro/steering/<任意>.md` |
| `/kiro:spec-init` | `<やりたいことの説明>` | 仕様の器を作る。説明から feature 名を自動命名 | `.kiro/specs/<feature>/spec.json` ほか |
| `/kiro:spec-requirements` | `<feature>` | EARS 形式の要件定義を生成 | `requirements.md` |
| `/kiro:validate-gap` | `<feature>` | 要件と既存コードの差分を分析（既存プロジェクト向け・任意） | ギャップ分析レポート |
| `/kiro:spec-design` | `<feature> [-y]` | 要件（WHAT）を技術設計（HOW）に変換 | `design.md` |
| `/kiro:validate-design` | `<feature>` | 設計の品質レビュー。重要な懸念を最大3件指摘（任意） | レビュー結果（読み取りのみ） |
| `/kiro:spec-tasks` | `<feature> [-y] [--sequential]` | 設計を実行可能なタスクへ分解 | `tasks.md` |
| `/kiro:spec-impl` | `<feature> [タスク番号]` | TDD（テスト先行）でタスクを実装 | ソースコード・テスト |
| `/kiro:validate-impl` | `[feature] [タスク番号]` | 実装が要件・設計・タスクに沿っているか検証（任意） | 検証レポート |
| `/kiro:spec-status` | `<feature>` | 現在のフェーズと進捗を表示。いつでも実行可 | なし（表示のみ） |

## 進め方（推奨フロー）

| フェーズ | 実行するコマンド | 承認 |
|---|---|---|
| 0. 下準備（任意だが既存プロジェクトでは推奨） | `/kiro:steering` → 必要なら `/kiro:steering-custom` | — |
| 1. 要件 | `/kiro:spec-init "作りたいものの説明"` → `/kiro:spec-requirements <feature>` | 人間レビュー |
| （任意）現状調査 | `/kiro:validate-gap <feature>` | — |
| 2. 設計 | `/kiro:spec-design <feature>` →（任意）`/kiro:validate-design <feature>` | 人間レビュー |
| 3. タスク | `/kiro:spec-tasks <feature>` | 人間レビュー |
| 4. 実装 | `/kiro:spec-impl <feature> [タスク番号]` →（任意）`/kiro:validate-impl <feature>` | — |
| 随時 | `/kiro:spec-status <feature>` | — |

要件 → 設計 → タスク → 実装 の各段階で人間の承認をはさむ 3 段階承認ワークフローが前提。

## フラグ

| フラグ | 対象コマンド | 意味 |
|---|---|---|
| `-y` | `spec-design`, `spec-tasks` | 前フェーズの承認確認をスキップして即実行。意図的な早送り時のみ使う |
| `--sequential` | `spec-tasks` | タスクを並列前提ではなく逐次実行前提で生成 |
| `[タスク番号]` | `spec-impl`, `validate-impl` | 対象タスクを限定（例: `/kiro:spec-impl my-feature 1,2`） |

## ディレクトリ

| パス | 中身 |
|---|---|
| `.claude/commands/kiro/` | コマンド定義（11ファイル） |
| `.kiro/specs/<feature>/` | 機能ごとの `spec.json` / `requirements.md` / `design.md` / `tasks.md` |
| `.kiro/steering/` | 永続的なプロジェクト知識。全文がプロジェクトメモリとして読み込まれる |
| `.kiro/settings/templates/` | `requirements.md` などの雛形。チームの流儀に合わせて編集すると生成物が変わる |
| `.kiro/settings/rules/` | 生成時に適用されるルール群 |
| `CLAUDE.md` | 上記フローの規約本体 |

## メモ

- 出力言語は `spec.json` の `language`（今回は日本語でインストール済み）に従う。
- 推奨モデル: 計画・レビューは Opus 系、実装は Sonnet 系。
- cc-sdd はこの commands モードを非推奨としており、将来的には `npx cc-sdd@latest --claude-skills`（スキル版）への移行が案内されている。
