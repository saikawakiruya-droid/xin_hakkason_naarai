# Technical Design Document: thought-recall-reminder

## Overview

**Purpose**: 本機能は「思いついた瞬間」と「考える余裕のある瞬間」のずれを埋める。利用者が登録した思考トピックを、決定ポリシーが選んだ時刻に Discord へ再提示し、回答を記録し、蓄積された回答から次回の提案を組み立てる。

**Users**: 単一の Discord サーバー参加者。初回リリースは単一利用者向けのモックであり、通知は Discord Incoming Webhook 経由で当該サーバーのチャンネルへ配信される。通知には回答用リンクが添えられ、利用者はローカルネットワーク上でホストされる Web ページから回答する。CLI からの回答も副次的な経路として維持する。

**Impact**: 既存システムは存在しない。本設計がプロジェクト初の実装対象となる。

回答受付をローカルの Web ページに置くことは、単なる入力手段の選択にとどまらない。Discord の embed は合計 6,000 文字という上限を持ち、検出根拠・回答履歴・提案の根拠（要件 4.4, 7.3, 8.2）をすべて通知本文へ載せることはできない。**通知は「問いと入口」を運び、根拠と履歴は Web ページが担う**という役割分担により、通知本文への圧力が構造的に解消される。

本設計の中心的な緊張は「再通知タイミングの決定方法が未確定である」ことにある。先行研究が有効とするブレークポイント検出は端末コンテキストの観測を前提とし、Webhook 越しには実現できない（`research.md` 参照）。したがって本設計は決定方法を1つに固定せず、**複数のタイミング決定ポリシーを差し替え可能な契約として定義し、各決定が選ばれた根拠を必ず記録する**構造を採る。未確定であることを負債にせず、運用データで決め直せる形に変換することが設計上の主目的である。

### Goals

- 思考トピックの登録から再通知・回答記録・提案付与までの一連を、単一利用者のモックとして成立させる
- タイミング決定ポリシーを差し替え可能にし、各決定の根拠を永続化する（要件 2.4, 10.4）
- 回答の受信経路を送信経路から分離し、Web／CLI／将来の Discord Bot を同一契約で差し替えられるようにする
- 通知を見た端末（スマートフォンを含む）から、通知のリンクを辿って回答できること
- 要件5（共通の問いの検出）を後から有効化できるデータ構造を、実装せずに確定させる
- 成功基準: 要件 1〜4, 6〜10 の受入基準がテストで検証可能な状態に到達し、時刻を固定した決定論的テストが全ドメインロジックに対して書けること

### Non-Goals

- 要件5 の実装。契約とデータ構造のみ本設計で確定し、実装は後続フェーズへ送る
- Discord Bot の導入。インタラクション受信、スラッシュコマンド、スレッド返信の読み取りは行わない
- 埋め込みモデルによる意味的類似判定。第1段階は正規化＋文字列類似度に限る
- マルチユーザー化に伴う認証・認可。回答リンクのトークンは所持者確認であり、認証基盤ではない
- 公開網に向けた到達制御の強化（トークンの Cookie 化、`Referrer-Policy` 等のヘッダ、レート制限）。
  公開ホスティング自体は本設計の範囲に入れたが、到達制御は「トークンのない入口を作らない」の
  一点のまま据え置いている。継続運用へ移す判断は別途行う
- 端末コンテキスト（活動状態、位置、利用状況）の取得によるブレークポイント検出
- 予定表への書き込み。予定の作成も、件名・参加者の読み取りも行わない

## Boundary Commitments

### This Spec Owns

- 思考トピック、正規化された問い、回答、再通知予定、配信履歴、検出結果、提案のデータとその一貫性
- 再通知予定時刻の決定と、決定根拠の記録
- 同一利用者の反復的な問いの検出
- 通知に含める内容の選定と順序付け（利用者登録分を主、検出分を従とする配分）
- 回答の記録と、回答履歴に基づく提案の生成
- 通知の配信結果と応答の記録、およびタイミング指標の算出
- 回答受付・履歴閲覧・検出結果の確認と無効化・利用者設定の変更・データ削除を提供する Web UI と、その到達を制御する回答リンクトークン
- 予定表の占有区間の取得と、それを反映した再通知予定時刻の決定

### Out of Boundary

- Discord サーバーの運用、チャンネル設計、Webhook URL の発行
- 利用者の認証・識別。モック段階は単一利用者を暗黙の主体とし、回答リンクトークンは認証の代替ではない
- 実行環境の運用（コンテナ基盤、TLS 終端、ボリュームの永続性、台数の制御）。
  `Dockerfile` と `fly.toml` は本リポジトリが持つが、その先の可用性は実行環境の責務である
- 予定表を発行するサービスの運用と、ICS URL の発行・失効
- 端末側の通知許諾およびコンテキスト取得
- 共通の問いの検出の**実装**（要件5）。契約のみ本設計が定義する
- 通知文面の Discord 固有表現への変換以外の装飾・演出

### Allowed Dependencies

- Discord Incoming Webhook（HTTP POST、送信のみ）
- ローカルの SQLite ファイル
- HTTP サーバー（同一 LAN、または TLS 終端の背後に置かれた公開ホスティング）
- 予定表の ICS 購読（HTTP GET、読み取りのみ）
- APScheduler 3.11 系のジョブストア
- OS のシステム時刻とタイムゾーン情報

制約: ドメイン層およびアプリケーション層は、上記のいずれにも直接依存しない。すべてポート経由で参照する。

### Revalidation Triggers

- 回答の受信経路が変わるとき（Web／CLI／Discord Bot の追加・置換）
- サーバーのバインドアドレスや公開範囲が変わるとき
- 予定表以外の外部データ源を時刻決定へ入れるとき
- 単一利用者から複数利用者へ移行するとき（`user_id` の意味が変わる）
- `TimingPolicy` の返却契約（決定時刻＋根拠）が変わるとき
- `Question` の正規化規則が変わり、既存の問いの束ね方が変化するとき
- 通知チャネルが Discord 以外に増えるとき

## Architecture

### Architecture Pattern & Boundary Map

```mermaid
graph TB
    subgraph Runtime
        Entrypoint[Entrypoint and Wiring]
        WebServer[Local HTTP Server]
        CliApp[CLI Application]
    end
    subgraph Adapters
        DiscordSender[Discord Webhook Sender]
        WebIntake[Web Answer Intake]
        CliIntake[CLI Answer Intake]
        LinkIssuer[Answer Link Issuer]
        SqlRepos[SQLAlchemy Repositories]
        SchedulerAdapter[APScheduler Adapter]
        SystemClock[System Clock]
    end
    subgraph Application
        Registration[Topic Registration Service]
        PolicyRegistry[Timing Policy Registry]
        Dispatch[Reminder Dispatch Service]
        Recurring[Recurring Question Detector]
        Common[Common Question Detector]
        Composer[Notification Composer]
        AnswerService[Answer Recording Service]
        Suggestion[Suggestion Generator]
        Metrics[Response Metrics Service]
    end
    subgraph Domain
        Entities[Entities and Value Objects]
        Ports[Port Protocols]
    end

    Entrypoint --> WebServer
    Entrypoint --> CliApp
    Entrypoint --> SchedulerAdapter
    WebServer --> WebIntake
    WebServer --> Registration
    WebServer --> Recurring
    WebServer --> Suggestion
    CliApp --> CliIntake
    CliApp --> Registration
    SchedulerAdapter --> Dispatch
    WebIntake --> AnswerService
    CliIntake --> AnswerService
    Composer --> LinkIssuer
    Dispatch --> Composer
    Dispatch --> PolicyRegistry
    Dispatch --> DiscordSender
    Composer --> Recurring
    Composer --> Common
    Composer --> Suggestion
    Registration --> PolicyRegistry
    AnswerService --> Metrics
    Registration --> SqlRepos
    AnswerService --> SqlRepos
    Recurring --> SqlRepos
    Suggestion --> SqlRepos
    Metrics --> SqlRepos
    PolicyRegistry --> SystemClock
    Application --> Ports
    Ports --> Entities
```

