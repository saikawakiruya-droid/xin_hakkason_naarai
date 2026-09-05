"""無応答率に基づく時間帯の降格（要件 10.2）。

このポリシーが、要件10 のフィードバックループを閉じる最後の一片である。
応答指標を記録しても、それを時刻決定へ返す経路がなければ、指標は誰にも
消費されないまま溜まるだけになる。

**他に選択肢がある限り**、無応答率がしきい値を超える時間帯を選ばない。
選択肢が尽きたときは選ぶ。通知そのものを止めるより、当たりの悪い時間帯でも
出したほうがよいからである。
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime, timedelta, tzinfo

from thought_recall.application.metrics import ResponseMetricsService
from thought_recall.domain.entities import ThoughtTopic
from thought_recall.domain.preferences import UserPreferences
from thought_recall.domain.values import ResponseRecord, TimingDecision, TimingRationale


class NoResponseAwarePolicy:
    """応答履歴を見て、無応答の少ない時間帯を選ぶ。

    しきい値と最小標本数は注入される。1件の無応答で時間帯を捨てると、
    たまたま席を外しただけで枠が失われる。
    """

    name = "no_response_aware"

    def __init__(
        self,
        *,
        metrics: ResponseMetricsService,
        candidate_local_hours: Sequence[int],
        timezone: tzinfo,
        no_response_threshold: float,
        min_samples: int,
    ) -> None:
        self._metrics = metrics
        self._candidates = tuple(candidate_local_hours)
        self._timezone = timezone
        self._threshold = no_response_threshold
        self._min_samples = min_samples

    def decide(
        self,
        topic: ThoughtTopic,
        now: datetime,
        preferences: UserPreferences,
        history: Sequence[ResponseRecord],
    ) -> TimingDecision | None:
        """降格すべき時間帯があるときだけ決定する。

        判断材料がなければ `None` を返し、既定ルールへ委ねる。履歴のない
        段階でこのポリシーが決めてしまうと、根拠のない選択が
        「応答履歴による決定」として記録される。
        """
        rated = [
            (hour, self._metrics.summary(topic.user_id, local_hour=hour, timezone=self._timezone))
            for hour in self._candidates
        ]
        judged = [(hour, s) for hour, s in rated if s.total >= self._min_samples]
        if not judged:
            return None

        demoted = [
            hour for hour, s in judged if s.no_response_rate >= self._threshold
        ]
        if not demoted:
            return None

        preferred = [(hour, s) for hour, s in judged if hour not in demoted]
        if preferred:
            best_hour = min(
                preferred, key=lambda pair: (pair[1].no_response_rate, pair[0])
            )[0]
            detail = (
                f"時間帯 {sorted(demoted)} 時は無応答の割合が "
                f"{self._threshold:.0%} 以上だったため優先度を下げ、"
                f"{best_hour} 時を選んだ"
            )
        else:
            # 他に選択肢がない。降格した時間帯でも出す
            best_hour = min(judged, key=lambda pair: (pair[1].no_response_rate, pair[0]))[0]
            detail = (
                f"時間帯 {sorted(demoted)} 時はいずれも無応答の割合が高いが、"
                f"他に候補がないため最も低い {best_hour} 時を選んだ"
            )

        return TimingDecision(
            scheduled_at=self._next_occurrence(now, best_hour),
            rationale=TimingRationale(
                kind="response_history", policy_name=self.name, detail=detail
            ),
        )

    def _next_occurrence(self, now: datetime, local_hour: int) -> datetime:
        local_now = now.astimezone(self._timezone)
        candidate = local_now.replace(
            hour=local_hour, minute=0, second=0, microsecond=0
        )
        while candidate <= local_now:
            candidate += timedelta(days=1)
        return candidate.astimezone(UTC)
