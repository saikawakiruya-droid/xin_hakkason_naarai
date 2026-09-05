"""無応答の判定（要件 7.2, 10.1）。

**無応答は観測できる事象ではない。** Discord Webhook は送信専用であり、
既読・開封・破棄のいずれもチャネル側から取得できない。したがって
「配信から一定時間が過ぎても回答が記録されない」ことをもって確定する
（design.md「無応答の定義」）。

回答ページを開いたが回答しなかった場合も無応答として扱う。閲覧と回答は
別の事象であり、混同すると要件 10.2 の降格判断が「開いたかどうか」に
引きずられる。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any

from thought_recall.application.timing.policy import TimingPolicyRegistry
from thought_recall.domain.entities import ReminderSchedule, TopicStatus
from thought_recall.domain.ports import (
    DeliveryLogStore,
    ReminderScheduleStore,
    ThoughtTopicStore,
    UserPreferencesStore,
)
from thought_recall.domain.values import TimingRationale


@dataclass(frozen=True)
class NoResponseConfirmed:
    delivery_id: str
    topic_ids: tuple[str, ...]
    rescheduled: tuple[str, ...]


class NoResponseEvaluator:
    """定期実行で、応答が確定していない配信をタイムアウト判定する。"""

    def __init__(
        self,
        *,
        deliveries: DeliveryLogStore,
        topics: ThoughtTopicStore,
        schedules: ReminderScheduleStore,
        preferences: UserPreferencesStore,
        timing: TimingPolicyRegistry,
        responses: Any = None,
    ) -> None:
        self._deliveries = deliveries
        self._topics = topics
        self._schedules = schedules
        self._preferences = preferences
        self._timing = timing
        self._responses = responses

    def evaluate(self, now: datetime) -> list[NoResponseConfirmed]:
        """経過時間を過ぎた未応答の配信を無応答として確定し、次の予定を組む。

        繰り返し実行しても結果が変わらない。確定した配信は未応答の一覧から
        外れるため、二度目以降は対象にならない。
        """
        confirmed: list[NoResponseConfirmed] = []
        for user_id in self._deliveries.users_with_awaiting_response():
            preferences = self._preferences.require(user_id)
            for record in self._deliveries.list_awaiting_response(user_id):
                if not preferences.is_no_response(
                    delivered_at=record.delivered_at, now=now
                ):
                    continue

                # 判定時刻は `responded_at` ではなく `evaluated_at` に入れる。
                # 応答があった時刻ではないため、同じ列に混ぜると指標が濁る
                self._deliveries.record_response(
                    record.id, "no_response", None, now
                )
                confirmed.append(
                    NoResponseConfirmed(
                        delivery_id=record.id,
                        topic_ids=record.topic_ids,
                        rescheduled=self._reschedule(record.topic_ids, now),
                    )
                )
        return confirmed

    def _reschedule(self, topic_ids: tuple[str, ...], now: datetime) -> tuple[str, ...]:
        """要件 7.2: 未回答として保持し、次回の再通知を予定する。

        回答済み・終了したトピックには予定を作らない。無応答の確定は通知単位
        だが、通知に載った全項目が未回答とは限らない。
        """
        rescheduled: list[str] = []
        for topic_id in topic_ids:
            topic = self._topics.get(topic_id)
            if topic is None or not topic.awaits_reminder:
                continue
            decision = self._timing.decide(topic, now)
            self._schedules.save(
                ReminderSchedule(
                    topic_id=topic.id,
                    user_id=topic.user_id,
                    scheduled_at=decision.scheduled_at,
                    rationale=TimingRationale(
                        kind=decision.rationale.kind,
                        policy_name=decision.rationale.policy_name,
                        detail=(
                            "配信から所定の時間が過ぎても回答がなかったため"
                            f"再通知を予定した。{decision.rationale.detail}"
                        ),
                    ),
                )
            )
            self._topics.update(topic.with_status(TopicStatus.SCHEDULED))
            rescheduled.append(topic.id)
        return tuple(rescheduled)