**Architecture Integration**:

- **Selected pattern**: Hexagonal（ポート＆アダプタ）。本仕様の不確実性が「タイミング決定方法」と「回答受信経路」の2点に集中しており、いずれもポートとして切り出せば局所化できる。
- **Domain boundaries**: 送信（`NotificationSender`）と受信（`AnswerIntake`）を別ポートとして分離する。Discord Webhook が送信専用であるという外部制約を、内部の責務分割としてそのまま写し取る。受信側は Web と CLI の2実装を同一契約で持ち、将来の Discord Bot も同じ位置に入る。
- **通知と閲覧面の分離**: Discord へ送るのは問いと回答リンクに限る。根拠・履歴・提案の詳細は Web ページが担う。embed の 6,000 文字上限を設計上の制約ではなく役割分担で解消する。
- **Dependency direction**: `Domain → Application → Adapters → Runtime`。各層は左側の層のみを import する。ドメイン層が `httpx`・`sqlalchemy`・`apscheduler` を import している場合、それは境界違反であり実装レビューでエラーとして扱う。
- **Steering compliance**: structure.md の「そのコードは Discord がなくても意味を持つか」という配置基準、および「根拠を捨てない」原則に従う。時刻はドメイン層・ポリシー層で直接取得せず、`Clock` ポートから得る（testing.md）。

### Technology Stack

| Layer | Choice / Version | Role in Feature | Notes |
|-------|------------------|-----------------|-------|
| Web UI | FastAPI 0.115+ / uvicorn / Jinja2 | 回答フォーム、回答履歴の閲覧、検出根拠の確認と無効化、提案の根拠表示 | LAN 内バインド。スケジューラと同一プロセスで起動する |
| CLI | Typer 0.12+ | トピック登録、回答記録（副次経路）、運用確認 | 型ヒントから CLI を構成でき、型安全方針と整合 |
| Backend / Services | Python 3.11+ | ドメイン・ポリシー・検出・提案 | 外部ライブラリ非依存の層を保つ |
| Scheduling | APScheduler 3.11.x (BackgroundScheduler) | 再通知予定の永続化と発火 | **4.0 はプレリリースのため採用しない**（`research.md`）。依存は `>=3.11,<4` に固定。uvicorn の lifespan で起動・停止する |
| Data / Storage | SQLite + SQLAlchemy 2.x | トピック・問い・回答・配信履歴・根拠の永続化 | SQLAlchemy は APScheduler の SQLAlchemyJobStore が要求するため、依存を増やさず本体テーブルにも用いる |
| Messaging / Outbound | httpx 0.27+ | Discord Webhook への POST | 429 と `Retry-After` を扱う |
| Text Normalization | unicodedata (標準) + neologdn | 問いの正規化 | NFKC と neologdn は役割が異なるため併用する |
| Similarity | rapidfuzz 3.x | 正規化後の文字列類似度 | 第2段階で埋め込みへ差し替え可能な位置に置く |
| Testing | pytest | 全層 | 時刻は注入するため時刻凍結ライブラリは不要（testing.md） |

## File Structure Plan

### Directory Structure

```
src/thought_recall/
├── domain/
│   ├── entities.py          # ThoughtTopic, Question, Answer, ReminderSchedule ほか
│   ├── values.py            # TimingRationale, DetectionEvidence, NotificationItem
│   └── ports.py             # Clock, NotificationSender, AnswerIntake, 各Repository の Protocol
├── application/
│   ├── registration.py      # トピック登録
│   ├── timing/
│   │   ├── policy.py        # TimingPolicy Protocol と Registry
│   │   └── default_policy.py# 既定ポリシー実装
│   ├── detection/
│   │   ├── normalizer.py    # 問いの正規化と同一視
│   │   ├── recurring.py     # 反復的な問いの検出
│   │   └── common.py        # 共通の問いの検出（契約のみ、本フェーズ未実装）
│   ├── composer.py          # 通知内容の組み立てと件数・文字数の配分
│   ├── dispatch.py          # 発火時の配信オーケストレーション
│   ├── answers.py           # 回答の記録
│   ├── suggestion.py        # 回答履歴からの提案生成
│   └── metrics.py           # 応答指標の算出
├── adapters/
│   ├── discord_sender.py    # 送信のみ。受信は持たない
│   ├── link_issuer.py       # 回答リンクトークンの発行と検証
│   ├── web/
│   │   ├── app.py           # FastAPI アプリ。ルーティングのみ
│   │   ├── intake.py        # AnswerIntake の Web 実装
│   │   └── templates/       # 回答フォーム、履歴、検出結果の各ページ
│   ├── cli_intake.py        # AnswerIntake の CLI 実装（副次経路）
│   ├── persistence/
│   │   ├── models.py        # SQLAlchemy テーブル定義
│   │   └── repositories.py  # Repository Protocol の実装
│   ├── scheduler.py         # APScheduler ラッパ
│   └── clock.py             # システム時刻
├── cli.py                   # Typer アプリケーション
└── main.py                  # 依存の結線、Web サーバーとスケジューラの同時起動
tests/
├── domain/
├── application/             # 大半のテストがここに集中する
└── adapters/
```

> `detection/common.py` は本フェーズでは Protocol と空実装のみを置く。`composer.py` は検出器が空を返す場合を正常系として扱う。
> `adapters/web/` と `adapters/cli_intake.py` は同一の `AnswerIntake` 契約を実装する。両者が重複ロジックを持たないよう、記録の判断は `application/answers.py` に置き、アダプタは入出力の変換のみを担う。

## System Flows

### 再通知の配信から回答記録まで

```mermaid
sequenceDiagram
    participant Sched as Scheduler
    participant Disp as DispatchService
    participant Comp as Composer
    participant Det as Detectors
    participant Sug as SuggestionGenerator
    participant Send as DiscordSender
    participant User as User
    participant Web as LocalWebPage
    participant Ans as AnswerService

    Sched->>Disp: 発火 予定時刻到達
    Disp->>Comp: 通知内容を組み立て
    Comp->>Det: 対象時間帯の検出結果を取得
    Det-->>Comp: 反復的な問い と 根拠
    Comp->>Sug: 履歴が十分な問いへ提案を要求
    Sug-->>Comp: 提案 と 根拠 または なし
    Comp->>Comp: 回答リンクトークンを発行
    Comp-->>Disp: NotificationContent 主従の順序と回答リンク
    Disp->>Send: 送信
    Send-->>Disp: 成功 または 429 と RetryAfter
    Disp->>Disp: 配信結果を記録
    Send->>User: Discord へ投稿 回答リンク付き
    User->>Web: リンクを開く LAN 内の端末から
    Web->>Web: トークンを検証
    Web-->>User: 問い 検出根拠 提案 回答フォーム
    User->>Web: 回答を送信
    Web->>Ans: 回答を記録
    Ans->>Ans: 対象を回答済みへ 応答指標を記録
```

**Key Decisions**:
- 提案の生成は組み立て時に行い、配信時には行わない。配信は失敗し再送されうるため、再送のたびに提案が変わることを避ける。
- 429 は失敗ではなく遅延として扱い、`Retry-After` に従って再スケジュールする（要件 3.5）。
- 回答リンクトークンは通知の組み立て時に発行する。再送時は同一トークンを使い回し、1つの通知に対して複数の有効な入口が生まれないようにする。
- 検出根拠と提案の根拠は通知本文に載せず、Web ページで提示する（要件 4.4, 8.2）。通知は問いと入口のみを運ぶ。

### 思考トピックの状態遷移

