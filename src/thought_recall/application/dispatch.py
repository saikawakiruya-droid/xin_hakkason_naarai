"""配信のオーケストレーション（要件 1.5, 2.7, 3.1, 3.2, 3.5, 3.6）。

本モジュールを貫く不変条件はひとつである。**トピックを失わない。**

上限超過・レート制限・送信失敗・繰り延べ上限のいずれの分岐でも、対象の
トピックは新しい予定か確認待ちの状態を必ず持って抜ける。どこか一つでも
「予定も状態も持たないトピック」が生じれば、要件 1.5 が破れ、利用者の
考えごとが黙って消える。
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta, tzinfo
from typing import Any

from thought_recall.application.composer import ComposeLimits, NotificationComposer
from thought_recall.application.timing.policy import TimingPolicyRegistry
from thought_recall.domain.entities import (
    ReminderSchedule,
    ThoughtTopic,
    TopicStatus,
)
from thought_recall.domain.ports import (
    DeliveryLogStore,
    NotificationSender,
    ReminderScheduleStore,
    ThoughtTopicStore,
    UserPreferencesStore,
)
from thought_recall.domain.values import (
    DeliveryRecord,
    SendFailure,
    SendRateLimited,
    SendSuccess,
    TimingRationale,
)

# 配信の対象にならない状態。確認待ちは利用者の判断を待っており、配信しない
NON_DISPATCHABLE = frozenset(
    {TopicStatus.ANSWERED, TopicStatus.CLOSED, TopicStatus.CONFIRM_REQUIRED}
)


@dataclass(frozen=True)
class Delivered:
    delivery_id: str
    topic_ids: tuple[str, ...]


@dataclass(frozen=True)
class RateLimited:
    """失敗ではなく遅延。待機後に同じ内容を再送する（要件 3.5）。"""

    topic_ids: tuple[str, ...]
    retry_at: datetime


@dataclass(frozen=True)
class DeliveryFailed:
    topic_ids: tuple[str, ...]
    reason: str
    retry_at: datetime


@dataclass(frozen=True)
class BudgetExceeded:
    """1日あたりの上限により配信しなかった（要件 2.7）。破棄ではない。"""

    topic_id: str
    rescheduled_to: datetime
    rationale: TimingRationale


DispatchOutcome = Delivered | RateLimited | DeliveryFailed | BudgetExceeded


class ReminderDispatchService:
    """予定時刻の発火を受け、配信を統率する。"""

    def __init__(
        self,
        *,
        topics: ThoughtTopicStore,
        schedules: ReminderScheduleStore,
        deliveries: DeliveryLogStore,
        preferences: UserPreferencesStore,
        timing: TimingPolicyRegistry,
        composer: NotificationComposer,
        sender: NotificationSender,
        timezone: tzinfo,
        limits: ComposeLimits,
        failure_retry_delay: timedelta,
        max_defer_count: int,
        budget_spread_days: int,
        responses: Any = None,
    ) -> None:
        self._topics = topics
        self._schedules = schedules
        self._deliveries = deliveries
        self._preferences = preferences
        self._timing = timing
        self._composer = composer
        self._sender = sender
        self._timezone = timezone
        self._limits = limits
        self._failure_retry_delay = failure_retry_delay
        self._max_defer_count = max_defer_count
        self._budget_spread_days = budget_spread_days
        # 後回しは応答種別の1つ（要件 10.1）。配信を統率するここで記録する
        self._responses = responses

    # --- 配信 --------------------------------------------------------------

    def dispatch_due(self, now: datetime) -> list[DispatchOutcome]:
        """予定時刻に到達したトピックを、利用者ごとに1件の通知へまとめて配信する。"""
        outcomes: list[DispatchOutcome] = []
        for user_id, due in self._due_topics_by_user(now).items():
            outcomes.extend(self._dispatch_for_user(user_id, due, now))
        return outcomes

    def _due_topics_by_user(
        self, now: datetime
    ) -> dict[str, list[tuple[ThoughtTopic, ReminderSchedule]]]:
        grouped: dict[str, list[tuple[ThoughtTopic, ReminderSchedule]]] = {}
        for schedule in self._schedules.list_due(now):
            topic = self._topics.get(schedule.topic_id)
            if topic is None or topic.status in NON_DISPATCHABLE:
                continue
            grouped.setdefault(topic.user_id, []).append((topic, schedule))
        return grouped

    def _dispatch_for_user(
        self,
        user_id: str,
        due: list[tuple[ThoughtTopic, ReminderSchedule]],
        now: datetime,
    ) -> list[DispatchOutcome]:
        topics = [topic for topic, _ in due]
        preferences = self._preferences.require(user_id)
        delivered_today = self._deliveries.count_delivered_between(
            user_id, *self._local_day_bounds(now)
        )
        if not preferences.allows_more_deliveries_today(delivered_today):
            return self._reschedule_over_budget(topics, now)

        delivery_id = self._delivery_id_for(due)
        content = self._composer.compose(
            user_id=user_id,
            topics=topics,
            target_time=now,
            delivery_id=delivery_id,
            preferences=preferences,
            limits=self._limits,
        )
        result = self._sender.send(content)

        if isinstance(result, SendSuccess):
            return [self._on_success(delivery_id, user_id, topics, content, now)]
        if isinstance(result, SendRateLimited):
            return [self._on_rate_limited(delivery_id, user_id, topics, now, result)]
        return [self._on_failure(delivery_id, user_id, topics, now, result)]

    def _on_success(
        self, delivery_id, user_id, topics, content, now: datetime
    ) -> Delivered:
        """配信の記録と状態遷移をまとめて行う。

        記録せずに状態だけ進めると、再起動後にどの通知が出たのか分からなくなり、
        無応答の判定（要件 7.2）が対象を見失う。
        """
        self._deliveries.record_attempt(
            DeliveryRecord(
                id=delivery_id,
                user_id=user_id,
                delivered_at=now,
                result="delivered",
                item_sources=tuple(item.source for item in content.items),
                topic_ids=tuple(topic.id for topic in topics),
            )
        )
        for topic in topics:
            self._topics.update(topic.with_status(TopicStatus.NOTIFIED))
            # 配信済みの予定を残すと、次の発火で同じ通知が二重に出る。
            # トピック自体は未回答として保持され続ける（要件 1.5）
            self._schedules.delete(topic.id)
        return Delivered(
            delivery_id=delivery_id, topic_ids=tuple(t.id for t in topics)
        )

    def _on_rate_limited(
        self, delivery_id, user_id, topics, now, result: SendRateLimited
    ) -> RateLimited:
        retry_at = now + result.retry_after
        self._deliveries.record_attempt(
            DeliveryRecord(
                id=delivery_id,
                user_id=user_id,
                delivered_at=now,
                result="rate_limited",
                item_sources=(),
                topic_ids=tuple(topic.id for topic in topics),
            )
        )
        self._reschedule_all(
            topics,
            retry_at,
            TimingRationale(
                kind="retry_backoff",
                policy_name="dispatch",
                detail=(
                    "送信がレート制限を受けたため、指定された待機時間の後に"
                    "同じ内容を再送する"
                ),
            ),
            pending_delivery_id=delivery_id,
        )
        return RateLimited(
            topic_ids=tuple(t.id for t in topics), retry_at=retry_at
        )

    def _on_failure(
        self, delivery_id, user_id, topics, now, result: SendFailure
    ) -> DeliveryFailed:
        """要件 3.5: 失敗を記録し、次に配信可能となった時点で再配信する。

        再試行できない失敗でも予定を残す。原因が内容側にあっても、トピックを
        捨てれば利用者の考えごとが消えることに変わりはない。
        """
        retry_at = now + self._failure_retry_delay
        self._deliveries.record_attempt(
            DeliveryRecord(
                id=delivery_id,
                user_id=user_id,
                delivered_at=now,
                result="failed",
                item_sources=(),
                topic_ids=tuple(topic.id for topic in topics),
            )
        )
        self._reschedule_all(
            topics,
            retry_at,
            TimingRationale(
                kind="retry_backoff",
                policy_name="dispatch",
                detail=f"配信に失敗したため再送を予定した（理由: {result.reason}）",
            ),
            pending_delivery_id=delivery_id,
        )
        return DeliveryFailed(
            topic_ids=tuple(t.id for t in topics),
            reason=result.reason,
            retry_at=retry_at,
        )

    # --- 上限超過 ----------------------------------------------------------

    def _reschedule_over_budget(
        self, topics: list[ThoughtTopic], now: datetime
    ) -> list[DispatchOutcome]:
        """要件 2.7: 上限に達したら配信せず、翌日以降へ分散して再決定する。

        全件を翌日の同じ時刻へ送ると、あふれが翌日に持ち越されて雪だるま式に
        増える。トピックごとに起点の日をずらし、山を崩す。
        """
        outcomes: list[DispatchOutcome] = []
        for index, topic in enumerate(topics):
            day_offset = 1 + (index % max(self._budget_spread_days, 1))
            decision = self._timing.decide(topic, self._start_of_local_day(now, day_offset))
            rationale = TimingRationale(
                kind="budget_exceeded",
                policy_name=decision.rationale.policy_name,
                detail=(
                    "1日あたりの通知件数の上限に達していたため配信せず、"
                    f"{day_offset}日後以降で再決定した。{decision.rationale.detail}"
                ),
            )
            self._schedules.save(
                ReminderSchedule(
                    topic_id=topic.id,
                    user_id=topic.user_id,
                    scheduled_at=decision.scheduled_at,
                    rationale=rationale,
                )
            )
            outcomes.append(
                BudgetExceeded(
                    topic_id=topic.id,
                    rescheduled_to=decision.scheduled_at,
                    rationale=rationale,
                )
            )
        return outcomes

    # --- 後回しと確認（要件 3.2, 3.6） -------------------------------------

    def defer(self, topic_id: str, *, now: datetime) -> ReminderSchedule | None:
        """要件 3.2: 後回しを受け、繰り延べ回数を記録して予定を送る。

        上限を超えたら確認待ちへ移す（要件 3.6）。この分岐がないと繰り延べが
        無限に続き、上限が実質的に機能しない。
        """
        topic = self._topics.get(topic_id)
        if topic is None:
            return None

        if self._responses is not None:
            self._responses.record_response(
                topic.user_id, topic.id, kind="deferred", at=now
            )

        current = self._schedules.get(topic_id)
        if current is None:
            self._schedules.save(
                ReminderSchedule(
                    topic_id=topic.id,
                    user_id=topic.user_id,
                    scheduled_at=now + self._failure_retry_delay,
                    rationale=TimingRationale(
                        kind="deferred",
                        policy_name="dispatch",
                        detail="利用者が後回しを選択した",
                    ),
                )
            )
        defer_count = self._schedules.increment_defer_count(topic_id)

        if defer_count > self._max_defer_count:
            self._topics.update(topic.with_status(TopicStatus.CONFIRM_REQUIRED))
            return self._schedules.get(topic_id)

        decision = self._timing.decide(topic, now)
        self._topics.update(topic.with_status(TopicStatus.SCHEDULED))
        return self._schedules.save(
            ReminderSchedule(
                topic_id=topic.id,
                user_id=topic.user_id,
                scheduled_at=decision.scheduled_at,
                rationale=TimingRationale(
                    kind="deferred",
                    policy_name=decision.rationale.policy_name,
                    detail=(
                        f"利用者が後回しを選択した（{defer_count}回目）。"
                        f"{decision.rationale.detail}"
                    ),
                ),
            )
        )

    def confirm_continue(self, topic_id: str, *, now: datetime) -> ReminderSchedule | None:
        """要件 3.6: 確認に対し継続を選んだ。繰り延べ回数を戻して予定を組み直す。"""
        topic = self._topics.get(topic_id)
        if topic is None:
            return None
        self._schedules.reset_defer_count(topic_id)
        self._topics.update(topic.with_status(TopicStatus.SCHEDULED))
        return self._timing.schedule(topic, now)

    def confirm_close(self, topic_id: str) -> ThoughtTopic | None:
        """要件 3.6: 確認に対し終了を選んだ。以後の再通知を行わない。"""
        topic = self._topics.get(topic_id)
        if topic is None:
            return None
        self._schedules.delete(topic_id)
        return self._topics.update(topic.with_status(TopicStatus.CLOSED))

    # --- 補助 --------------------------------------------------------------

    @staticmethod
    def _delivery_id_for(
        due: Sequence[tuple[ThoughtTopic, ReminderSchedule]]
    ) -> str:
        """この配信に用いる識別子。

        未完了の配信が1つに定まる場合はそれを引き継ぐ。再送のたびに新しい
        識別子を振ると回答リンクも新たに発行され、1つの通知に複数の有効な
        入口が生まれる。対象が食い違う場合は引き継がず、新たに始める。
        """
        pending = {
            schedule.pending_delivery_id
            for _, schedule in due
            if schedule.pending_delivery_id is not None
        }
        if len(pending) == 1:
            return pending.pop()
        return uuid.uuid4().hex

    def _reschedule_all(
        self,
        topics: Sequence[ThoughtTopic],
        at: datetime,
        rationale: TimingRationale,
        *,
        pending_delivery_id: str | None = None,
    ) -> None:
        for topic in topics:
            self._schedules.save(
                ReminderSchedule(
                    topic_id=topic.id,
                    user_id=topic.user_id,
                    scheduled_at=at,
                    rationale=rationale,
                    pending_delivery_id=pending_delivery_id,
                )
            )

    def _local_day_bounds(self, now: datetime) -> tuple[datetime, datetime]:
        """利用者ローカル時刻における当日の区間を UTC で返す（要件 2.7）。

        UTC 日付で数えると、東京の夜に出た通知が翌日分として数えられ、
        利用者の体感する「1日」と食い違う。
        """
        start = self._start_of_local_day(now, 0)
        return start, start + timedelta(days=1)

    def _start_of_local_day(self, now: datetime, day_offset: int) -> datetime:
        local = now.astimezone(self._timezone) + timedelta(days=day_offset)
        return local.replace(
            hour=0, minute=0, second=0, microsecond=0
        ).astimezone(UTC)
