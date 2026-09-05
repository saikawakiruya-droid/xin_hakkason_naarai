"""応答の記録と指標の算出（要件 7.2, 10.1, 10.2, 10.3）。

この層が扱うのは、要件2 の戦略が全面的に依存する土台である。タイミング決定の
方法を「運用データで決める」と決めた以上、応答種別が正しく取れなければ、
指標は記録されるだけで誰も消費せず、フィードバックループが閉じない。

**無応答はタイムアウトとして定義する。** Discord Webhook は送信専用であり、
利用者が通知を閉じたことを観測する手段がない（design.md「無応答の定義」）。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, tzinfo

from thought_recall.domain.ports import DeliveryLogStore
from thought_recall.domain.values import DeliveryRecord, ItemSource, ResponseKind


@dataclass(frozen=True)
class ResponseSummary:
    """応答の指標（要件 10.3）。

    率は「応答種別が確定した配信」を母数とする。未確定の配信を分母に含めると、
    配信直後は必ず無応答率が高く見え、時間帯の比較が成り立たない。
    """

    total: int
    answered: int
    deferred: int
    no_response: int

    @property
    def answered_rate(self) -> float:
        return self.answered / self.total if self.total else 0.0

    @property
    def deferred_rate(self) -> float:
        return self.deferred / self.total if self.total else 0.0

    @property
    def no_response_rate(self) -> float:
        return self.no_response / self.total if self.total else 0.0


class ResponseMetricsService:
    """配信に対する応答を記録し、指標として読み出せるようにする。"""

    def __init__(self, *, deliveries: DeliveryLogStore) -> None:
        self._deliveries = deliveries

    def record_response(
        self,
        user_id: str,
        topic_id: str,
        *,
        kind: ResponseKind,
        at: datetime | None,
        evaluated_at: datetime | None = None,
    ) -> DeliveryRecord | None:
        """トピックへの操作を、対応する配信の応答として記録する。

        対応づけの相手は「そのトピックを含む、応答が未確定で最も新しい配信」。
        すでに応答が確定している配信は上書きしない。1件の通知に複数のトピックが
        載る以上、その通知への応答は最初の操作で決まる。
        """
        target = self._find_awaiting(user_id, topic_id)
        if target is None:
            return None
        return self._deliveries.record_response(
            target.id, kind, at, evaluated_at
        )

    def summary(
        self, user_id: str, *, local_hour: int | None = None, timezone: tzinfo | None = None
    ) -> ResponseSummary:
        """要件 10.3: 回答率・後回し率・無応答率。

        `local_hour` を与えると、その時間帯に配信された分だけを数える。
        時間帯ごとの内訳が、要件 10.2 の降格判断の入力になる。
        """
        answered = deferred = no_response = 0
        for record in self._deliveries.list_for_user(user_id):
            if record.response_kind is None:
                continue
            if local_hour is not None:
                if timezone is None:
                    raise ValueError("時間帯で絞るにはタイムゾーンが要る")
                if record.delivered_at.astimezone(timezone).hour != local_hour:
                    continue
            if record.response_kind == "answered":
                answered += 1
            elif record.response_kind == "deferred":
                deferred += 1
            elif record.response_kind == "no_response":
                no_response += 1
        return ResponseSummary(
            total=answered + deferred + no_response,
            answered=answered,
            deferred=deferred,
            no_response=no_response,
        )

    def source_breakdown(self, user_id: str) -> dict[ItemSource, int]:
        """出所ごとの配信件数。自動検出分の応答傾向を評価するための内訳。"""
        counts: dict[ItemSource, int] = {}
        for record in self._deliveries.list_for_user(user_id):
            for source in record.item_sources:
                counts[source] = counts.get(source, 0) + 1
        return counts

    def _find_awaiting(self, user_id: str, topic_id: str) -> DeliveryRecord | None:
        candidates = [
            record
            for record in self._deliveries.list_awaiting_response(user_id)
            if topic_id in record.topic_ids
        ]
        if not candidates:
            return None
        return max(candidates, key=lambda record: (record.delivered_at, record.id))