```mermaid
stateDiagram-v2
    [*] --> Pending: 登録
    Pending --> Scheduled: 予定時刻を決定
    Scheduled --> Notified: 配信成功
    Scheduled --> Scheduled: 配信失敗により再送
    Scheduled --> Scheduled: 日次上限超過により再決定
    Notified --> Answered: 回答を記録
    Notified --> Scheduled: 後回し 繰り延べ
    Notified --> Scheduled: 無応答タイムアウト経過により再決定
    Notified --> ConfirmRequired: 繰り延べ上限超過
    ConfirmRequired --> Scheduled: 継続を選択
    ConfirmRequired --> Closed: 終了を選択
    Notified --> Closed: 不要として終了
    Answered --> [*]
    Closed --> [*]
```

**Key Decisions**:
- `ConfirmRequired` は要件 3.6 が要求する分岐であり、繰り延べの無限継続を防ぐ唯一の出口である。この状態を省略すると、繰り延べ上限が実質的に機能しない。
- 日次上限（要件 2.7）に達した場合、トピックは配信されず `Scheduled` に留まり、`TimingPolicyRegistry` によって次の時刻が再決定される。**破棄しない。** 破棄すると要件 1.5（未回答トピックの保持）が破れる。
- `Notified` から `Scheduled` への復帰は、後回しの明示操作か**無応答タイムアウトの経過**によって起きる。後者の判定は下記「無応答の定義」に従う。

### 無応答の定義

Discord Webhook で配信された通知に対し、「利用者が通知を閉じた」という事象は**観測できない**。Webhook は送信専用であり、既読・開封・破棄のいずれも通知チャネル側から取得する手段がない。

したがって要件 7.2 の「回答せずに通知を閉じたとき」および要件 10.1 の応答種別「無応答」は、**タイムアウトとして定義する**。

- **定義**: 配信成功時刻から `no_response_timeout` が経過しても、当該通知に含まれた項目に対する回答が記録されない場合、その通知を「無応答」とする
- `no_response_timeout` は注入される設定値であり、実装内に埋め込まない
- 判定はスケジューラの定期実行で行い、判定時刻を `delivery_log.responded_at` ではなく `evaluated_at` として記録する
- 回答リンクを開いたが回答しなかった場合も無応答として扱う。Web サーバーはページ表示を記録できるが、**これを応答種別の判定に用いない**。閲覧と回答は別の事象であり、混同すると要件 10.2 の降格判断が「開いたかどうか」に引きずられる

この定義は本設計の中核に関わる。要件2 の「タイミング決定方法は運用データで決める」という戦略は、要件 10.1 の応答種別が正しく取得できることに全面的に依存しているためである。

## Requirements Traceability

| Requirement | Summary | Components | Interfaces | Flows |
|-------------|---------|------------|------------|-------|
| 1.1, 1.3, 1.5 | トピックの登録・保存失敗時の保持・未回答の保持 | TopicRegistrationService, TopicRepository | `register` | 状態遷移 Pending |
| 1.2 | 希望する再通知時期を優先条件として保持 | TopicRegistrationService, TimingPolicyRegistry | `register`（`desired_period`） | — |
| 1.4 | トピックの一覧・編集・削除 | TopicRegistrationService, Web UI, CLI | `list_topics`, `update`, `delete` | — |
| 2.1–2.2 | 予定時刻の決定、明示指定の優先 | TimingPolicyRegistry, DefaultTimingPolicy | `TimingPolicy.decide` | — |
| 2.3 | 通知抑止時間帯の繰り延べ | DefaultTimingPolicy | `QuietHours` 判定 | — |
| 2.4 | 決定根拠の記録 | TimingPolicyRegistry, ScheduleRepository | `TimingDecision.rationale` | — |
| 2.5 | 決定不能時のフォールバック | TimingPolicyRegistry | `FallbackRationale` | — |
| 2.6 | 利用者による時刻変更と学習入力化 | TopicRegistrationService, ScheduleRepository | `reschedule` | — |
| 2.7 | 1日あたりの通知件数上限 | ReminderDispatchService, TimingPolicyRegistry | `DispatchBudget.consume` | 状態遷移 日次上限超過 |
| 3.1 | 予定時刻での配信と記録 | ReminderDispatchService, DiscordWebhookSender | `NotificationSender.send` | 配信シーケンス |
| 3.2 | 後回しと繰り延べ回数の記録 | AnswerRecordingService, ScheduleRepository | `defer` | 状態遷移 |
| 3.3 | 終了以後の配信停止 | TopicRegistrationService | `close` | 状態遷移 Closed |
| 3.4 | 同一タイミングの集約配信 | NotificationComposer | `compose` | 配信シーケンス |
| 3.5 | 配信失敗の記録と再配信 | ReminderDispatchService, DeliveryLogRepository | `SendResult` | 配信シーケンス |
| 3.6 | 繰り延べ上限超過時の確認 | ReminderDispatchService | `ConfirmRequired` 状態 | 状態遷移 |
| 4.1–4.2 | 反復的な問いの検出と自動提示 | RecurringQuestionDetector, QuestionNormalizer | `detect` | 配信シーケンス |
| 4.3 | 却下の蓄積による提示停止 | RecurringQuestionDetector, DetectionRepository | `suppress` | — |
| 4.4 | 検出根拠の確認と無効化 | RecurringQuestionDetector, Web UI | `list_detections`, `suppress` | — |
| 5.1–5.5 | 共通の問いの検出 | CommonQuestionDetector（契約のみ） | `detect` | — |
| 6.1, 6.3 | 主従の区別と出所の識別 | NotificationComposer | `NotificationItem.source` | 配信シーケンス |
| 6.2, 6.4 | 自動組み込みの件数上限と無効化 | NotificationComposer, UserPreferences | `ComposeLimits` | — |
| 7.1 | 回答の記録 | AnswerRecordingService, WebAnswerIntake, CliAnswerIntake | `AnswerIntake.submit` | 配信シーケンス |
| 7.2 | 未回答の保持と次回予定 | ResponseMetricsService, TimingPolicyRegistry | 無応答タイムアウト判定 | 状態遷移 |
| 7.3, 7.4 | 履歴の時系列閲覧と削除 | AnswerRepository, Web UI | `history`, `delete_answer` | — |
| 7.5 | 保存失敗時の入力保持 | WebAnswerIntake, CliAnswerIntake | `AnswerRejected`（入力を再表示） | — |
| 8.1, 8.2, 8.3 | 履歴充足時のみ根拠付き提案。根拠は Web ページで提示 | SuggestionGenerator, Web UI | `generate` | 配信シーケンス |
| 8.4, 8.5 | 候補としての提示、採否の記録 | SuggestionGenerator, Web UI | `record_feedback` | — |
| 9.1 | 本人限定の提示 | AnswerLinkIssuer, Web UI | トークン検証 | — |
| 9.2, 9.3 | 非識別集計とオプトアウト | CommonQuestionDetector, UserPreferences | `detect`（`excluded_users`） | — |
| 9.4 | 利用者データの削除 | 各 Repository | `purge_user_data` | — |
| 10.1 | 配信時刻・応答種別・経過時間の記録 | ResponseMetricsService, DeliveryLogRepository | `record_response` | 配信シーケンス |
| 10.2 | 無応答率の高い時間帯の優先度降格 | ResponseMetricsService, TimingPolicyRegistry, DefaultTimingPolicy | `summary` → `TimingPolicy.decide(history)` | — |
| 10.3 | 回答率・後回し率・無応答率の提供 | ResponseMetricsService, Web UI | `summary` | — |
| 10.4 | 決定したポリシーの記録 | TimingPolicyRegistry | `TimingRationale.policy_name` | — |

## Components and Interfaces

