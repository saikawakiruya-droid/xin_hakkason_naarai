"""永続化スキーマ。

方針（design.md / steering: structure.md）:
- すべての時刻を UTC で保存し、読み出し時もタイムゾーン付きで返す
- 予定時刻は決定根拠と、検出結果は検出根拠と、同じ行に保持する
- 利用者所有のテーブルは利用者識別列を持つ。単一利用者のモックでも
  マルチユーザー化時のスキーマ移行を避けるため最初から持たせる
- `question` は例外で利用者識別列を持たない。要件 5.1 が問いごとの
  利用者数を数えるため、問いを特定の利用者に紐づけると成立しない
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import Boolean, DateTime, ForeignKey, Integer, String, Text, TypeDecorator
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class UtcDateTime(TypeDecorator):
    """タイムゾーン付きの時刻のみを受け付け、UTC で往復させる型。

    SQLite はタイムゾーンを保持しないため、naive な値をそのまま通すと
    保存時と読み出し時で意味が変わる。時刻依存の判断が中核である本システムでは
    この曖昧さが致命的になるので、境界で弾く。
    """

    impl = DateTime
    cache_ok = True

    def process_bind_param(self, value: datetime | None, dialect: Any) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None:
            raise ValueError(
                "naive な datetime は保存できない。タイムゾーン付きで渡すこと"
            )
        return value.astimezone(UTC).replace(tzinfo=None)

    def process_result_value(self, value: datetime | None, dialect: Any) -> datetime | None:
        if value is None:
            return None
        return value.replace(tzinfo=UTC)


class Base(DeclarativeBase):
    pass


class Question(Base):
    """正規化により同一視された問いのまとまり。

    個々の登録（ThoughtTopic）とは別の概念。この分離がないと、反復の検出も
    回答履歴からの提案も、文字列の完全一致でしか動作しない。
    """

    __tablename__ = "question"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    normalized_text: Mapped[str] = mapped_column(Text, nullable=False, index=True)
    representative_text: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime | None] = mapped_column(UtcDateTime, nullable=True)


class ThoughtTopic(Base):
    """利用者の登録1件。"""

    __tablename__ = "thought_topic"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    user_id: Mapped[str] = mapped_column(String, nullable=False, index=True)
    body: Mapped[str] = mapped_column(Text, nullable=False)
    question_id: Mapped[str | None] = mapped_column(ForeignKey("question.id"), nullable=True)
    status: Mapped[str] = mapped_column(String, nullable=False, index=True)
    created_at: Mapped[datetime] = mapped_column(UtcDateTime, nullable=False)
    desired_period: Mapped[str | None] = mapped_column(String, nullable=True)


class ReminderSchedule(Base):
    """再通知の予定と、その時刻が選ばれた根拠。

    根拠列を NOT NULL にしているのは要件 2.4 と 10.4 の帰結。タイミングの
    決定方法が未確定のまま運用を始める以上、根拠の記録が唯一の改善手段になる。
    """

    __tablename__ = "reminder_schedule"

    topic_id: Mapped[str] = mapped_column(ForeignKey("thought_topic.id"), primary_key=True)
    user_id: Mapped[str] = mapped_column(String, nullable=False, index=True)
    scheduled_at: Mapped[datetime] = mapped_column(UtcDateTime, nullable=False, index=True)
    rationale_kind: Mapped[str] = mapped_column(String, nullable=False)
    rationale_policy: Mapped[str] = mapped_column(String, nullable=False)
    rationale_detail: Mapped[str] = mapped_column(Text, nullable=False)
    defer_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # 再送時に同じ回答リンクを使い回すための、未完了の配信識別子。
    # これがないと再送のたびに新しいトークンが発行され、1つの通知に
    # 複数の有効な入口が生まれる（要件 9.1 / design.md: AnswerLinkIssuer）
    pending_delivery_id: Mapped[str | None] = mapped_column(String, nullable=True)


class Answer(Base):
    """回答。問いのまとまりにも紐づけ、問い単位で履歴を集計できるようにする。"""

    __tablename__ = "answer"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    user_id: Mapped[str] = mapped_column(String, nullable=False, index=True)
    topic_id: Mapped[str] = mapped_column(ForeignKey("thought_topic.id"), nullable=False)
    question_id: Mapped[str | None] = mapped_column(ForeignKey("question.id"), nullable=True, index=True)
    body: Mapped[str] = mapped_column(Text, nullable=False)
    answered_at: Mapped[datetime] = mapped_column(UtcDateTime, nullable=False, index=True)


class DeliveryLog(Base):
    """配信1件と、それに対する応答。要件 10.1 の記録単位。

    `evaluated_at` は無応答判定を行った時刻で、`responded_at` とは別物。
    無応答は観測できる事象ではなくタイムアウトによる確定であるため、
    「いつ判定したか」を残さないと指標を後から解釈できない。
    """

    __tablename__ = "delivery_log"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    user_id: Mapped[str] = mapped_column(String, nullable=False, index=True)
    delivered_at: Mapped[datetime] = mapped_column(UtcDateTime, nullable=False, index=True)
    result: Mapped[str] = mapped_column(String, nullable=False)
    response_kind: Mapped[str | None] = mapped_column(String, nullable=True)
    responded_at: Mapped[datetime | None] = mapped_column(UtcDateTime, nullable=True)
    evaluated_at: Mapped[datetime | None] = mapped_column(UtcDateTime, nullable=True)
    item_sources: Mapped[str] = mapped_column(Text, nullable=False)
    topic_ids: Mapped[str] = mapped_column(Text, nullable=False, default="")


class DetectionResult(Base):
    """検出された問いと、その検出根拠。"""

    __tablename__ = "detection_result"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    user_id: Mapped[str] = mapped_column(String, nullable=False, index=True)
    question_id: Mapped[str] = mapped_column(ForeignKey("question.id"), nullable=False, index=True)
    evidence: Mapped[str] = mapped_column(Text, nullable=False)
    suppressed: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    # 要件 4.3: 却下の蓄積。上限との比較は検出側が行う（しきい値を持たせない）
    rejection_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[datetime] = mapped_column(UtcDateTime, nullable=False)


class SuggestionFeedback(Base):
    """提案の採否。以後の提案生成の入力となる（要件 8.5）。"""

    __tablename__ = "suggestion_feedback"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    user_id: Mapped[str] = mapped_column(String, nullable=False, index=True)
    suggestion_id: Mapped[str] = mapped_column(String, nullable=False)
    question_id: Mapped[str] = mapped_column(ForeignKey("question.id"), nullable=False)
    accepted: Mapped[bool] = mapped_column(Boolean, nullable=False)
    at: Mapped[datetime] = mapped_column(UtcDateTime, nullable=False)


class AnswerLinkToken(Base):
    """回答リンクの到達制御（要件 9.1）。

    サーバーは LAN 内の任意の端末から到達しうるため、トークンのない入口を作らない。
    ひとつの配信に対して有効なトークンは高々1つ。
    """

    __tablename__ = "answer_link_token"

    token: Mapped[str] = mapped_column(String, primary_key=True)
    user_id: Mapped[str] = mapped_column(String, nullable=False, index=True)
    delivery_id: Mapped[str] = mapped_column(ForeignKey("delivery_log.id"), nullable=False, unique=True)
    topic_ids: Mapped[str] = mapped_column(Text, nullable=False)
    issued_at: Mapped[datetime] = mapped_column(UtcDateTime, nullable=False)
    expires_at: Mapped[datetime] = mapped_column(UtcDateTime, nullable=False)
    consumed_at: Mapped[datetime | None] = mapped_column(UtcDateTime, nullable=True)


class UserPreferences(Base):
    """しきい値と設定の保持。

    判定側に既定値を埋め込まないための置き場。運用データで動かす前提の値を
    実装内に固定すると、しきい値を変えるたびにテストが壊れる（steering: testing.md）。
    """

    __tablename__ = "user_preferences"

    user_id: Mapped[str] = mapped_column(String, primary_key=True)
    quiet_hours: Mapped[str | None] = mapped_column(String, nullable=True)
    daily_limit: Mapped[int] = mapped_column(Integer, nullable=False)
    max_detected_items: Mapped[int] = mapped_column(Integer, nullable=False)
    auto_include_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    common_opt_in: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    no_response_timeout_seconds: Mapped[int] = mapped_column(Integer, nullable=False)


class ScheduleOverride(Base):
    """利用者が予定時刻を変更した記録（要件 2.6）。

    採用するだけでなく残すのは、変更が「以後のタイミング決定における入力」だから。
    利用者が繰り返し同じ方向へ直している事実は、ポリシーを選び直すための
    一次データであり、捨てると要件2 の「運用データで決める」戦略が成立しない。
    """

    __tablename__ = "schedule_override"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    user_id: Mapped[str] = mapped_column(String, nullable=False, index=True)
    topic_id: Mapped[str] = mapped_column(ForeignKey("thought_topic.id"), nullable=False, index=True)
    previous_at: Mapped[datetime] = mapped_column(UtcDateTime, nullable=False)
    new_at: Mapped[datetime] = mapped_column(UtcDateTime, nullable=False)
    at: Mapped[datetime] = mapped_column(UtcDateTime, nullable=False, index=True)
