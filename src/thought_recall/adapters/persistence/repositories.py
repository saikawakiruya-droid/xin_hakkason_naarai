"""リポジトリ。

この層は永続化の出入りのみを担い、業務上の判断を持たない。
判断はアプリケーション層に置く（steering: structure.md）。
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from datetime import datetime, timedelta
from typing import Generic, TypeVar

from sqlalchemy import func, select

from thought_recall.adapters.persistence.database import Database
from thought_recall.adapters.persistence.models import (
    Answer,
    AnswerLinkToken,
    Base,
    DeliveryLog,
    DetectionResult,
    Question,
    ReminderSchedule,
    ScheduleOverride,
    SuggestionFeedback,
    ThoughtTopic,
)
from thought_recall.adapters.persistence.models import (
    UserPreferences as UserPreferencesRow,
)
from thought_recall.domain.entities import TERMINAL_STATUSES, TopicStatus
from thought_recall.domain.entities import ReminderSchedule as ReminderScheduleEntity
from thought_recall.domain.entities import ThoughtTopic as ThoughtTopicEntity
from thought_recall.domain.preferences import (
    PreferencesNotConfigured,
    QuietHours,
    UserPreferences,
)
from thought_recall.domain.values import Answer as AnswerValue
from thought_recall.domain.values import AnswerLinkToken as AnswerLinkTokenValue
from thought_recall.domain.values import (
    DeliveryRecord,
    DetectionEvidence,
    QuestionRef,
    ResponseRecord,
    TimingRationale,
)
from thought_recall.domain.values import DetectionRecord as DetectionRecordValue
from thought_recall.domain.values import ScheduleOverride as ScheduleOverrideValue
from thought_recall.domain.values import (
    SuggestionFeedbackRecord as SuggestionFeedbackValue,
)

T = TypeVar("T", bound=Base)


class SqlRepository(Generic[T]):
    model: type[T]

    def __init__(self, database: Database) -> None:
        self._database = database

    def add(self, entity: T) -> T:
        with self._database.session() as session:
            session.add(entity)
            session.commit()
            return entity

    def get(self, identifier: str) -> T | None:
        with self._database.session() as session:
            return session.get(self.model, identifier)


class QuestionRepository(SqlRepository[Question]):
    model = Question

    def find_by_normalized_text(self, normalized_text: str) -> Question | None:
        with self._database.session() as session:
            stmt = select(Question).where(Question.normalized_text == normalized_text)
            return session.scalars(stmt).first()


class ThoughtTopicRepository(SqlRepository[ThoughtTopic]):
    model = ThoughtTopic

    def list_for_user(self, user_id: str) -> Sequence[ThoughtTopic]:
        with self._database.session() as session:
            stmt = (
                select(ThoughtTopic)
                .where(ThoughtTopic.user_id == user_id)
                .order_by(ThoughtTopic.created_at)
            )
            return list(session.scalars(stmt))


class AnswerRepository(SqlRepository[Answer]):
    model = Answer

    def list_for_question(self, question_id: str) -> Sequence[Answer]:
        with self._database.session() as session:
            stmt = (
                select(Answer)
                .where(Answer.question_id == question_id)
                .order_by(Answer.answered_at)
            )
            return list(session.scalars(stmt))


class SqlQuestionStore:
    """`QuestionStore` の SQLAlchemy 実装。

    アプリケーション層へは ORM の行ではなく `QuestionRef` を返す。行を渡すと
    セッションの生存期間が呼び出し側へ漏れ、依存の向きが外から内へ反転する。
    """

    def __init__(self, database: Database) -> None:
        self._database = database

    @staticmethod
    def _to_ref(row: Question) -> QuestionRef:
        return QuestionRef(
            id=row.id,
            normalized_text=row.normalized_text,
            representative_text=row.representative_text,
            created_at=row.created_at,
        )

    def get(self, question_id: str) -> QuestionRef | None:
        with self._database.session() as session:
            row = session.get(Question, question_id)
            return self._to_ref(row) if row is not None else None

    def find_by_normalized_text(self, normalized_text: str) -> QuestionRef | None:
        with self._database.session() as session:
            stmt = select(Question).where(Question.normalized_text == normalized_text)
            row = session.scalars(stmt).first()
            return self._to_ref(row) if row is not None else None

    def list_all(self) -> Sequence[QuestionRef]:
        with self._database.session() as session:
            stmt = select(Question).order_by(Question.id)
            return [self._to_ref(row) for row in session.scalars(stmt)]

    def add(self, question: QuestionRef) -> QuestionRef:
        with self._database.session() as session:
            session.add(
                Question(
                    id=question.id,
                    normalized_text=question.normalized_text,
                    representative_text=question.representative_text,
                    created_at=question.created_at,
                )
            )
            session.commit()
        return question


class SqlUserPreferencesStore:
    """`UserPreferencesStore` の SQLAlchemy 実装。

    抑止時間帯は行では文字列、ドメインでは `QuietHours` として扱う。SQLite に
    時刻範囲の型がないための変換であり、この読み替えをここに閉じ込める。
    無応答までの経過時間も同様に、行では秒、ドメインでは `timedelta` とする。
    """

    def __init__(self, database: Database) -> None:
        self._database = database

    @staticmethod
    def _to_domain(row: UserPreferencesRow) -> UserPreferences:
        return UserPreferences(
            user_id=row.user_id,
            quiet_hours=QuietHours.parse(row.quiet_hours) if row.quiet_hours else None,
            daily_limit=row.daily_limit,
            max_detected_items=row.max_detected_items,
            auto_include_enabled=row.auto_include_enabled,
            common_opt_in=row.common_opt_in,
            no_response_timeout=timedelta(seconds=row.no_response_timeout_seconds),
        )

    def get(self, user_id: str) -> UserPreferences | None:
        with self._database.session() as session:
            row = session.get(UserPreferencesRow, user_id)
            return self._to_domain(row) if row is not None else None

    def require(self, user_id: str) -> UserPreferences:
        preferences = self.get(user_id)
        if preferences is None:
            raise PreferencesNotConfigured(user_id)
        return preferences

    def save(self, preferences: UserPreferences) -> UserPreferences:
        with self._database.session() as session:
            row = session.get(UserPreferencesRow, preferences.user_id)
            if row is None:
                row = UserPreferencesRow(user_id=preferences.user_id)
                session.add(row)
            row.quiet_hours = (
                preferences.quiet_hours.format() if preferences.quiet_hours else None
            )
            row.daily_limit = preferences.daily_limit
            row.max_detected_items = preferences.max_detected_items
            row.auto_include_enabled = preferences.auto_include_enabled
            row.common_opt_in = preferences.common_opt_in
            row.no_response_timeout_seconds = int(
                preferences.no_response_timeout.total_seconds()
            )
            session.commit()
        return preferences


class SqlThoughtTopicStore:
    """`ThoughtTopicStore` の SQLAlchemy 実装。

    行とエンティティを往復させるだけで、登録の可否は判断しない。判断は
    アプリケーション層に置く（steering: structure.md）。
    """

    def __init__(self, database: Database) -> None:
        self._database = database

    @staticmethod
    def _to_entity(row: ThoughtTopic) -> ThoughtTopicEntity:
        return ThoughtTopicEntity(
            id=row.id,
            user_id=row.user_id,
            body=row.body,
            question_id=row.question_id,
            status=TopicStatus(row.status),
            created_at=row.created_at,
            desired_period=row.desired_period,
        )

    def add(self, topic: ThoughtTopicEntity) -> ThoughtTopicEntity:
        with self._database.session() as session:
            session.add(
                ThoughtTopic(
                    id=topic.id,
                    user_id=topic.user_id,
                    body=topic.body,
                    question_id=topic.question_id,
                    status=topic.status.value,
                    created_at=topic.created_at,
                    desired_period=topic.desired_period,
                )
            )
            session.commit()
        return topic

    def get(self, topic_id: str) -> ThoughtTopicEntity | None:
        with self._database.session() as session:
            row = session.get(ThoughtTopic, topic_id)
            return self._to_entity(row) if row is not None else None

    def list_for_user(self, user_id: str) -> Sequence[ThoughtTopicEntity]:
        with self._database.session() as session:
            stmt = (
                select(ThoughtTopic)
                .where(ThoughtTopic.user_id == user_id)
                .order_by(ThoughtTopic.created_at, ThoughtTopic.id)
            )
            return [self._to_entity(row) for row in session.scalars(stmt)]

    def list_awaiting_reminder(self, user_id: str) -> Sequence[ThoughtTopicEntity]:
        terminal = [status.value for status in TERMINAL_STATUSES]
        with self._database.session() as session:
            stmt = (
                select(ThoughtTopic)
                .where(
                    ThoughtTopic.user_id == user_id,
                    ThoughtTopic.status.not_in(terminal),
                )
                .order_by(ThoughtTopic.created_at, ThoughtTopic.id)
            )
            return [self._to_entity(row) for row in session.scalars(stmt)]

    def update(self, topic: ThoughtTopicEntity) -> ThoughtTopicEntity:
        with self._database.session() as session:
            row = session.get(ThoughtTopic, topic.id)
            if row is None:
                raise LookupError(f"思考トピックが存在しない: {topic.id}")
            row.body = topic.body
            row.question_id = topic.question_id
            row.status = topic.status.value
            row.desired_period = topic.desired_period
            session.commit()
        return topic

    def delete(self, topic_id: str) -> None:
        with self._database.session() as session:
            row = session.get(ThoughtTopic, topic_id)
            if row is not None:
                session.delete(row)
                session.commit()


class SqlReminderScheduleStore:
    """`ReminderScheduleStore` の SQLAlchemy 実装。

    保存時に既存の繰り延べ回数を引き継ぐ。時刻の再決定は繰り延べの履歴を
    消さない（要件 3.6 の上限判定がそれに依存する）。
    """

    def __init__(self, database: Database) -> None:
        self._database = database

    @staticmethod
    def _to_entity(row: ReminderSchedule) -> ReminderScheduleEntity:
        return ReminderScheduleEntity(
            topic_id=row.topic_id,
            user_id=row.user_id,
            scheduled_at=row.scheduled_at,
            rationale=TimingRationale(
                kind=row.rationale_kind,
                policy_name=row.rationale_policy,
                detail=row.rationale_detail,
            ),
            defer_count=row.defer_count,
            pending_delivery_id=row.pending_delivery_id,
        )

    def get(self, topic_id: str) -> ReminderScheduleEntity | None:
        with self._database.session() as session:
            row = session.get(ReminderSchedule, topic_id)
            return self._to_entity(row) if row is not None else None

    def save(self, schedule: ReminderScheduleEntity) -> ReminderScheduleEntity:
        with self._database.session() as session:
            row = session.get(ReminderSchedule, schedule.topic_id)
            if row is None:
                row = ReminderSchedule(topic_id=schedule.topic_id, defer_count=0)
                session.add(row)
            row.user_id = schedule.user_id
            row.scheduled_at = schedule.scheduled_at
            row.rationale_kind = schedule.rationale.kind
            row.rationale_policy = schedule.rationale.policy_name
            row.rationale_detail = schedule.rationale.detail
            row.pending_delivery_id = schedule.pending_delivery_id
            session.commit()
            return self._to_entity(row)

    def list_due(self, now: datetime) -> Sequence[ReminderScheduleEntity]:
        with self._database.session() as session:
            stmt = (
                select(ReminderSchedule)
                .where(ReminderSchedule.scheduled_at <= now)
                .order_by(ReminderSchedule.scheduled_at, ReminderSchedule.topic_id)
            )
            return [self._to_entity(row) for row in session.scalars(stmt)]

    def increment_defer_count(self, topic_id: str) -> int:
        with self._database.session() as session:
            row = session.get(ReminderSchedule, topic_id)
            if row is None:
                raise LookupError(f"再通知予定が存在しない: {topic_id}")
            row.defer_count += 1
            session.commit()
            return row.defer_count

    def reset_defer_count(self, topic_id: str) -> None:
        with self._database.session() as session:
            row = session.get(ReminderSchedule, topic_id)
            if row is not None:
                row.defer_count = 0
                session.commit()

    def delete(self, topic_id: str) -> None:
        with self._database.session() as session:
            row = session.get(ReminderSchedule, topic_id)
            if row is not None:
                session.delete(row)
                session.commit()


class SqlResponseHistoryStore:
    """`ResponseHistoryStore` の SQLAlchemy 実装。配信履歴を応答記録として読む。"""

    def __init__(self, database: Database) -> None:
        self._database = database

    @staticmethod
    def _to_record(row: DeliveryLog) -> ResponseRecord:
        return ResponseRecord(
            delivery_id=row.id,
            delivered_at=row.delivered_at,
            kind=row.response_kind,
            responded_at=row.responded_at,
        )

    def list_for_user(self, user_id: str) -> Sequence[ResponseRecord]:
        with self._database.session() as session:
            stmt = (
                select(DeliveryLog)
                .where(DeliveryLog.user_id == user_id)
                .order_by(DeliveryLog.delivered_at, DeliveryLog.id)
            )
            return [self._to_record(row) for row in session.scalars(stmt)]


class SqlScheduleOverrideStore:
    """`ScheduleOverrideStore` の SQLAlchemy 実装。"""

    def __init__(self, database: Database) -> None:
        self._database = database

    @staticmethod
    def _to_value(row: ScheduleOverride) -> ScheduleOverrideValue:
        return ScheduleOverrideValue(
            id=row.id,
            user_id=row.user_id,
            topic_id=row.topic_id,
            previous_at=row.previous_at,
            new_at=row.new_at,
            at=row.at,
        )

    def add(self, override: ScheduleOverrideValue) -> ScheduleOverrideValue:
        with self._database.session() as session:
            session.add(
                ScheduleOverride(
                    id=override.id,
                    user_id=override.user_id,
                    topic_id=override.topic_id,
                    previous_at=override.previous_at,
                    new_at=override.new_at,
                    at=override.at,
                )
            )
            session.commit()
        return override

    def list_for_user(self, user_id: str) -> Sequence[ScheduleOverrideValue]:
        with self._database.session() as session:
            stmt = (
                select(ScheduleOverride)
                .where(ScheduleOverride.user_id == user_id)
                .order_by(ScheduleOverride.at, ScheduleOverride.id)
            )
            return [self._to_value(row) for row in session.scalars(stmt)]

    def list_for_topic(self, topic_id: str) -> Sequence[ScheduleOverrideValue]:
        with self._database.session() as session:
            stmt = (
                select(ScheduleOverride)
                .where(ScheduleOverride.topic_id == topic_id)
                .order_by(ScheduleOverride.at, ScheduleOverride.id)
            )
            return [self._to_value(row) for row in session.scalars(stmt)]


# トピック識別子の連結に用いる区切り。識別子は 16 進なので衝突しない
TOPIC_ID_SEPARATOR = ","


class SqlAnswerLinkTokenStore:
    """`AnswerLinkTokenStore` の SQLAlchemy 実装。"""

    def __init__(self, database: Database) -> None:
        self._database = database

    @staticmethod
    def _to_value(row: AnswerLinkToken) -> AnswerLinkTokenValue:
        return AnswerLinkTokenValue(
            token=row.token,
            user_id=row.user_id,
            delivery_id=row.delivery_id,
            topic_ids=tuple(
                part for part in row.topic_ids.split(TOPIC_ID_SEPARATOR) if part
            ),
            issued_at=row.issued_at,
            expires_at=row.expires_at,
            consumed_at=row.consumed_at,
        )

    def get(self, token: str) -> AnswerLinkTokenValue | None:
        with self._database.session() as session:
            row = session.get(AnswerLinkToken, token)
            return self._to_value(row) if row is not None else None

    def find_by_delivery(self, delivery_id: str) -> AnswerLinkTokenValue | None:
        with self._database.session() as session:
            stmt = select(AnswerLinkToken).where(
                AnswerLinkToken.delivery_id == delivery_id
            )
            row = session.scalars(stmt).first()
            return self._to_value(row) if row is not None else None

    def add(self, token: AnswerLinkTokenValue) -> AnswerLinkTokenValue:
        with self._database.session() as session:
            session.add(
                AnswerLinkToken(
                    token=token.token,
                    user_id=token.user_id,
                    delivery_id=token.delivery_id,
                    topic_ids=TOPIC_ID_SEPARATOR.join(token.topic_ids),
                    issued_at=token.issued_at,
                    expires_at=token.expires_at,
                    consumed_at=token.consumed_at,
                )
            )
            session.commit()
        return token

    def mark_consumed(self, token: str, at: datetime) -> bool:
        with self._database.session() as session:
            row = session.get(AnswerLinkToken, token)
            if row is None:
                return False
            row.consumed_at = at
            session.commit()
            return True


class SqlDeliveryLogStore:
    """`DeliveryLogStore` の SQLAlchemy 実装。"""

    def __init__(self, database: Database) -> None:
        self._database = database

    @staticmethod
    def _split(text: str) -> tuple[str, ...]:
        return tuple(part for part in text.split(TOPIC_ID_SEPARATOR) if part)

    @classmethod
    def _to_record(cls, row: DeliveryLog) -> DeliveryRecord:
        return DeliveryRecord(
            id=row.id,
            user_id=row.user_id,
            delivered_at=row.delivered_at,
            result=row.result,
            item_sources=cls._split(row.item_sources),
            topic_ids=cls._split(row.topic_ids or ""),
            response_kind=row.response_kind,
            responded_at=row.responded_at,
            evaluated_at=row.evaluated_at,
        )

    def add(self, record: DeliveryRecord) -> DeliveryRecord:
        with self._database.session() as session:
            session.add(
                DeliveryLog(
                    id=record.id,
                    user_id=record.user_id,
                    delivered_at=record.delivered_at,
                    result=record.result,
                    response_kind=record.response_kind,
                    responded_at=record.responded_at,
                    evaluated_at=record.evaluated_at,
                    item_sources=TOPIC_ID_SEPARATOR.join(record.item_sources),
                    topic_ids=TOPIC_ID_SEPARATOR.join(record.topic_ids),
                )
            )
            session.commit()
        return record

    def record_attempt(self, record: DeliveryRecord) -> DeliveryRecord:
        """配信の試行を記録する。同じ識別子での再試行は上書きする。

        再送は同一の通知に対する2度目の試行であり、別の配信ではない。
        行を増やすと、1件の通知が複数回配信されたように見える。
        """
        with self._database.session() as session:
            row = session.get(DeliveryLog, record.id)
            if row is None:
                return self.add(record)
            row.delivered_at = record.delivered_at
            row.result = record.result
            row.item_sources = TOPIC_ID_SEPARATOR.join(record.item_sources)
            row.topic_ids = TOPIC_ID_SEPARATOR.join(record.topic_ids)
            session.commit()
            return self._to_record(row)

    def get(self, delivery_id: str) -> DeliveryRecord | None:
        with self._database.session() as session:
            row = session.get(DeliveryLog, delivery_id)
            return self._to_record(row) if row is not None else None

    def list_for_user(self, user_id: str) -> Sequence[DeliveryRecord]:
        with self._database.session() as session:
            stmt = (
                select(DeliveryLog)
                .where(DeliveryLog.user_id == user_id)
                .order_by(DeliveryLog.delivered_at, DeliveryLog.id)
            )
            return [self._to_record(row) for row in session.scalars(stmt)]

    def count_delivered_between(
        self, user_id: str, start: datetime, end: datetime
    ) -> int:
        with self._database.session() as session:
            stmt = (
                select(func.count())
                .select_from(DeliveryLog)
                .where(
                    DeliveryLog.user_id == user_id,
                    DeliveryLog.result == "delivered",
                    DeliveryLog.delivered_at >= start,
                    DeliveryLog.delivered_at < end,
                )
            )
            return int(session.scalar(stmt) or 0)

    def list_awaiting_response(self, user_id: str) -> Sequence[DeliveryRecord]:
        with self._database.session() as session:
            stmt = (
                select(DeliveryLog)
                .where(
                    DeliveryLog.user_id == user_id,
                    DeliveryLog.result == "delivered",
                    DeliveryLog.response_kind.is_(None),
                )
                .order_by(DeliveryLog.delivered_at, DeliveryLog.id)
            )
            return [self._to_record(row) for row in session.scalars(stmt)]

    def users_with_awaiting_response(self) -> Sequence[str]:
        with self._database.session() as session:
            stmt = (
                select(DeliveryLog.user_id)
                .where(
                    DeliveryLog.result == "delivered",
                    DeliveryLog.response_kind.is_(None),
                )
                .distinct()
                .order_by(DeliveryLog.user_id)
            )
            return list(session.scalars(stmt))

    def record_response(
        self,
        delivery_id: str,
        kind: str,
        responded_at: datetime | None,
        evaluated_at: datetime | None,
    ) -> DeliveryRecord | None:
        with self._database.session() as session:
            row = session.get(DeliveryLog, delivery_id)
            if row is None:
                return None
            row.response_kind = kind
            row.responded_at = responded_at
            row.evaluated_at = evaluated_at
            session.commit()
            return self._to_record(row)


class SqlAnswerStore:
    """`AnswerStore` の SQLAlchemy 実装。"""

    def __init__(self, database: Database) -> None:
        self._database = database

    @staticmethod
    def _to_value(row: Answer) -> AnswerValue:
        return AnswerValue(
            id=row.id,
            user_id=row.user_id,
            topic_id=row.topic_id,
            question_id=row.question_id,
            body=row.body,
            answered_at=row.answered_at,
        )

    def add(self, answer: AnswerValue) -> AnswerValue:
        with self._database.session() as session:
            session.add(
                Answer(
                    id=answer.id,
                    user_id=answer.user_id,
                    topic_id=answer.topic_id,
                    question_id=answer.question_id,
                    body=answer.body,
                    answered_at=answer.answered_at,
                )
            )
            session.commit()
        return answer

    def get(self, answer_id: str) -> AnswerValue | None:
        with self._database.session() as session:
            row = session.get(Answer, answer_id)
            return self._to_value(row) if row is not None else None

    def list_for_question(self, question_id: str) -> Sequence[AnswerValue]:
        with self._database.session() as session:
            stmt = (
                select(Answer)
                .where(Answer.question_id == question_id)
                .order_by(Answer.answered_at, Answer.id)
            )
            return [self._to_value(row) for row in session.scalars(stmt)]

    def list_for_user(self, user_id: str) -> Sequence[AnswerValue]:
        with self._database.session() as session:
            stmt = (
                select(Answer)
                .where(Answer.user_id == user_id)
                .order_by(Answer.answered_at, Answer.id)
            )
            return [self._to_value(row) for row in session.scalars(stmt)]

    def count_for_question(self, question_id: str) -> int:
        with self._database.session() as session:
            stmt = (
                select(func.count())
                .select_from(Answer)
                .where(Answer.question_id == question_id)
            )
            return int(session.scalar(stmt) or 0)

    def delete(self, answer_id: str) -> bool:
        with self._database.session() as session:
            row = session.get(Answer, answer_id)
            if row is None:
                return False
            session.delete(row)
            session.commit()
            return True


class SqlDetectionStore:
    """`DetectionStore` の SQLAlchemy 実装。

    根拠は JSON として1列に保持する。検出の条件は運用しながら変わるため、
    根拠の形をスキーマに固定すると、条件を足すたびに移行が要る。
    """

    def __init__(self, database: Database) -> None:
        self._database = database

    @staticmethod
    def _dump(evidence: DetectionEvidence) -> str:
        return json.dumps(
            {
                "occurrence_count": evidence.occurrence_count,
                "representative_local_hour": evidence.representative_local_hour,
                "period_start": evidence.period_start.isoformat(),
                "period_end": evidence.period_end.isoformat(),
            },
            ensure_ascii=False,
        )

    @staticmethod
    def _load(payload: str) -> DetectionEvidence:
        data = json.loads(payload)
        return DetectionEvidence(
            occurrence_count=data["occurrence_count"],
            representative_local_hour=data["representative_local_hour"],
            period_start=datetime.fromisoformat(data["period_start"]),
            period_end=datetime.fromisoformat(data["period_end"]),
        )

    @classmethod
    def _to_value(cls, row: DetectionResult) -> DetectionRecordValue:
        return DetectionRecordValue(
            id=row.id,
            user_id=row.user_id,
            question_id=row.question_id,
            evidence=cls._load(row.evidence),
            suppressed=row.suppressed,
            created_at=row.created_at,
            rejection_count=row.rejection_count,
        )

    def save(self, record: DetectionRecordValue) -> DetectionRecordValue:
        with self._database.session() as session:
            row = session.get(DetectionResult, record.id)
            if row is None:
                row = DetectionResult(id=record.id)
                session.add(row)
            row.user_id = record.user_id
            row.question_id = record.question_id
            row.evidence = self._dump(record.evidence)
            row.suppressed = record.suppressed
            row.created_at = record.created_at
            row.rejection_count = record.rejection_count
            session.commit()
        return record

    def increment_rejection(self, detection_id: str) -> int:
        """却下を1回数える。上限との比較は呼び出し側が行う。"""
        with self._database.session() as session:
            row = session.get(DetectionResult, detection_id)
            if row is None:
                raise LookupError(f"検出結果が存在しない: {detection_id}")
            row.rejection_count += 1
            session.commit()
            return row.rejection_count

    def get(self, detection_id: str) -> DetectionRecordValue | None:
        with self._database.session() as session:
            row = session.get(DetectionResult, detection_id)
            return self._to_value(row) if row is not None else None

    def find_for_question(
        self, user_id: str, question_id: str
    ) -> DetectionRecordValue | None:
        with self._database.session() as session:
            stmt = select(DetectionResult).where(
                DetectionResult.user_id == user_id,
                DetectionResult.question_id == question_id,
            )
            row = session.scalars(stmt).first()
            return self._to_value(row) if row is not None else None

    def list_for_user(
        self, user_id: str, *, include_suppressed: bool = False
    ) -> Sequence[DetectionRecordValue]:
        with self._database.session() as session:
            stmt = select(DetectionResult).where(DetectionResult.user_id == user_id)
            if not include_suppressed:
                stmt = stmt.where(DetectionResult.suppressed.is_(False))
            stmt = stmt.order_by(DetectionResult.created_at, DetectionResult.id)
            return [self._to_value(row) for row in session.scalars(stmt)]

    def suppress(self, detection_id: str) -> DetectionRecordValue | None:
        with self._database.session() as session:
            row = session.get(DetectionResult, detection_id)
            if row is None:
                return None
            row.suppressed = True
            session.commit()
            return self._to_value(row)

    def suppressed_question_ids(self, user_id: str) -> set[str]:
        with self._database.session() as session:
            stmt = select(DetectionResult.question_id).where(
                DetectionResult.user_id == user_id,
                DetectionResult.suppressed.is_(True),
            )
            return set(session.scalars(stmt))


class SqlSuggestionFeedbackStore:
    """`SuggestionFeedbackStore` の SQLAlchemy 実装。"""

    def __init__(self, database: Database) -> None:
        self._database = database

    @staticmethod
    def _to_value(row: SuggestionFeedback) -> SuggestionFeedbackValue:
        return SuggestionFeedbackValue(
            id=row.id,
            user_id=row.user_id,
            suggestion_id=row.suggestion_id,
            question_id=row.question_id,
            accepted=row.accepted,
            at=row.at,
        )

    def add(self, record: SuggestionFeedbackValue) -> SuggestionFeedbackValue:
        with self._database.session() as session:
            session.add(
                SuggestionFeedback(
                    id=record.id,
                    user_id=record.user_id,
                    suggestion_id=record.suggestion_id,
                    question_id=record.question_id,
                    accepted=record.accepted,
                    at=record.at,
                )
            )
            session.commit()
        return record

    def list_for_user(self, user_id: str) -> Sequence[SuggestionFeedbackValue]:
        with self._database.session() as session:
            stmt = (
                select(SuggestionFeedback)
                .where(SuggestionFeedback.user_id == user_id)
                .order_by(SuggestionFeedback.at, SuggestionFeedback.id)
            )
            return [self._to_value(row) for row in session.scalars(stmt)]

    def list_for_question(
        self, question_id: str
    ) -> Sequence[SuggestionFeedbackValue]:
        with self._database.session() as session:
            stmt = (
                select(SuggestionFeedback)
                .where(SuggestionFeedback.question_id == question_id)
                .order_by(SuggestionFeedback.at, SuggestionFeedback.id)
            )
            return [self._to_value(row) for row in session.scalars(stmt)]

    def rejected_suggestion_ids(self, question_id: str) -> set[str]:
        """却下されたまま採用し直されていない提案の識別子。

        後から採用された場合は除外しない。利用者の最後の判断を尊重する。
        """
        latest: dict[str, bool] = {}
        for record in self.list_for_question(question_id):
            latest[record.suggestion_id] = record.accepted
        return {
            suggestion_id
            for suggestion_id, accepted in latest.items()
            if not accepted
        }