| Component | Domain/Layer | Intent | Req Coverage | Key Dependencies (P0/P1) | Contracts |
|-----------|--------------|--------|--------------|--------------------------|-----------|
| TopicRegistrationService | Application | トピックの登録・更新・終了 | 1.1–1.5, 2.6, 3.3 | TopicRepository (P0), TimingPolicyRegistry (P0) | Service |
| TimingPolicyRegistry | Application | ポリシーの選択と決定根拠の付与 | 2.1–2.7, 10.4 | Clock (P0), TimingPolicy (P0) | Service, State |
| DefaultTimingPolicy | Application | 既定の決定ロジック | 2.1–2.3, 2.5 | Clock (P0) | Service |
| ReminderDispatchService | Application | 発火時の配信オーケストレーション、日次上限の適用、無応答判定 | 2.7, 3.1, 3.5, 3.6, 7.2, 10.1 | NotificationComposer (P0), NotificationSender (P0), TimingPolicyRegistry (P0) | Service, Batch |
| NotificationComposer | Application | 通知内容の選定・順序付け・上限適用 | 3.4, 6.1–6.4 | Detectors (P1), SuggestionGenerator (P1) | Service |
| QuestionNormalizer | Application | 問いの正規化と同一視 | 4.1, 8.1 | — | Service |
| RecurringQuestionDetector | Application | 反復的な問いの検出 | 4.1–4.4 | QuestionRepository (P0), Clock (P0) | Service |
| CommonQuestionDetector | Application | 共通の問いの検出（本フェーズ未実装） | 5.1–5.5 | QuestionRepository (P0) | Service |
| AnswerRecordingService | Application | 回答の記録と応答の反映 | 3.2, 7.1–7.4 | AnswerRepository (P0), ResponseMetricsService (P1) | Service |
| SuggestionGenerator | Application | 履歴からの提案生成 | 8.1–8.5 | AnswerRepository (P0) | Service |
| ResponseMetricsService | Application | 応答記録と指標算出 | 10.1–10.3 | DeliveryLogRepository (P0) | Service |
| DiscordWebhookSender | Adapter | Webhook への送信のみ | 3.1, 3.5 | httpx (External, P0) | Service |
| WebAnswerIntake | Adapter | Web からの回答受信 | 7.1, 7.5 | AnswerRecordingService (P0) | Service |
| CliAnswerIntake | Adapter | CLI からの回答受信（副次経路） | 7.1, 7.5 | AnswerRecordingService (P0) | Service |
| LocalWebApp | Adapter | LAN 内の閲覧・回答面 | 1.4, 4.4, 7.1, 7.3, 7.4, 8.2, 8.5, 10.3 | AnswerLinkIssuer (P0), FastAPI (External, P0) | API |
| AnswerLinkIssuer | Adapter | 回答リンクトークンの発行と検証 | 7.1, 9.1 | TokenRepository (P0) | Service |
| ApschedulerAdapter | Adapter | 予定の永続化と発火 | 3.1 | APScheduler (External, P0) | Batch |
| SQLAlchemy Repositories | Adapter | 永続化 | 全般 | SQLAlchemy (External, P0) | State |

---

### Application / Timing

#### TimingPolicyRegistry

| Field | Detail |
|-------|--------|
| Intent | 有効なポリシーを選び、決定時刻に根拠を必ず添えて返す |
| Requirements | 2.1, 2.2, 2.5, 2.7, 10.4 |

**Responsibilities & Constraints**
- 複数の `TimingPolicy` を登録順に評価し、最初に決定を返したものを採用する
- どのポリシーが決定したかを `TimingDecision` に含める（要件 10.4）
- いずれのポリシーも決定できない場合、フォールバック時刻を適用し、その事実を根拠として記録する（要件 2.5）
- 利用者の明示指定が存在する場合、他のポリシーより優先する（要件 2.2）
- **根拠のない決定を返してはならない。** これは本コンポーネントの不変条件である

**Dependencies**
- Inbound: TopicRegistrationService — 登録時の初回決定 (P0)
- Inbound: ReminderDispatchService — 繰り延べ・再決定・日次上限超過時の再決定 (P0)
- Outbound: Clock — 現在時刻の取得 (P0)
- Outbound: UserPreferencesRepository — 抑止時間帯・日次上限の取得 (P0)
- Outbound: DeliveryLogRepository — 応答履歴の取得。要件 10.2 の降格をポリシーへ届ける唯一の経路 (P0)

**Contracts**: Service [x] / API [ ] / Event [ ] / Batch [ ] / State [x]

##### Service Interface

```python
from typing import Protocol, Sequence
from datetime import datetime
from dataclasses import dataclass

@dataclass(frozen=True)
class TimingRationale:
    kind: Literal["user_specified", "response_history", "default_rule", "fallback", "quiet_hours_shift"]
    policy_name: str
    detail: str

@dataclass(frozen=True)
class TimingDecision:
    scheduled_at: datetime          # UTC
    rationale: TimingRationale

class TimingPolicy(Protocol):
    name: str
    def decide(
        self,
        topic: ThoughtTopic,
        now: datetime,
        preferences: UserPreferences,
        history: Sequence[ResponseRecord],
    ) -> TimingDecision | None: ...

class TimingPolicyRegistry(Protocol):
    def decide(
        self,
        topic: ThoughtTopic,
        now: datetime,
    ) -> TimingDecision: ...
```

レジストリは `preferences` と `history` を自ら取得し、各ポリシーへ引き渡す。呼び出し側にこれらを要求しないのは、取得元がポリシーの関心事であり、登録・配信の各文脈で重複させないためである。

`history` の引き渡しは要件 10.2 を成立させる唯一の経路である。`ResponseMetricsService` が算出した無応答率をポリシーが受け取れなければ、指標は記録されるだけで誰も消費せず、フィードバックループが閉じない。

- **Preconditions**: `now` は呼び出し側が与える。レジストリおよび各ポリシーは現在時刻を自ら取得しない
- **Postconditions**: 返却される `TimingDecision.scheduled_at` は `now` より後であり、利用者の通知抑止時間帯に含まれない
- **Invariants**: `rationale` は常に非 null。`policy_name` は実際に決定を行ったポリシーを指す
- **Postconditions（要件 10.2）**: `history` に基づき無応答率がしきい値を超える時間帯は、他に選択肢がある限り選ばれない

**Implementation Notes**
- Integration: 登録時（要件 2.1）と繰り延べ時（要件 3.2）の双方から呼ばれる。両者で同じ契約を使う
- Validation: 抑止時間帯の繰り延べ（要件 2.3）は決定後の後処理として適用し、その事実を `quiet_hours_shift` として根拠に追記する
- Risks: ポリシーが増えるほど「なぜこの時刻か」の説明が複雑化する。根拠は機械可読な `kind` と人間可読な `detail` の二層で持つ

---

#### ReminderDispatchService

| Field | Detail |
|-------|--------|
| Intent | 発火時の配信を統率し、日次上限を適用し、無応答を判定する |
| Requirements | 2.7, 3.1, 3.5, 3.6, 7.2, 10.1 |

**Responsibilities & Constraints**
- 発火したトピックについて、配信前に `DispatchBudget` を消費できるか確認する
- **上限に達している場合、配信せずトピックを `Scheduled` に留め、`TimingPolicyRegistry` へ再決定を委ねる。破棄しない**（要件 2.7, 1.5）
- 送信結果の3分岐（成功・レート制限・失敗）をすべて処理し、レート制限は遅延として再スケジュールする（要件 3.5）
- 繰り延べ回数が上限を超えたトピックを `ConfirmRequired` へ遷移させる（要件 3.6）
- 定期実行により、無応答タイムアウトを経過した配信を無応答として確定する（要件 7.2, 10.1）

**Dependencies**
- Inbound: ApschedulerAdapter — 予定時刻の発火、無応答判定の定期実行 (P0)
- Outbound: NotificationComposer (P0), NotificationSender (P0), TimingPolicyRegistry (P0)
- Outbound: DeliveryLogRepository — 配信結果と応答の記録 (P0)

**Contracts**: Service [x] / API [ ] / Event [ ] / Batch [x] / State [ ]

##### Service Interface

