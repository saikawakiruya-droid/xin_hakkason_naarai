"""履歴生成ヘルパ。

反復的な問いの検出（要件 4.1）や無応答率の評価（要件 10.2）は、数週間分の
履歴がないと検証できない。実時間を待たずに任意の日時で状態を作る。
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta, tzinfo

from thought_recall.adapters.persistence.models import DeliveryLog, ThoughtTopic


def _at_local_hour(day: datetime, local_hour: int, timezone: tzinfo) -> datetime:
    """指定日の利用者ローカル時刻 `local_hour` 時を UTC で返す。"""
    local_day = day.astimezone(timezone)
    local_moment = local_day.replace(hour=local_hour, minute=0, second=0, microsecond=0)
    return local_moment.astimezone(UTC)


def build_recurring_registrations(
    *,
    user_id: str,
    body: str,
    local_hour: int,
    timezone: tzinfo,
    weeks: int,
    anchor: datetime,
    question_id: str | None = None,
) -> list[ThoughtTopic]:
    """毎日同じローカル時間帯に登録された履歴を `weeks` 週分さかのぼって生成する。

    生成結果は `anchor` にのみ依存し、実行時刻には依存しない。
    """
    topics: list[ThoughtTopic] = []
    for offset in range(weeks * 7):
        day = anchor - timedelta(days=offset)
        created_at = _at_local_hour(day, local_hour, timezone)
        topics.append(
            ThoughtTopic(
                id=f"{user_id}-{body}-{offset}",
                user_id=user_id,
                body=body,
                question_id=question_id,
                status="pending",
                created_at=created_at,
            )
        )
    return topics


def build_delivery_history(
    *,
    user_id: str,
    local_hour: int,
    timezone: tzinfo,
    days: int,
    anchor: datetime,
    response_kinds: list[str],
) -> list[DeliveryLog]:
    """応答種別を指定した配信履歴を生成する。

    `response_kinds` は新しい順に1日ずつ割り当てる。無応答率の偏りを作って
    時間帯の降格（要件 10.2）を検証するために用いる。
    """
    if len(response_kinds) != days:
        raise ValueError("response_kinds の件数は days と一致させること")

    logs: list[DeliveryLog] = []
    for offset, kind in enumerate(response_kinds):
        day = anchor - timedelta(days=offset)
        delivered_at = _at_local_hour(day, local_hour, timezone)
        responded_at = delivered_at + timedelta(minutes=10) if kind != "no_response" else None
        logs.append(
            DeliveryLog(
                id=f"{user_id}-delivery-{offset}",
                user_id=user_id,
                delivered_at=delivered_at,
                result="delivered",
                response_kind=kind,
                responded_at=responded_at,
                evaluated_at=None,
                item_sources="user_registered",
            )
        )
    return logs
