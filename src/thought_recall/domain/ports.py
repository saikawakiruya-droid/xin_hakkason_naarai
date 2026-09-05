"""ドメインが外界に期待する契約。

実装はアダプタ層に置く。ドメインとアプリケーションはこの層より外を知らない。
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime, tzinfo
from typing import Protocol, TypeVar, runtime_checkable

from thought_recall.domain.entities import ReminderSchedule, ThoughtTopic
from thought_recall.domain.preferences import UserPreferences
from thought_recall.domain.values import (
    Answer,
    AnswerLinkToken,
    DeliveryRecord,
    DetectionRecord,
    QuestionRef,
    ResponseRecord,
    ScheduleOverride,
    SendResult,
    SuggestionFeedbackRecord,
)


class Clock(Protocol):
    """現在時刻の供給元。

    ドメイン層とポリシー層が現在時刻を自ら取得しないための境界。
    これを注入可能にしておかないと、本システムの中核である時刻依存の判断を
    決定論的に検証できない（steering: testing.md）。
    """

    def now(self) -> datetime:
        """タイムゾーン付きの現在時刻を UTC で返す。"""
        ...

    def to_local(self, moment: datetime, timezone: tzinfo) -> datetime:
        """UTC の時刻を利用者のローカル時刻へ変換する。

        時間帯の判断は必ずローカル時刻で行う（要件 2.3, 10.2）。
        """
        ...


class BusyCalendar(Protocol):
    """利用者の予定表のうち「埋まっている時間」だけを見る口。

    件名も参加者も返さない。必要なのは「その瞬間に考える余白があるか」だけで、
    予定の中身は本システムの判断に一切寄与しない。取らないと決めておけば、
    考えごとの本文と同じ管理下に置くべきデータが増えない（要件 9.1）。

    実装は取得の失敗を例外にせず「空」として扱う。予定表が引けないことは
    通知を止める理由にならない（design.md: CalendarBusyLookup）。
    """

    def busy_between(
        self, start: datetime, end: datetime
    ) -> Sequence[tuple[datetime, datetime]]:
        """`start` 以上 `end` 未満に重なる予定の占有区間を UTC で返す。"""
        ...


ContentT_contra = TypeVar("ContentT_contra", contravariant=True)


class NotificationSender(Protocol[ContentT_contra]):
    """通知の送信口。**送信専用**。

    受信を持たせないのは Discord Webhook の制約をそのまま責務分割に写したもの。
    Webhook はインタラクションを受け取れないため、回答の受信は別のポートが担う。
    """

    def send(self, content: ContentT_contra) -> SendResult:
        """送信する。例外を送出せず、必ず結果を返して呼び出し側の分岐を型で強制する。"""
        ...


class QuestionStore(Protocol):
    """問いのまとまりの出入り口。

    アプリケーション層が SQLAlchemy を知らずに同一視を行えるようにするための境界。
    """

    def get(self, question_id: str) -> QuestionRef | None: ...

    def find_by_normalized_text(self, normalized_text: str) -> QuestionRef | None:
        """正規形の完全一致で引く。索引の効く高速経路。"""
        ...

    def list_all(self) -> Sequence[QuestionRef]:
        """類似判定の候補。まとまりは登録ごとではなく問いごとに増えるため件数は伸びにくい。"""
        ...

    def add(self, question: QuestionRef) -> QuestionRef: ...


class UserPreferencesStore(Protocol):
    """利用者設定の出入り口。

    `get` は未設定を `None` で返し、`require` は失敗として送出する。判定側が
    既定値で代替する余地を残さないため、しきい値を要する経路は `require` を使う。
    """

    def get(self, user_id: str) -> UserPreferences | None: ...

    def require(self, user_id: str) -> UserPreferences: ...

    def save(self, preferences: UserPreferences) -> UserPreferences: ...


class ThoughtTopicStore(Protocol):
    """思考トピックの出入り口。"""

    def add(self, topic: ThoughtTopic) -> ThoughtTopic: ...

    def get(self, topic_id: str) -> ThoughtTopic | None: ...

    def list_for_user(self, user_id: str) -> Sequence[ThoughtTopic]:
        """登録順の一覧（要件 1.4）。終了したトピックも含む。"""
        ...

    def list_awaiting_reminder(self, user_id: str) -> Sequence[ThoughtTopic]:
        """要件 1.5: 未回答かつ終了されていないトピック。"""
        ...

    def update(self, topic: ThoughtTopic) -> ThoughtTopic: ...

    def delete(self, topic_id: str) -> None: ...


class ReminderScheduleStore(Protocol):
    """再通知予定の出入り口。予定と根拠は常に対で扱う。"""

    def get(self, topic_id: str) -> ReminderSchedule | None: ...

    def save(self, schedule: ReminderSchedule) -> ReminderSchedule:
        """予定を保存する。既存の繰り延べ回数は保持する。"""
        ...

    def list_due(self, now: datetime) -> Sequence[ReminderSchedule]:
        """予定時刻に到達した予定。プロセス再起動後の再開にも用いる。"""
        ...

    def increment_defer_count(self, topic_id: str) -> int: ...

    def reset_defer_count(self, topic_id: str) -> None: ...

    def delete(self, topic_id: str) -> None: ...


class ResponseHistoryStore(Protocol):
    """応答履歴の読み出し口。要件 10.2 の降格をポリシーへ届ける経路。"""

    def list_for_user(self, user_id: str) -> Sequence[ResponseRecord]: ...


class ScheduleOverrideStore(Protocol):
    """予定時刻の変更履歴の出入り口（要件 2.6）。"""

    def add(self, override: ScheduleOverride) -> ScheduleOverride: ...

    def list_for_user(self, user_id: str) -> Sequence[ScheduleOverride]: ...

    def list_for_topic(self, topic_id: str) -> Sequence[ScheduleOverride]: ...


class AnswerLinkTokenStore(Protocol):
    """回答リンクトークンの出入り口。"""

    def get(self, token: str) -> AnswerLinkToken | None: ...

    def find_by_delivery(self, delivery_id: str) -> AnswerLinkToken | None:
        """配信に紐づく既存のトークン。再送時の使い回しに用いる。"""
        ...

    def add(self, token: AnswerLinkToken) -> AnswerLinkToken: ...

    def mark_consumed(self, token: str, at: datetime) -> bool:
        """回答済みとして失効させる。未知のトークンでは False。"""
        ...


class DeliveryLogStore(Protocol):
    """配信記録の出入り口（要件 10.1）。"""

    def add(self, record: DeliveryRecord) -> DeliveryRecord: ...

    def record_attempt(self, record: DeliveryRecord) -> DeliveryRecord:
        """配信の試行。同一識別子での再送は上書きし、行を増やさない。"""
        ...

    def get(self, delivery_id: str) -> DeliveryRecord | None: ...

    def list_for_user(self, user_id: str) -> Sequence[DeliveryRecord]: ...

    def count_delivered_between(
        self, user_id: str, start: datetime, end: datetime
    ) -> int:
        """区間内に成功した配信の件数。要件 2.7 の上限判定に用いる。

        区間は呼び出し側が利用者ローカル時刻の日付境界から作る。UTC 日付で
        数えると利用者の体感と食い違う。
        """
        ...

    def list_awaiting_response(self, user_id: str) -> Sequence[DeliveryRecord]:
        """応答種別が未確定の配信。無応答の確定（要件 7.2）に用いる。"""
        ...

    def users_with_awaiting_response(self) -> Sequence[str]:
        """未応答の配信を抱える利用者。無応答判定の定期実行の入口。"""
        ...

    def record_response(
        self,
        delivery_id: str,
        kind: str,
        responded_at: datetime | None,
        evaluated_at: datetime | None,
    ) -> DeliveryRecord | None: ...


class AnswerStore(Protocol):
    """回答の出入り口。"""

    def add(self, answer: Answer) -> Answer: ...

    def get(self, answer_id: str) -> Answer | None: ...

    def list_for_question(self, question_id: str) -> Sequence[Answer]:
        """問いごとの回答を時系列で返す（要件 7.3）。"""
        ...

    def list_for_user(self, user_id: str) -> Sequence[Answer]: ...

    def count_for_question(self, question_id: str) -> int:
        """提案の生成に足る履歴があるかの判定に用いる（要件 8.1, 8.3）。"""
        ...

    def delete(self, answer_id: str) -> bool:
        """要件 7.4: 利用者が指定した回答を記録から削除する。"""
        ...


class DetectionStore(Protocol):
    """検出結果の出入り口（要件 4.3, 4.4）。"""

    def save(self, record: DetectionRecord) -> DetectionRecord: ...

    def get(self, detection_id: str) -> DetectionRecord | None: ...

    def find_for_question(
        self, user_id: str, question_id: str
    ) -> DetectionRecord | None: ...

    def list_for_user(
        self, user_id: str, *, include_suppressed: bool = False
    ) -> Sequence[DetectionRecord]: ...

    def increment_rejection(self, detection_id: str) -> int:
        """却下を1回数える。上限との比較は検出側が行う。"""
        ...

    def suppress(self, detection_id: str) -> DetectionRecord | None:
        """利用者が無効化する。以後の自動提示から除外される。"""
        ...

    def suppressed_question_ids(self, user_id: str) -> set[str]: ...


class SuggestionFeedbackStore(Protocol):
    """提案の採否の出入り口（要件 8.5）。"""

    def add(self, record: SuggestionFeedbackRecord) -> SuggestionFeedbackRecord: ...

    def list_for_user(self, user_id: str) -> Sequence[SuggestionFeedbackRecord]: ...

    def list_for_question(
        self, question_id: str
    ) -> Sequence[SuggestionFeedbackRecord]: ...

    def rejected_suggestion_ids(self, question_id: str) -> set[str]:
        """却下された提案。以後の生成から外すために参照する。"""
        ...


@runtime_checkable
class AnswerIntake(Protocol):
    """回答を受け取る口。**送信経路とは独立している。**

    Discord Incoming Webhook はインタラクションを受け取れないため、受信は
    段階的に差し替わる（モック: ローカル Web、次段階: Discord Bot）。
    この契約を置く目的は、その差し替えでアプリケーション層を変えずに
    済ませることにある。

    返すのは記録の結果であって、経路ごとの表現ではない。HTML も終了コードも
    ここでは扱わない。変換は各実装が自分の外側で行う。
    """

    def submit(self, *, target: str, body: str, at: datetime) -> object:
        """`target` への回答を記録し、成否を結果として返す。

        例外を送出しない。要件 7.5 は保存に失敗しても入力を保持することを
        求めており、拒否の結果が入力を持ち帰る。
        """
        ...