```python
@dataclass(frozen=True)
class DispatchBudget:
    daily_limit: int
    consumed_today: int

    @property
    def remaining(self) -> int: ...

@dataclass(frozen=True)
class BudgetExceeded:
    rescheduled_to: datetime
    rationale: TimingRationale

DispatchOutcome = Delivered | Deferred | BudgetExceeded | DeliveryFailed

class ReminderDispatchService(Protocol):
    def dispatch_due(self, now: datetime) -> Sequence[DispatchOutcome]: ...
```

- **Preconditions**: `now` は呼び出し側（スケジューラアダプタ）が与える
- **Postconditions**: 上限超過時、対象トピックは必ず新しい `scheduled_at` を持つ。予定を持たないトピックが生じてはならない
- **Invariants**: 1日あたりの配信数が `daily_limit` を超えない

##### Batch / Job Contract

- **Trigger**: 予定時刻の発火（個別）、および無応答判定の定期実行（一定間隔）
- **Input / validation**: 予定時刻を過ぎた未配信トピック、および無応答タイムアウトを経過した未応答の配信
- **Output / destination**: `delivery_log` への記録と、必要に応じた予定時刻の再決定
- **Idempotency & recovery**: 同一トピックの二重配信を避けるため、配信の記録と状態遷移を同一トランザクションで行う。プロセス再起動後は予定時刻を過ぎたトピックから再開する

**Implementation Notes**
- Integration: 日次上限のカウントは利用者ローカル時刻の日付境界で数える。UTC 日付で数えると利用者の体感と食い違う
- Validation: 上限ちょうど・上限超過・上限未設定の3ケースと、上限超過時にトピックが失われないことを検証する
- Risks: 上限超過による再決定が同じ日に集中すると、翌日へ雪だるま式に繰り越される。再決定は翌日以降へ分散させる

---

### Application / Detection

#### RecurringQuestionDetector

| Field | Detail |
|-------|--------|
| Intent | 同一利用者が規則的な時間帯に繰り返す問いを、根拠付きで抽出する |
| Requirements | 4.1, 4.2, 4.3, 4.4 |

**Responsibilities & Constraints**
- 正規化された `Question` 単位で登録回数と登録時刻の分布を評価する
- しきい値（最小登録回数、時間帯の許容幅、却下の上限回数）は**すべて注入される**。既定値をロジック内に埋め込まない（testing.md）
- 検出結果には必ず `DetectionEvidence`（登録回数、代表時間帯、対象期間）を添える（要件 4.4）
- 却下が上限に達した問いは提示対象から除外する（要件 4.3）

**Dependencies**
- Inbound: NotificationComposer — 対象時間帯の候補取得 (P1)
- Outbound: QuestionRepository — 登録履歴の取得 (P0)
- Outbound: DetectionRepository — 却下・無効化状態の参照 (P0)
- Outbound: Clock (P0)

**Contracts**: Service [x] / API [ ] / Event [ ] / Batch [ ] / State [ ]

##### Service Interface

```python
@dataclass(frozen=True)
class DetectionEvidence:
    occurrence_count: int
    representative_window: TimeWindow   # 利用者ローカル時刻の時間帯
    observed_period: DateRange

@dataclass(frozen=True)
class DetectedQuestion:
    question_id: QuestionId
    text: str
    evidence: DetectionEvidence

class RecurringQuestionDetector(Protocol):
    def detect(
        self,
        user_id: UserId,
        target_time: datetime,
        thresholds: RecurrenceThresholds,
    ) -> Sequence[DetectedQuestion]: ...
```

- **Preconditions**: `target_time` は配信予定時刻。時間帯の一致判定は利用者のローカル時刻で行う
- **Postconditions**: 返却される各要素は `evidence.occurrence_count >= thresholds.min_occurrences` を満たす。抑止された問いを含まない
- **Invariants**: 根拠を伴わない `DetectedQuestion` は生成されない

**Implementation Notes**
- Integration: 空の返却は正常系。組み立て側はこれを前提に動作する
- Validation: 境界値（しきい値ちょうど、その前後）と日付境界をまたぐ時間帯を検証する
- Risks: 正規化が過剰に束ねると無関係な問いが同一視される。利用者が検出結果を無効化できる経路を必須とする（要件 4.4）

#### CommonQuestionDetector（契約のみ・本フェーズ未実装）

| Field | Detail |
|-------|--------|
| Intent | 同一期間に複数利用者が登録した類似の問いを、非識別化して抽出する |
| Requirements | 5.1, 5.2, 5.3, 5.4, 5.5 |

**Responsibilities & Constraints**
- 集計は `Question` 単位の**利用者数**で行い、個々の利用者を特定できる情報を返さない（要件 5.3）
- しきい値未満の問いは返さない（要件 5.4）
- 傾向分析を無効化した利用者のデータを集計対象に含めない（要件 9.3）

**Contracts**: Service [x]

```python
class CommonQuestionDetector(Protocol):
    def detect(
        self,
        period: DateRange,
        min_user_count: int,
        excluded_users: frozenset[UserId],
    ) -> Sequence[DetectedQuestion]: ...
```

**Implementation Notes**
- 本フェーズでは空列を返す実装を置く。単一利用者環境では `min_user_count` を満たしうる母集団が存在しないため、これは仕様上正しい振る舞いである
- この契約を今確定させる理由は、`Question` 単位の集計という前提をデータモデルに残し、後続フェーズでスキーマ移行を不要にするため（`research.md` の Decision 参照）

---

### Application / Composition

#### NotificationComposer

| Field | Detail |
|-------|--------|
| Intent | 通知に載せる項目を選び、主従を区別し、件数と文字数の上限を適用する |
| Requirements | 3.4, 6.1, 6.2, 6.3, 6.4 |

**Responsibilities & Constraints**
- 利用者が自ら登録したトピックを常に先頭に置き、検出された問いはその後に配置する（要件 6.1）
- 各項目に出所（`user_registered` / `recurring_detected` / `common_detected`）を持たせる（要件 6.3）
- 自動組み込みの件数を利用者設定の上限以内に制限する（要件 6.2）。自動組み込みが無効なら検出結果を一切含めない（要件 6.4）
- 同一タイミングの複数トピックを1件の通知にまとめる（要件 3.4）
- 回答リンクトークンを発行し、通知内容に含める（`AnswerLinkIssuer`）
- **通知に載せるのは問い・出所・回答リンクに限る。** 検出根拠・回答履歴・提案の根拠は Web ページが担うため、通知本文へ展開しない（要件 4.4, 7.3, 8.2）
- 上記の役割分担により embed の 6,000 文字上限には通常到達しないが、項目数が多い場合の切り詰め判断はここで行う。Discord 固有の表現への変換はアダプタが行う

**Dependencies**
- Inbound: ReminderDispatchService (P0)
- Outbound: RecurringQuestionDetector (P1), CommonQuestionDetector (P1), SuggestionGenerator (P1)
- Outbound: AnswerLinkIssuer — 回答リンクの発行 (P0)

**Contracts**: Service [x]

##### Service Interface

```python
ItemSource = Literal["user_registered", "recurring_detected", "common_detected"]

@dataclass(frozen=True)
class NotificationItem:
    source: ItemSource
    text: str
    suggestion: Suggestion | None
    evidence: DetectionEvidence | None

@dataclass(frozen=True)
class NotificationContent:
    items: tuple[NotificationItem, ...]   # 先頭が主。順序が意味を持つ
    answer_link: AnswerLink               # Web ページへの入口
    truncated: bool

class NotificationComposer(Protocol):
    def compose(
        self,
        topics: Sequence[ThoughtTopic],
        target_time: datetime,
        limits: ComposeLimits,
    ) -> NotificationContent: ...
```

- **Preconditions**: `topics` は当該タイミングで配信対象となったトピック
- **Postconditions**: `items` の先頭は必ず `user_registered`（`topics` が空でない限り）。`common_detected` を含むのは利用者が受け取りを有効化している場合のみ
- **Invariants**: 自動検出項目の数は `limits.max_detected_items` を超えない

