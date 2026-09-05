"""思考トピックの登録・一覧・編集・削除（要件 1.1-1.5, 3.3）。

登録の失敗を例外ではなく結果型で表すのが本モジュールの中心的な選択である。
要件 1.3 は「登録が完了していないことを利用者に通知し、入力内容を破棄せずに
再試行できる状態を維持する」ことを求めており、失敗しても利用者の入力は
返さなければならない。例外に載せると呼び出し側が入力を復元する義務を負い、
Web と CLI の両経路で復元処理が重複する。
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal

from thought_recall.application.detection.normalizer import (
    EmptyQuestionText,
    QuestionResolver,
)
from thought_recall.domain.entities import ReminderSchedule, ThoughtTopic, TopicStatus
from thought_recall.domain.ports import (
    Clock,
    ReminderScheduleStore,
    ScheduleOverrideStore,
    ThoughtTopicStore,
)
from thought_recall.domain.values import (
    QuestionRef,
    ScheduleOverride,
    TimingRationale,
)

logger = logging.getLogger(__name__)

RejectionReason = Literal["empty_body", "storage_failure"]


@dataclass(frozen=True)
class RegistrationAccepted:
    """登録が成立した結果。

    決定された予定時刻を併せて返すのは要件 2.1 の後半による。予定時刻を
    利用者が確認できる形で提示するには、登録した画面がそれを知る必要がある。

    `schedule` が `None` なのは、登録は成立したが時刻を決められなかった場合。
    考えごとを預かった事実と、いつ返すかが決まった事実は別であり、前者だけが
    成立する状態を表せないと、決定の失敗が登録の失敗に化ける。
    """

    topic: ThoughtTopic
    schedule: ReminderSchedule | None = None


@dataclass(frozen=True)
class RegistrationRejected:
    """登録が成立しなかった結果。**利用者の入力をそのまま持ち帰る**（要件 1.3）。

    `submitted_*` は正規化前の生の入力である。整形して返すと、利用者が
    書いたはずのものと再表示された内容がずれる。
    """

    reason: RejectionReason
    message: str
    submitted_body: str
    submitted_desired_period: str | None = None


RegistrationResult = RegistrationAccepted | RegistrationRejected


@dataclass(frozen=True)
class RescheduleRejected:
    """予定時刻の変更が成立しなかった結果。"""

    reason: Literal["no_schedule", "not_in_future"]
    message: str
    submitted_at: datetime


RescheduleResult = ReminderSchedule | RescheduleRejected


class TopicNotFound(LookupError):
    def __init__(self, topic_id: str) -> None:
        self.topic_id = topic_id
        super().__init__(f"思考トピックが存在しない: {topic_id}")


class TopicRegistrationService:
    """登録の判断を集約する。Web と CLI の双方がこれを呼ぶ。

    再通知予定時刻の決定は行わない。決定はポリシーの関心事であり、
    登録の成否とは別の失敗をしうる（要件 2.5 のフォールバック）。
    """

    def __init__(
        self,
        *,
        topics: ThoughtTopicStore,
        questions: QuestionResolver,
        clock: Clock,
        schedules: ReminderScheduleStore,
        overrides: ScheduleOverrideStore,
        timing: Any,
    ) -> None:
        self._topics = topics
        self._questions = questions
        self._clock = clock
        self._schedules = schedules
        self._overrides = overrides
        # 時刻決定は登録の一部である（要件 2.1）。入口ごとに呼び出しを
        # 委ねると、新しい入口が追加されたときに予定のないトピックが生まれる
        self._timing = timing

    def register(
        self,
        *,
        user_id: str,
        body: str,
        desired_period: str | None = None,
    ) -> RegistrationResult:
        """要件 1.1, 1.2: 内容・登録日時・登録者を保存し、正規化された問いと紐づける。"""
        resolved = self._resolve_question(body, desired_period)
        if isinstance(resolved, RegistrationRejected):
            return resolved

        topic = ThoughtTopic(
            id=uuid.uuid4().hex,
            user_id=user_id,
            body=body.strip(),
            question_id=resolved.id,
            status=TopicStatus.PENDING,
            created_at=self._clock.now(),
            desired_period=desired_period,
        )
        try:
            stored = self._topics.add(topic)
        except Exception as error:  # noqa: BLE001 — 保存失敗は要件 1.3 が定める経路
            return self._storage_failure(error, body, desired_period)

        return RegistrationAccepted(topic=stored, schedule=self._schedule(stored))

    def _schedule(self, topic: ThoughtTopic) -> ReminderSchedule | None:
        """要件 2.1: 登録されたトピックの次回の再通知予定時刻を決める。

        決定に失敗しても登録は取り消さない。預かった考えごとを捨てるより、
        予定のないまま保持するほうが害が小さい（要件 1.5）。失敗は記録に残し、
        黙って通知が来ない状態にはしない。
        """
        try:
            return self._timing.schedule(topic, self._clock.now())
        except Exception:
            logger.exception(
                "再通知予定を決定できなかった。トピックは保持している: topic_id=%s",
                topic.id,
            )
            return None

    def list_topics(self, user_id: str) -> Sequence[ThoughtTopic]:
        """要件 1.4: 登録済みトピックの一覧。終了したものも含む。"""
        return self._topics.list_for_user(user_id)

    def list_awaiting_reminder(self, user_id: str) -> Sequence[ThoughtTopic]:
        """要件 1.5: 再通知の対象として保持しているトピック。"""
        return self._topics.list_awaiting_reminder(user_id)

    def edit(self, topic_id: str, *, body: str) -> RegistrationResult:
        """要件 1.4: 内容の編集。

        紐づく問いを取り直すのは、内容が変われば同一視の結果も変わるため。
        古い問いに紐づけたままにすると、反復の検出（要件 4.1）が実際の
        登録内容と食い違う。
        """
        topic = self._require(topic_id)
        resolved = self._resolve_question(body, topic.desired_period)
        if isinstance(resolved, RegistrationRejected):
            return resolved

        updated = ThoughtTopic(
            id=topic.id,
            user_id=topic.user_id,
            body=body.strip(),
            question_id=resolved.id,
            status=topic.status,
            created_at=topic.created_at,
            desired_period=topic.desired_period,
        )
        try:
            return RegistrationAccepted(topic=self._topics.update(updated))
        except Exception as error:  # noqa: BLE001
            return self._storage_failure(error, body, topic.desired_period)

    def reschedule(
        self, topic_id: str, *, new_at: datetime, now: datetime
    ) -> RescheduleResult:
        """要件 2.6: 利用者が提示された予定時刻を変更する。

        変更を採用するだけでなく履歴に残すのは、それが以後のタイミング決定の
        入力だからである。利用者が繰り返し同じ方向へ直している事実は、
        ポリシーを選び直すための一次データになる。
        """
        current = self._schedules.get(topic_id)
        if current is None:
            return RescheduleRejected(
                reason="no_schedule",
                message="変更の対象となる再通知予定が存在しない",
                submitted_at=new_at,
            )
        if new_at <= now:
            return RescheduleRejected(
                reason="not_in_future",
                message="過去の時刻には再通知を予定できない",
                submitted_at=new_at,
            )

        updated = self._schedules.save(
            ReminderSchedule(
                topic_id=current.topic_id,
                user_id=current.user_id,
                scheduled_at=new_at,
                rationale=TimingRationale(
                    kind="user_specified",
                    policy_name="user_reschedule",
                    detail=(
                        "利用者が予定時刻を変更した"
                        f"（変更前: {current.scheduled_at.isoformat()}）"
                    ),
                ),
            )
        )
        self._overrides.add(
            ScheduleOverride(
                id=uuid.uuid4().hex,
                user_id=current.user_id,
                topic_id=current.topic_id,
                previous_at=current.scheduled_at,
                new_at=new_at,
                at=now,
            )
        )
        return updated

    def delete(self, topic_id: str) -> None:
        """要件 1.4: 削除。記録ごと消す。再通知だけを止めるのは `close`。"""
        self._topics.delete(topic_id)

    def close(self, topic_id: str) -> ThoughtTopic:
        """要件 3.3: 不要として終了する。以後の再通知を行わない。"""
        return self.mark_status(topic_id, TopicStatus.CLOSED)

    def mark_status(self, topic_id: str, status: TopicStatus) -> ThoughtTopic:
        return self._topics.update(self._require(topic_id).with_status(status))

    def _require(self, topic_id: str) -> ThoughtTopic:
        topic = self._topics.get(topic_id)
        if topic is None:
            raise TopicNotFound(topic_id)
        return topic

    def _resolve_question(
        self, body: str, desired_period: str | None
    ) -> QuestionRef | RegistrationRejected:
        """問いのまとまりへ解決する。空の内容と保存失敗を要件 1.3 の形で返す。

        登録と編集で同じ扱いにするため1か所に置く。片方だけ入力を返さない
        実装になると、その経路でだけ利用者の入力が消える。
        """
        try:
            return self._questions.resolve(body)
        except EmptyQuestionText:
            return RegistrationRejected(
                reason="empty_body",
                message="登録内容が空である。内容を入力して再試行すること",
                submitted_body=body,
                submitted_desired_period=desired_period,
            )
        except Exception as error:  # noqa: BLE001
            return self._storage_failure(error, body, desired_period)

    @staticmethod
    def _storage_failure(
        error: Exception, body: str, desired_period: str | None
    ) -> RegistrationRejected:
        return RegistrationRejected(
            reason="storage_failure",
            message=f"保存に失敗した。入力は保持されている: {error}",
            submitted_body=body,
            submitted_desired_period=desired_period,
        )
