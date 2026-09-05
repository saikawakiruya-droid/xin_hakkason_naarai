"""ドメインの値オブジェクト。

振る舞いを持たないデータのみを置く。組み立てや送信の判断は上位の層が担う。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Literal

ItemSource = Literal["user_registered", "recurring_detected", "common_detected"]

RationaleKind = Literal[
    "user_specified",
    "response_history",
    "default_rule",
    "fallback",
    "quiet_hours_shift",
    # 予定表が埋まっていたため空きへずらした場合。抑止時間帯と併せてずらした
    # ときは両方が起きた事実を残す（要件 2.4 は「なぜこの時刻か」を要求する）
    "calendar_shift",
    "quiet_hours_and_calendar_shift",
    # 配信の都合で時刻が決まった場合。ポリシーの判断ではないことを区別する
    "budget_exceeded",
    "retry_backoff",
    "deferred",
]

ResponseKind = Literal["answered", "deferred", "no_response"]


@dataclass(frozen=True)
class TimingRationale:
    """予定時刻が選ばれた理由（要件 2.4, 10.4）。

    機械可読な `kind` と人間可読な `detail` の二層で持つ。ポリシーが増えるほど
    「なぜこの時刻か」の説明は複雑になるため、集計用と説明用を分けておく。
    """

    kind: RationaleKind
    policy_name: str
    detail: str


@dataclass(frozen=True)
class SendSuccess:
    delivered_at: datetime


@dataclass(frozen=True)
class SendRateLimited:
    """レート制限。失敗ではなく遅延として扱う（要件 3.5）。"""

    retry_after: timedelta


@dataclass(frozen=True)
class SendFailure:
    reason: str
    retryable: bool


SendResult = SendSuccess | SendRateLimited | SendFailure


@dataclass(frozen=True)
class QuestionRef:
    """正規化により同一視された問いのまとまりへの参照。

    個々の登録（思考トピック）とは別の概念として持つ。この分離がないと、
    反復の検出（要件 4.1）も回答履歴からの提案（要件 8.1）も、文字列の
    完全一致でしか動作しない（research.md の Decision）。

    `representative_text` は正規形ではなく人間が読める表記を保つ。利用者へ
    検出根拠を示す際（要件 4.4）に正規形を見せても意味が伝わらないため。
    """

    id: str
    normalized_text: str
    representative_text: str
    created_at: datetime | None = None


@dataclass(frozen=True)
class TimingDecision:
    """予定時刻とその根拠の対。

    根拠を任意にしていないのは要件 2.4 と 10.4 の帰結。タイミングの決定方法が
    未確定のまま運用を始める以上、根拠の記録が唯一の改善手段である。
    型の上では `None` を渡せてしまうため、レジストリが不変条件として検査する。
    """

    scheduled_at: datetime
    rationale: TimingRationale


@dataclass(frozen=True)
class ResponseRecord:
    """1件の配信に対する応答（要件 10.1）。

    タイミング決定ポリシーへ渡す入力であり、要件 10.2 の降格を成立させる
    唯一の経路である。指標が記録されるだけで誰も消費しなければ、
    フィードバックループは閉じない。
    """

    delivery_id: str
    delivered_at: datetime
    kind: ResponseKind | None
    responded_at: datetime | None

    @property
    def latency(self) -> timedelta | None:
        """応答までの経過時間。無応答では確定しない。"""
        if self.responded_at is None:
            return None
        return self.responded_at - self.delivered_at


@dataclass(frozen=True)
class ScheduleOverride:
    """利用者による予定時刻の変更1件（要件 2.6）。"""

    id: str
    user_id: str
    topic_id: str
    previous_at: datetime
    new_at: datetime
    at: datetime


@dataclass(frozen=True)
class AnswerLinkToken:
    """回答リンクの到達制御に用いるトークン（要件 9.1）。

    1つの配信に対して有効なものは高々1つ。`consumed_at` と `expires_at` の
    いずれかが立てば失効とする。
    """

    token: str
    user_id: str
    delivery_id: str
    topic_ids: tuple[str, ...]
    issued_at: datetime
    expires_at: datetime
    consumed_at: datetime | None = None


@dataclass(frozen=True)
class AnswerLink:
    """通知に載せる回答ページへの入口。

    URL のホスト部は設定から構成される。ドメインが LAN アドレスを知らないため、
    ここでは組み立て済みの文字列として受け取る。
    """

    token: str
    url: str


@dataclass(frozen=True)
class DetectionEvidence:
    """検出の根拠（要件 4.4）。

    根拠を持たない検出結果は不完全とみなす。利用者が検出の理由を確認し、
    無効化できることが要件だからである。
    """

    occurrence_count: int
    representative_local_hour: int
    period_start: datetime
    period_end: datetime


@dataclass(frozen=True)
class SuggestionBasis:
    """提案の根拠となった過去の回答（要件 8.2）。"""

    answer_ids: tuple[str, ...]
    summary: str


@dataclass(frozen=True)
class Suggestion:
    """過去の回答から導いた候補（要件 8.1, 8.4）。

    確定した指示ではなく候補である。断定すると思考の代行になり、
    本プロダクトの価値そのものを損なう（product.md の制約）。
    """

    id: str
    question_id: str
    # 画面に出す言い回し。問いかけの形をとる（要件 8.4: 断定しない）
    text: str
    # 提案している回答そのもの。採用したときに記録されるのはこちらである。
    # `text` を記録すると、次回の候補がその言い回しを元に作られて入れ子になり、
    # 回答履歴が「候補の履歴」に化ける
    answer_body: str
    basis: SuggestionBasis


@dataclass(frozen=True)
class NotificationItem:
    """通知に載せる項目1件。

    `source` は要件 6.3 が求める出所の識別。利用者自身の登録と自動検出を
    見分けられなければ、通知の主役が誰の意図なのかが利用者に伝わらない。
    """

    source: ItemSource
    text: str
    topic_id: str | None = None
    question_id: str | None = None
    suggestion: Suggestion | None = None
    evidence: DetectionEvidence | None = None


@dataclass(frozen=True)
class NotificationContent:
    """送信先に依存しない通知の中間表現。

    Discord のメッセージ形式へ変換するのはアダプタの責務である
    （steering: structure.md）。`items` の順序は意味を持ち、先頭が主である。
    """

    items: tuple[NotificationItem, ...]
    answer_link: AnswerLink
    truncated: bool = False

    @property
    def user_items(self) -> tuple[NotificationItem, ...]:
        return tuple(i for i in self.items if i.source == "user_registered")

    @property
    def detected_items(self) -> tuple[NotificationItem, ...]:
        return tuple(i for i in self.items if i.source != "user_registered")


@dataclass(frozen=True)
class DetectedQuestion:
    """検出された問い。根拠を伴わないものは生成されない（要件 4.4）。"""

    question_id: str
    text: str
    evidence: DetectionEvidence


@dataclass(frozen=True)
class RecurrenceThresholds:
    """反復の検出に用いるしきい値（要件 4.1, 4.3）。

    すべて外部から与える。運用データで調整する前提の値であり、判定内に
    埋め込むと調整のたびにテストが壊れる（steering: testing.md）。
    """

    min_occurrences: int
    window_tolerance_hours: int
    max_rejections: int
    lookback: timedelta


# 配信1件の結末。`delivered` のみを1日あたりの上限の計数対象とする
DeliveryResult = Literal["delivered", "rate_limited", "failed"]


@dataclass(frozen=True)
class DeliveryRecord:
    """配信1件と、それに対する応答（要件 10.1）。

    `delivered_at` は送信を試みた時刻である。失敗した試行も残すのは要件 3.5 が
    配信失敗の記録を求めるためで、成功したかどうかは `result` が持つ。
    """

    id: str
    user_id: str
    delivered_at: datetime
    result: DeliveryResult
    item_sources: tuple[ItemSource, ...]
    topic_ids: tuple[str, ...] = ()
    response_kind: ResponseKind | None = None
    responded_at: datetime | None = None
    evaluated_at: datetime | None = None


@dataclass(frozen=True)
class Answer:
    """回答1件。

    `question_id` を持つのは、問い単位で履歴を集計するため（要件 7.3, 8.1）。
    トピックにだけ紐づけると、同じ問いを別々に登録した回答が繋がらない。
    """

    id: str
    user_id: str
    topic_id: str
    question_id: str | None
    body: str
    answered_at: datetime


@dataclass(frozen=True)
class DetectionRecord:
    """検出結果1件と、その根拠（要件 4.4）。

    `suppressed` は利用者による無効化。検出をやり直しても復活しないよう、
    検出結果そのものに持たせる（要件 4.3）。
    """

    id: str
    user_id: str
    question_id: str
    evidence: DetectionEvidence
    suppressed: bool
    created_at: datetime
    # 却下された回数。上限との比較は検出側が行う。ここにしきい値を持たせると
    # 運用で調整するたびに保存済みの判定が食い違う
    rejection_count: int = 0


@dataclass(frozen=True)
class SuggestionFeedbackRecord:
    """提案の採否1件（要件 8.5）。"""

    id: str
    user_id: str
    suggestion_id: str
    question_id: str
    accepted: bool
    at: datetime
