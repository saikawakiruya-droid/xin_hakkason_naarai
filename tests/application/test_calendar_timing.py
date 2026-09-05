"""予定表を読んだ時刻決定のテスト。

検証するのは「埋まっている時間に返さない」ことである。届いても考えられない
時刻に通知するのは、届かないより悪い——後回しの手間だけが増える。
"""
from datetime import UTC, datetime, time, timedelta
from zoneinfo import ZoneInfo

from tests.support.wiring import seed_preferences

from thought_recall.adapters.persistence.repositories import (
    SqlReminderScheduleStore,
    SqlResponseHistoryStore,
    SqlUserPreferencesStore,
)
from thought_recall.application.timing.default_policy import DefaultTimingPolicy
from thought_recall.application.timing.policy import (
    NO_CALENDAR,
    TimingPolicyRegistry,
)
from thought_recall.domain.entities import ThoughtTopic, TopicStatus
from thought_recall.domain.preferences import QuietHours

TOKYO = ZoneInfo("Asia/Tokyo")
NOW = datetime(2026, 9, 5, 3, 0, tzinfo=UTC)  # 東京 12:00


def local(year, month, day, hour, minute=0) -> datetime:
    return datetime(year, month, day, hour, minute, tzinfo=TOKYO).astimezone(UTC)


class StubCalendar:
    """占有区間を固定で返す予定表。"""

    def __init__(self, *intervals: tuple[datetime, datetime]) -> None:
        self._intervals = intervals

    def busy_between(self, start, end):
        return tuple(
            (s, e) for s, e in self._intervals if s < end and e > start
        )


def topic(user_id: str = "u1") -> ThoughtTopic:
    return ThoughtTopic(
        id="t1", user_id=user_id, body="夕食の献立", question_id="q1",
        desired_period=None, status=TopicStatus.PENDING, created_at=NOW,
    )


def registry_for(
    database,
    *,
    calendar=NO_CALENDAR,
    thinking_window=timedelta(minutes=30),
    quiet_hours=None,
    local_time=time(20, 0),
) -> TimingPolicyRegistry:
    seed_preferences(database, quiet_hours=quiet_hours)
    return TimingPolicyRegistry(
        policies=[DefaultTimingPolicy(local_time=local_time, timezone=TOKYO)],
        preferences=SqlUserPreferencesStore(database),
        history=SqlResponseHistoryStore(database),
        schedules=SqlReminderScheduleStore(database),
        fallback_delay=timedelta(hours=6),
        timezone=TOKYO,
        calendar=calendar,
        thinking_window=thinking_window,
    )


# --- 予定を避ける ----------------------------------------------------------


def test_予定表を購読していなければ既定の時刻のまま(database):
    decision = registry_for(database).decide(topic(), NOW)

    assert decision.scheduled_at == local(2026, 9, 5, 20)
    assert decision.rationale.kind == "default_rule"


def test_空いていれば予定表があってもずらさない(database):
    calendar = StubCalendar((local(2026, 9, 5, 14), local(2026, 9, 5, 15)))

    decision = registry_for(database, calendar=calendar).decide(topic(), NOW)

    assert decision.scheduled_at == local(2026, 9, 5, 20)


def test_予定に重なる時刻は予定の終わりへ送られる(database):
    calendar = StubCalendar((local(2026, 9, 5, 19, 30), local(2026, 9, 5, 21)))

    decision = registry_for(database, calendar=calendar).decide(topic(), NOW)

    assert decision.scheduled_at == local(2026, 9, 5, 21)


def test_考える余白に食い込む予定も避ける(database):
    # 予定の始まりちょうどに通知しても、そこに考える時間はない
    calendar = StubCalendar((local(2026, 9, 5, 20, 15), local(2026, 9, 5, 21)))

    decision = registry_for(
        database, calendar=calendar, thinking_window=timedelta(minutes=30)
    ).decide(topic(), NOW)

    assert decision.scheduled_at == local(2026, 9, 5, 21)