**Implementation Notes**
- Integration: 検出器と提案生成器が空を返しても正常に動作する。要件5 未実装の状態がここで吸収される
- Validation: 文字数上限に達した場合の切り詰めが、利用者登録分ではなく検出分から行われることを検証する
- Risks: 上限適用の順序を誤ると要件 6.1 が破れる。「先に主を確保し、残り枠に従を入れる」順序を守る

---

### Application / Suggestion

#### SuggestionGenerator

| Field | Detail |
|-------|--------|
| Intent | 過去の回答が十分あるときに限り、根拠付きの提案候補を生成する |
| Requirements | 8.1, 8.2, 8.3, 8.4, 8.5 |

**Responsibilities & Constraints**
- 対象の問いに対する回答が既定件数未満なら、**提案を生成しない**（要件 8.3）。これは失敗ではなく正常な結果である
- 提案には根拠となった過去の回答または傾向を添える（要件 8.2）
- 提案は候補として表現し、確定した指示として提示しない（要件 8.4）
- 採否のフィードバックを記録し、以後の生成に用いる（要件 8.5）
- 回答本文を外部サービスへ送出しない。本フェーズの生成はローカルの集計に限る（要件 9.1）

**Contracts**: Service [x]

```python
@dataclass(frozen=True)
class SuggestionBasis:
    answer_ids: tuple[AnswerId, ...]
    summary: str

@dataclass(frozen=True)
class Suggestion:
    text: str
    basis: SuggestionBasis

class SuggestionGenerator(Protocol):
    def generate(
        self,
        question_id: QuestionId,
        min_history: int,
    ) -> Suggestion | None: ...

    def record_feedback(
        self,
        suggestion_id: SuggestionId,
        accepted: bool,
        at: datetime,
    ) -> None: ...
```

- **Postconditions**: 返却が `None` でない場合、`basis.answer_ids` は空でない
- **Invariants**: 根拠を持たない提案は生成されない

**Implementation Notes**
- Integration: モック段階は回答件数が少なく、`None` の返却が常態となる見込み。これを異常として扱わない
- Risks: 提案が断定的な文面になると、思考の代行となり product.md の制約に反する。文面は候補であることが読み取れる形にする

---

### Adapters

#### DiscordWebhookSender

| Field | Detail |
|-------|--------|
| Intent | 通知内容を Discord へ送信する。受信は一切行わない |
| Requirements | 3.1, 3.5 |

**Responsibilities & Constraints**
- `NotificationContent` を Discord のメッセージ表現へ変換する。この変換は本アダプタの専任責務である
- Webhook URL は環境変数から取得し、ログに出力しない
- レート制限: Webhook あたり 30 req/min、チャンネルあたり 5 req/5s。429 応答時は `Retry-After` に従う
- **インタラクションを受信しない。** ボタンを含む表現を用いる場合も、その押下は処理されないため用いない

**Dependencies**
- External: Discord Incoming Webhook — 通知の配信 (P0)
- External: httpx — HTTP クライアント (P0)

**Contracts**: Service [x]

```python
@dataclass(frozen=True)
class SendSuccess:
    delivered_at: datetime

@dataclass(frozen=True)
class SendRateLimited:
    retry_after: timedelta

@dataclass(frozen=True)
class SendFailure:
    reason: str
    retryable: bool

SendResult = SendSuccess | SendRateLimited | SendFailure

class NotificationSender(Protocol):
    def send(self, content: NotificationContent) -> SendResult: ...
```

- **Postconditions**: 例外を送出せず、必ず `SendResult` のいずれかを返す。呼び出し側の分岐を型で強制する
- **Invariants**: 送信の成否にかかわらず、Webhook URL を戻り値やログに含めない

**Implementation Notes**
- Integration: `SendRateLimited` は失敗ではなく遅延。`ReminderDispatchService` が `retry_after` 後に再スケジュールする
- Validation: テストでは実送信を行わない。フェイク実装が送信内容を記録し、テストがそれを検証する（testing.md）
- Risks: Webhook URL を知る者は誰でも当該チャンネルへ投稿できる。リポジトリに含めない運用が唯一の防御である

#### AnswerIntake の実装（WebAnswerIntake / CliAnswerIntake）

| Field | Detail |
|-------|--------|
| Intent | 回答を受け取る。送信経路とは独立し、Web／CLI／将来の Bot が同一契約を実装する |
| Requirements | 7.1, 7.5 |

**Responsibilities & Constraints**
- 保存に失敗した場合、入力内容を保持し再試行できる状態を維持する（要件 7.5）
- 送信アダプタと結合しない。両者が同居した時点で、Bot への移行が困難になる
- 記録の判断はアプリケーション層に置き、アダプタは入出力の変換のみを担う。Web と CLI の2実装が同じ判断を重複して持たないこと

**Contracts**: Service [x]

```python
class AnswerIntake(Protocol):
    def submit(
        self,
        target: TopicId | QuestionId,
        body: str,
        at: datetime,
    ) -> AnswerRecorded | AnswerRejected: ...
```

**Implementation Notes**
- Integration: 後続フェーズで `DiscordBotIntake` を同一契約で追加する。この差し替えでアプリケーション層は変更されない
- Validation: `AnswerRejected` を受けた Web 実装はフォームに入力値を再表示する。CLI 実装は入力を標準出力へ復元する

---

#### LocalWebApp

| Field | Detail |
|-------|--------|
| Intent | LAN 内の端末から回答・履歴閲覧・検出結果の確認を行う面を提供する |
| Requirements | 1.4, 4.4, 7.1, 7.3, 7.4, 7.5, 8.2, 8.4, 8.5, 10.3 |

**Responsibilities & Constraints**
- `0.0.0.0` にバインドし、同一 LAN の端末からの到達を許す。外部公開は行わない
- **すべての回答リンクはトークンを必須とする。** LAN 内の他者が到達しうる以上、トークンのない入口を作らない（要件 9.1）
- ルーティングと入出力変換のみを担い、業務判断をアプリケーション層から引き取らない
- Discord の embed に載せられない情報（検出根拠、回答履歴、提案の根拠）の提示面を担う

**Dependencies**
- Inbound: 利用者のブラウザ (P0)
- Outbound: AnswerRecordingService (P0), RecurringQuestionDetector (P1), SuggestionGenerator (P1), ResponseMetricsService (P2)
- Outbound: AnswerLinkIssuer — トークン検証 (P0)
- External: FastAPI / uvicorn (P0)

**Contracts**: Service [ ] / API [x] / Event [ ] / Batch [ ] / State [ ]

##### API Contract

| Method | Path | Request | Response | Errors |
|--------|------|---------|----------|--------|
| GET | /answer/{token} | — | 問い・検出根拠・提案・回答フォーム | 404 未知のトークン, 410 失効 |
| POST | /answer/{token} | 回答本文 | 記録結果（失敗時は入力を保持して再表示） | 400 空入力, 410 失効, 500 保存失敗 |
| GET | /topics | — | トピック一覧（要件 1.4） | — |
| POST | /topics | 本文・希望時期 | 登録結果 | 400 空入力 |
| GET | /history/{question_id} | — | 回答履歴の時系列（要件 7.3） | 404 |
| POST | /answers/{answer_id}/delete | — | 削除結果（要件 7.4） | 404 |
| GET | /detections | — | 検出結果と根拠（要件 4.4） | — |
| POST | /detections/{id}/suppress | — | 無効化結果（要件 4.3, 4.4） | 404 |
| POST | /suggestions/{id}/feedback | 採否 | 記録結果（要件 8.5） | 404 |
| GET | /metrics | — | 回答率・後回し率・無応答率（要件 10.3） | — |

- **Idempotency**: 同一トークンへの二重 POST は最後の回答で上書きせず、既に回答済みである旨を返す
- **Preconditions**: `/answer/{token}` 以外の画面もトークンまたはローカル設定による到達制御の対象とする

