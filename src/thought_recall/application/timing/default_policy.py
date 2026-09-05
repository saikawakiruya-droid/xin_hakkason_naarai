"""既定のタイミング決定ポリシー（要件 2.1, 2.2, 2.3）。

いずれも現在時刻を自ら取得せず、引数で受け取る。本システムの中核は時刻に
依存する判断であり、時刻を固定できなければ検証できない（steering: testing.md）。

時刻の既定値（希望時期の語の解決規則、既定ルールの時刻）はコンストラクタで
注入する。運用データで調整する前提の値を実装内に固定しないため。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, time, timedelta, tzinfo

from thought_recall.domain.entities import ThoughtTopic
from thought_recall.domain.preferences import UserPreferences
from thought_recall.domain.values import ResponseRecord, TimingDecision, TimingRationale


@dataclass(frozen=True)
class PeriodRule:
    """希望時期の語をローカル時刻へ解決する規則。

    「今晩」「明日の朝」「来週」といった語は利用者の生活リズムに属するもので、
    普遍的な定義を持たない。だから実装が決めず、設定として与える。
    """

    days_ahead: int
    at: time


def _next_local_occurrence(
    now: datetime, timezone: tzinfo, at: time, days_ahead: int = 0
) -> datetime:
    """ローカル時刻 `at` の次の到来を UTC で返す。

    算出した時刻が現在以前なら1日ずつ送る。過去への予定は決定として成立しない。
    """
    local_now = now.astimezone(timezone)
    candidate = (local_now + timedelta(days=days_ahead)).replace(
        hour=at.hour, minute=at.minute, second=0, microsecond=0
    )
    while candidate <= local_now:
        candidate += timedelta(days=1)
    return candidate.astimezone(UTC)


class UserSpecifiedPeriodPolicy:
    """要件 2.2: 利用者の明示指定を他の推定条件より優先する。

    レジストリより前に置かれることで優先が実現する。規則にない語では決定せず、
    後続のポリシーへ委ねる。想定外の語で登録が無に帰さないようにするため。
    """

    name = "user_specified_period"

    def __init__(self, *, rules: Mapping[str, PeriodRule], timezone: tzinfo) -> None:
        self._rules = dict(rules)
        self._timezone = timezone

    def decide(
        self,
        topic: ThoughtTopic,
        now: datetime,
        preferences: UserPreferences,
        history: Sequence[ResponseRecord],
    ) -> TimingDecision | None:
        if topic.desired_period is None:
            return None
        rule = self._rules.get(topic.desired_period.strip())
        if rule is None:
            return None

        scheduled_at = _next_local_occurrence(
            now, self._timezone, rule.at, rule.days_ahead
        )
        return TimingDecision(
            scheduled_at=scheduled_at,
            rationale=TimingRationale(
                kind="user_specified",
                policy_name=self.name,
                detail=(
                    f"「{topic.desired_period}」と指定があったので、"
                    f"{rule.days_ahead}日後の {rule.at:%H:%M} にした"
                ),
            ),
        )


class DefaultTimingPolicy:
    """要件 2.1: 明示指定がないときの既定ルール。

    利用者の可処分時間に再提示する、という前提を1つの時刻で表す。通知は中断では
    なく思考のきっかけであるべきで（product.md）、登録直後に返すのは目的に反する。

    これは暫定の規則である。運用の応答データ（要件 10.1）でポリシーを選び直す
    ことを前提にしており、根拠を残すのはそのためである。
    """

    name = "default_rule"

    def __init__(self, *, local_time: time, timezone: tzinfo) -> None:
        self._local_time = local_time
        self._timezone = timezone

    def decide(
        self,
        topic: ThoughtTopic,
        now: datetime,
        preferences: UserPreferences,
        history: Sequence[ResponseRecord],
    ) -> TimingDecision:
        scheduled_at = _next_local_occurrence(now, self._timezone, self._local_time)
        return TimingDecision(
            scheduled_at=scheduled_at,
            rationale=TimingRationale(
                kind="default_rule",
                policy_name=self.name,
                detail=(
                    f"時期の指定がないので、既定ルールで次の "
                    f"{self._local_time:%H:%M} にした"
                ),
            ),
        )