def test_予定が続いていれば最後の終わりまで送る(database):
    # 手前の予定の終わりへ送っても、次の予定にそのまま入り込むだけである
    calendar = StubCalendar(
        (local(2026, 9, 5, 19, 45), local(2026, 9, 5, 20, 15)),
        (local(2026, 9, 5, 20, 10), local(2026, 9, 5, 22)),
    )

    decision = registry_for(database, calendar=calendar).decide(topic(), NOW)

    assert decision.scheduled_at == local(2026, 9, 5, 22)


def test_予定が終わった直後は空いているとみなす(database):
    # 終端は排他。終わりちょうどを埋まっていると数えると、切れ目が消える
    calendar = StubCalendar((local(2026, 9, 5, 19), local(2026, 9, 5, 20)))

    decision = registry_for(
        database, calendar=calendar, thinking_window=timedelta(0)
    ).decide(topic(), NOW)

    assert decision.scheduled_at == local(2026, 9, 5, 20)


# --- 根拠（要件 2.4, 10.4） ------------------------------------------------


def test_予定で送った事実が根拠に残る(database):
    calendar = StubCalendar((local(2026, 9, 5, 19, 30), local(2026, 9, 5, 21)))

    rationale = registry_for(database, calendar=calendar).decide(topic(), NOW).rationale

    assert rationale.kind == "calendar_shift"
    assert "予定" in rationale.detail
    assert "既定ルール" in rationale.detail, "元の決定理由が失われている"


def test_予定で送っても決定したポリシーの識別は保たれる(database):
    calendar = StubCalendar((local(2026, 9, 5, 19, 30), local(2026, 9, 5, 21)))

    rationale = registry_for(database, calendar=calendar).decide(topic(), NOW).rationale

    assert rationale.policy_name == "default_rule"


# --- 抑止時間帯との併存（要件 2.3） ----------------------------------------


def test_予定を避けた先が抑止時間帯なら明けまで送る(database):
    # 予定を避けて送った先が抑止に入る、という連鎖が起きうる
    calendar = StubCalendar((local(2026, 9, 5, 19, 30), local(2026, 9, 5, 23, 30)))

    decision = registry_for(
        database, calendar=calendar,
        quiet_hours=QuietHours(start=time(23, 0), end=time(7, 0)),
    ).decide(topic(), NOW)

    assert decision.scheduled_at == local(2026, 9, 6, 7)


def test_抑止と予定の双方で送ったことが根拠に残る(database):
    calendar = StubCalendar((local(2026, 9, 5, 19, 30), local(2026, 9, 5, 23, 30)))

    rationale = registry_for(
        database, calendar=calendar,
        quiet_hours=QuietHours(start=time(23, 0), end=time(7, 0)),
    ).decide(topic(), NOW).rationale

    assert rationale.kind == "quiet_hours_and_calendar_shift"
    assert "予定" in rationale.detail
    assert "通知しない時間帯" in rationale.detail


def test_抑止の明けが埋まっていればさらに送る(database):
    calendar = StubCalendar((local(2026, 9, 6, 6, 30), local(2026, 9, 6, 9)))

    decision = registry_for(
        database, calendar=calendar,
        quiet_hours=QuietHours(start=time(19, 0), end=time(7, 0)),
    ).decide(topic(), NOW)

    assert decision.scheduled_at == local(2026, 9, 6, 9)


# --- 打ち切り --------------------------------------------------------------


def test_予定が延々と続いても決定を返す(database):
    # 予定表が真っ黒だという理由で考えごとを宙に浮かせない
    intervals = tuple(
        (local(2026, 9, 5, 20) + timedelta(hours=i), local(2026, 9, 5, 20) + timedelta(hours=i + 1))
        for i in range(48)
    )
    calendar = StubCalendar(*intervals)

    decision = registry_for(database, calendar=calendar).decide(topic(), NOW)

    assert decision.scheduled_at > NOW
    assert decision.rationale is not None