**Implementation Notes**
- Integration: uvicorn の lifespan で APScheduler の `BackgroundScheduler` を起動・停止し、単一プロセスで運用する。SQLite への書き込み主体を1つに保つため、スケジューラを別プロセスに分けない
- Validation: HTTP 層のテストは FastAPI のテストクライアントで行い、業務判断のテストはアプリケーション層に置く
- Risks: LAN 内の他者がトークンを推測または共有リンクから取得しうる。トークンは十分な長さの乱数とし、URL をログに残さない

---

#### AnswerLinkIssuer

| Field | Detail |
|-------|--------|
| Intent | 通知に添える回答リンクのトークンを発行・検証し、到達範囲を制御する |
| Requirements | 7.1, 9.1 |

**Responsibilities & Constraints**
- 通知の組み立て時にトークンを発行し、対象の通知・トピックと紐づける
- 再送時は同一トークンを再利用する。1つの通知に複数の有効な入口を作らない
- 失効条件（回答済み、有効期限）を持ち、失効後のアクセスを 410 として扱う
- **トークンは認証ではない。** 所持者が本人であることの確認手段にすぎず、マルチユーザー化時には認証基盤に置き換わる（Out of Boundary）

**Contracts**: Service [x]

```python
@dataclass(frozen=True)
class AnswerLink:
    token: AnswerToken
    url: str            # http://<LAN-IP>:<port>/answer/<token>

class AnswerLinkIssuer(Protocol):
    def issue(self, delivery_id: DeliveryId, topic_ids: Sequence[TopicId]) -> AnswerLink: ...
    def resolve(self, token: AnswerToken, now: datetime) -> LinkResolved | LinkExpired | LinkUnknown: ...
```

- **Invariants**: 同一 `delivery_id` に対して有効なトークンは高々1つ
- **Postconditions**: `url` のホスト部は設定された LAN アドレスから構成され、実装内に埋め込まれない

**Implementation Notes**
- Integration: `NotificationComposer` が組み立て時に呼ぶ。配信時ではないのは、再送のたびにトークンが変わることを避けるため
- Risks: LAN アドレスは DHCP により変動しうる。固定 IP または名前解決可能なホスト名を設定で与える

## Data Models

### Domain Model

**Aggregates**:
- `ThoughtTopic`（集約ルート）— 登録1件。`ReminderSchedule` と状態を保持する
- `Question` — 正規化により同一視された問いのまとまり。複数の `ThoughtTopic` から参照される
- `Answer` — `ThoughtTopic` と `Question` の双方に紐づく
- `DeliveryLog` — 配信1件と、それに対する応答

**中心的な不変条件**:
- `ThoughtTopic` と `Question` を分離すること。これがないと要件4・8 は文字列完全一致でしか動作しない（`research.md` の Decision 参照）
- 予定時刻は必ず `TimingRationale` と対で保存される（要件 2.4）
- 検出結果は必ず `DetectionEvidence` と対で保存される（要件 4.4）

```mermaid
erDiagram
    USER ||--o{ THOUGHT_TOPIC : registers
    QUESTION ||--o{ THOUGHT_TOPIC : canonicalizes
    THOUGHT_TOPIC ||--o| REMINDER_SCHEDULE : has
    THOUGHT_TOPIC ||--o{ ANSWER : receives
    QUESTION ||--o{ ANSWER : aggregates
    THOUGHT_TOPIC ||--o{ DELIVERY_LOG : appears_in
    QUESTION ||--o{ DETECTION_RESULT : yields
    QUESTION ||--o{ SUGGESTION : informs
```

### Logical Data Model

| Entity | 主な属性 | 備考 |
|--------|----------|------|
| `thought_topic` | id, user_id, body, question_id, status, created_at, desired_period | status は状態遷移図に対応 |
| `question` | id, normalized_text, representative_text, created_at | 正規化の単位 |
| `reminder_schedule` | topic_id, scheduled_at, rationale_kind, rationale_policy, rationale_detail, defer_count | 根拠は必須（要件 2.4, 10.4） |
| `answer` | id, topic_id, question_id, body, answered_at | question_id により問い単位の集計が可能（要件 8.1） |
| `delivery_log` | id, delivered_at, result, response_kind, responded_at, evaluated_at, item_sources | 要件 10.1 の記録単位。`evaluated_at` は無応答判定を行った時刻 |
| `answer_link_token` | token, delivery_id, topic_ids, issued_at, expires_at, consumed_at | 回答リンクの到達制御（要件 9.1）。`delivery_id` ごとに有効なものは高々1つ |
| `detection_result` | id, question_id, user_id, evidence_json, suppressed, created_at | 要件 4.4 の確認・無効化に対応 |
| `suggestion_feedback` | id, suggestion_id, question_id, accepted, at | 要件 8.5 |
| `user_preferences` | user_id, quiet_hours, daily_limit, max_detected_items, auto_include_enabled, common_opt_in, no_response_timeout | 要件 2.3, 2.7, 6.2, 6.4, 7.2, 9.3 |

**Consistency & Integrity**:
- すべての時刻は **UTC で保存**し、提示と時間帯判定のみ利用者ローカル時刻へ変換する（structure.md）
- `user_id` はモック段階では単一の固定値を取るが、**カラムとして最初から持つ**。マルチユーザー化時のスキーマ移行を避けるため
- 利用者データの削除（要件 9.4）は `user_id` を辿って全テーブルから削除できること。回答リンクトークンも削除対象に含める

### Physical Data Model

- SQLite 単一ファイル。APScheduler のジョブストアは同一ファイル内の別テーブルに置く
- インデックス: `thought_topic(user_id, status)`、`reminder_schedule(scheduled_at)`、`answer(question_id, answered_at)`、`delivery_log(delivered_at)`、`answer_link_token(token)`
- Web サーバーとスケジューラを同一プロセスで動かすため、SQLite への書き込み主体は1つに保たれる。別プロセス化する場合は WAL モードとロック競合の再検討が要る
- SQLite 固有機能に依存しない。マルチユーザー化時に PostgreSQL へ移行できる余地を残す（tech.md）

## Error Handling

### Error Strategy

外部との境界（Discord 送信、永続化、回答入力）では例外を送出せず、**型で表現された結果**を返す。呼び出し側の分岐漏れをコンパイル時ではなく型チェッカで検出できるようにする。ドメイン層は不正な状態を作れない構造とし、バリデーションは境界で行う。

### Error Categories and Responses

| 分類 | 事象 | 応答 | 要件 |
|------|------|------|------|
| 入力エラー | 登録内容が空 | 登録せず、入力を保持して再試行可能とする | 1.3 |
| 永続化エラー | トピックの保存失敗 | 未完了を通知し、入力を破棄しない | 1.3 |
| 永続化エラー | 回答の保存失敗 | 未保存を通知し、入力を保持する | 7.5 |
| 外部連携 | Discord 429 | `Retry-After` 後に再送。失敗として扱わない | 3.5 |
| 外部連携 | Discord 5xx / ネットワーク断 | 配信失敗を記録し、次に可能な時点で再送 | 3.5 |
| 業務ロジック | ポリシーが時刻を決定できない | フォールバック時刻を適用し、根拠に記録 | 2.5 |
| 業務ロジック | 提案の根拠が不足 | 提案を付けず問いのみ提示（正常系） | 8.3 |
| 業務ロジック | 繰り延べ上限超過 | 継続可否を利用者に確認 | 3.6 |
| 業務ロジック | 日次上限超過 | 配信せず予定時刻を再決定。トピックは保持する | 2.7, 1.5 |
| 入力エラー | 未知・失効した回答トークン | 404 / 410 を返し、回答を受け付けない | 9.1 |
| 永続化エラー | Web からの回答保存失敗 | 入力をフォームに再表示し、再送信できる状態を保つ | 7.5 |

### Monitoring

- 配信1件ごとに `delivery_log` へ記録する（要件 10.1）。これはモニタリングであると同時にタイミング改善の唯一の入力である
- 再送回数、429 の発生、フォールバック適用の回数をログに残す。フォールバックが常用されている状態は、ポリシー設計の失敗を示す信号として扱う

## Testing Strategy

詳細な方針は steering の `testing.md` に従う。本機能に固有の重点を以下に挙げる。

**Unit Tests**
- `TimingPolicyRegistry`: 明示指定の優先（2.2）、抑止時間帯の繰り延べ（2.3）、決定不能時のフォールバックと根拠記録（2.5）
- `RecurringQuestionDetector`: しきい値の境界値（4.1）、却下上限による抑止（4.3）、日付境界をまたぐ時間帯の一致判定
- `NotificationComposer`: 主従の順序（6.1）、自動組み込みの件数上限（6.2）、無効化時の完全除外（6.4）、文字数上限時の切り詰め対象
- `SuggestionGenerator`: 履歴不足時に `None` を返すこと（8.3）、根拠の非空性（8.2）

**Integration Tests**
- 登録 → 予定時刻の決定 → 通知組み立て → リンク発行 → Web からの回答記録 の一連（SQLite はインメモリの実物、Discord 送信のみフェイク）
- 日次上限に達した状態で発火したトピックが、破棄されず新しい予定時刻を得ること（2.7, 1.5）
- 無応答タイムアウト経過後の定期実行が、当該配信を無応答として確定し、再決定を行うこと（7.2, 10.1）
- 応答履歴に基づき、無応答率の高い時間帯が選ばれなくなること（10.2）。ポリシーへ `history` が届いていることをここで検証する
- トークンなし・未知のトークン・失効済みトークンでの回答が拒否されること（9.1）
- 配信失敗からの再送（3.5）、および 429 の `Retry-After` に従った再スケジュール
- 繰り延べ上限超過による確認状態への遷移（3.6）
- 利用者データ削除が全テーブルに及ぶこと（9.4）

**時刻に関する横断的要件**
- すべてのテストは固定時刻を注入する。実行時刻に依存して結果が変わるテストを許さない
- 反復的な問いの検出は、数週間分の履歴を生成するヘルパで状態を作る。実時間を待たない

**Web 層**
- FastAPI のテストクライアントで HTTP の入出力を検証する。業務判断のテストはアプリケーション層に置き、ここでは重複させない
- 保存失敗時にフォームへ入力が再表示されること（7.5）

**E2E**
- Discord への実送信は自動テストに含めない。手動確認とする
- 実機（LAN 上のスマートフォン）からのリンク到達も手動確認とする

## Security Considerations

- **Webhook URL**: 環境変数からのみ取得する。リポジトリ、steering、ログ、例外メッセージのいずれにも含めない。URL を知る者は当該チャンネルへ任意に投稿できるため、実質的に秘匿値である
- **思考トピックと回答の本文**: 本フェーズでは外部サービスへ送出しない。ローカルの SQLite に留める（要件 9.1）。将来 LLM API を用いる場合、利用者の明示的な有効化を前提とする
- **非識別化**: 共通の問いの集計は `Question` 単位の利用者数のみを扱い、個人を特定できる情報を返さない（要件 5.3, 9.2）
- **回答リンクトークン**: サーバーは `0.0.0.0` にバインドされ、同一 LAN の任意の端末から——公開ホスティングでは不特定の端末から——到達しうる。したがって**トークンのない入口を作らない**。トークンは推測困難な長さの乱数とし、アクセスログに URL を残さない
- **トークンは認証ではない**: 所持者確認にすぎず、リンクを共有した相手は回答できてしまう。マルチユーザー化の際は認証基盤への置き換えが必須であり、この置き換えは Revalidation Trigger に含まれる
- **バインドアドレス**: 公開ホスティング（TLS 終端の背後、`Dockerfile` と `fly.toml`）を範囲に加えた。思考内容がインターネット経由で運ばれることを受け入れる判断であり、要件9 の前提が「信頼できる LAN」から「TLS で保護された経路と推測困難なトークン」へ移った
- **公開網に対して未了の到達制御**: 次の4点は本フェーズで塞いでいない。デモ運用の範囲では受け入れ、継続運用へ移す前に塞ぐ
  - `CONSOLE_TOKEN` を URL クエリで持ち回っている。アクセスログ・Referer・ブラウザ履歴に残る。Cookie へ移すべき
  - `Referrer-Policy` を送っていない。回答ページから外部サイトへ辿ると `/answer/<token>` が Referer として渡る
  - トークンへのレート制限がない。トークン長により現実的な脅威は低いが、制限の不在自体は穴である
  - `Content-Security-Policy` `X-Content-Type-Options` `Strict-Transport-Security` のいずれも未設定
- **予定表の購読 URL**: 環境変数からのみ取得し、ログ・例外メッセージ・`repr` のいずれにも含めない。URL を知る者は利用者の予定を読めるため、実質的に秘匿値である
- **予定表から取る情報の最小化**: 占有区間（開始・終了）のみを保持し、件名・参加者・場所を読まない。通知時刻の決定に要るのは「考える余白があるか」だけであり、取らなければ守るべきデータが増えない
- **削除の完全性**: 要件 9.4 の削除は検出結果と提案フィードバックにも及ぶ。これらは回答から導出された派生データであり、残せば削除が形骸化する

## Performance & Scalability

- 想定負荷は単一利用者・1日あたり数件から数十件の通知。性能上の制約は Discord 側のレート制限のみが実質的な上限となる
- Webhook あたり 30 req/min、チャンネルあたり 5 req/5s。集約配信（要件 3.4）と1日あたり上限（要件 2.7）により、通常運用でこの上限に到達しない
- 反復的な問いの検出は配信のたびに実行される。単一利用者の履歴規模では全件走査で足りるが、`question_id` と登録時刻での絞り込みを前提としたインデックスを置く
- Web サーバーとスケジューラは同一プロセスで動作する。単一利用者の規模では、リクエスト処理がスケジューラの発火を妨げる状況は生じない
- **公開ホスティングでは1インスタンスに固定する。** SQLite への書き込み主体を1つに保つ前提であり、複製すると同じ予定を複数のプロセスが同時に拾って通知が重複する。自動停止も許さない——通知は予定時刻に自ら発火するもので、リクエスト到来を待って起きるのでは間に合わない
- 予定表の取得は時刻決定の経路から外し、スケジューラの巡回（既定30分間隔）で行う。決定の最中にネットワークへ出ると、配信直前の決定がその待ちの分だけ遅れる
- マルチユーザー化時は、共通の問いの検出が全利用者横断の集計となり、性能特性が変わる。その時点で再設計する

## Open Questions

- 既定タイミング決定ポリシーの具体的な規則（要件冒頭の未確定事項）。本設計はポリシーを差し替え可能にすることで判断を先送りしているが、モック稼働に最低1つの既定実装が要る。初期値は「利用者の明示指定 → 抑止時間帯を避けた当日夜 → 翌朝」の段階適用とし、要件10 の応答データで見直す
- 繰り延べ回数の上限、反復検出の最小登録回数、提案に要する最小履歴件数、`no_response_timeout` の初期値。いずれも注入可能とするため設計は変わらないが、モック開始時の値は運用開始前に決める必要がある
- ローカルで動かす場合のホスト指定方法。DHCP による LAN アドレスの変動を、固定 IP・ホスト名・mDNS のいずれで吸収するか。公開ホスティングでは実行環境が割り当てるホスト名で解消する
- 予定表の「考える余白」（`thinking_window`、初期値30分）の妥当な長さ。短すぎれば予定の直前に通知が出て考えられず、長すぎれば空きが見つからず不必要にずれる。要件10 の応答データで見直す
- 終日予定をその日の全占有として扱う判断の妥当性。休暇の終日予定は、むしろ考える余白が多い日でありうる
