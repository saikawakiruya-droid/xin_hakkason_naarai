"""タイミング決定ポリシーの契約とレジストリ（要件 2.1, 2.4, 2.5, 10.4）。

再通知タイミングの決定方法は未確定である（requirements.md 要件2 冒頭）。
これを恒久的な未決定として扱わず、複数のポリシーを差し替えられる構造に変換し、
運用データ（要件 10.1）で選び直せるようにする。

したがって本モジュールの中心は「どう決めるか」ではなく、
**決めたことを必ず説明できる形にする**ことにある。
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime, timedelta, tzinfo
from typing import Protocol

from thought_recall.domain.entities import ReminderSchedule, ThoughtTopic
from thought_recall.domain.ports import (
    BusyCalendar,
    ReminderScheduleStore,
    ResponseHistoryStore,
    UserPreferencesStore,
)
from thought_recall.domain.preferences import QuietHours, UserPreferences
from thought_recall.domain.values import ResponseRecord, TimingDecision, TimingRationale

FALLBACK_POLICY_NAME = "fallback"

# 抑止時間帯と予定が交互に当たる場合の打ち切り。ずらした先がまた埋まる、が
# 続きうるため上限を置く。打ち切っても通知は出す——予定表が真っ黒だという
# 理由で考えごとを宙に浮かせるほうが害が大きい
MAX_SHIFTS = 8


class NoCalendar:
    """予定表を購読していないときの既定。常に「空いている」と答える。

    `None` で分岐させないために置く。予定表の有無を呼び出し側の分岐にすると、
    その分岐が時刻決定のあらゆる経路へ散らばる。
    """

    def busy_between(
        self, start: datetime, end: datetime
    ) -> Sequence[tuple[datetime, datetime]]:
        return ()


NO_CALENDAR = NoCalendar()


class NoPolicyDecided(RuntimeError):
    """ポリシーが不正な決定を返した。

    フォールバックで代替できるのは「決定できなかった」場合だけである。
    根拠のない決定や過去の時刻は、代替すると誤りが黙って通るため失敗にする。
    """


class TimingPolicy(Protocol):
    """再通知予定時刻を決める実装。複数が併存することを前提とする。

    決定できないときは `None` を返す。これは失敗ではなく「このポリシーの
    出番ではない」という正常な結果である。
    """

    name: str

    def decide(
        self,
        topic: ThoughtTopic,
        now: datetime,
        preferences: UserPreferences,
        history: Sequence[ResponseRecord],
    ) -> TimingDecision | None: ...


class TimingPolicyRegistry:
    """ポリシーを登録順に評価し、決定に根拠を添えて返す。

    利用者設定と応答履歴を自ら取得して各ポリシーへ渡す。呼び出し側に
    これらを要求しないのは、取得元がポリシーの関心事であり、登録・配信の
    各文脈で重複させないためである。
    """

    def __init__(
        self,
        *,
        policies: Sequence[TimingPolicy],
        preferences: UserPreferencesStore,
        history: ResponseHistoryStore,
        schedules: ReminderScheduleStore,
        fallback_delay: timedelta,
        timezone: tzinfo,
        calendar: BusyCalendar = NO_CALENDAR,
        thinking_window: timedelta = timedelta(0),
    ) -> None:
        self._policies = list(policies)
        self._preferences = preferences
        self._history = history
        self._schedules = schedules
        self._fallback_delay = fallback_delay
        self._timezone = timezone
        self._calendar = calendar
        # 通知を受けてから考えるのに要る余白。0 なら予定の重なりだけを見る。
        # 予定の切れ目ちょうどに通知しても、そこに考える時間はない
        self._thinking_window = thinking_window

    def decide(self, topic: ThoughtTopic, now: datetime) -> TimingDecision:
        """予定時刻を決める。根拠は常に非 null。"""
        preferences = self._preferences.require(topic.user_id)
        history = self._history.list_for_user(topic.user_id)

        for policy in self._policies:
            decision = policy.decide(topic, now, preferences, history)
            if decision is None:
                continue
            return self._adjusted(self._validated(decision, policy, now), preferences)

        return self._adjusted(self._fallback(now), preferences)

    def schedule(self, topic: ThoughtTopic, now: datetime) -> ReminderSchedule:
        """決定し、予定と根拠を保存する（要件 2.4, 10.4）。

        繰り延べ回数は保存側が引き継ぐ。時刻の再決定は繰り延べの履歴を
        リセットしない。
        """
        decision = self.decide(topic, now)
        return self._schedules.save(
            ReminderSchedule(
                topic_id=topic.id,
                user_id=topic.user_id,
                scheduled_at=decision.scheduled_at,
                rationale=decision.rationale,
            )
        )

    def _validated(
        self, decision: TimingDecision, policy: TimingPolicy, now: datetime
    ) -> TimingDecision:
        if decision.rationale is None:
            raise NoPolicyDecided(
                f"ポリシー {policy.name} が根拠のない決定を返した。"
                "根拠のない予定時刻は要件 2.4 と 10.4 を満たさない"
            )
        if decision.scheduled_at <= now:
            raise NoPolicyDecided(
                f"ポリシー {policy.name} が過去の時刻を返した: {decision.scheduled_at}"
            )
        return decision

    def _adjusted(
        self, decision: TimingDecision, preferences: UserPreferences
    ) -> TimingDecision:
        """決まった時刻を、実際に考えられる時刻へ寄せる（要件 2.3 とカレンダー連携）。

        個々のポリシーではなくレジストリの後処理として適用する。ポリシー側に
        置くと、ポリシーが増えるたびに同じ判断が複製され、フォールバックのように
        ポリシーを経由しない経路で抜け落ちる。

        抑止時間帯と予定は互いを誘発する。予定を避けて送った先が抑止時間帯に
        入る、その明けがまた埋まっている、という連鎖が起きるため、安定するまで
        繰り返し、`MAX_SHIFTS` で打ち切る。
        """
        at = decision.scheduled_at
        shifted_by_quiet = False
        shifted_by_calendar = False

        for _ in range(MAX_SHIFTS):
            after_quiet = self._quiet_hours_end_after(at, preferences)
            if after_quiet is not None:
                at = after_quiet
                shifted_by_quiet = True
                continue
            after_busy = self._free_moment_after(at)
            if after_busy is not None:
                at = after_busy
                shifted_by_calendar = True
                continue
            break

        if not (shifted_by_quiet or shifted_by_calendar):
            return decision

        reasons = []
        if shifted_by_quiet and preferences.quiet_hours is not None:
            reasons.append(
                f"通知しない時間帯（{preferences.quiet_hours.format()}）に入る"
            )
        if shifted_by_calendar:
            reasons.append("予定が入っている")

        return TimingDecision(
            scheduled_at=at,
            rationale=TimingRationale(
                kind=self._shift_kind(shifted_by_quiet, shifted_by_calendar),
                policy_name=decision.rationale.policy_name,
                detail=(
                    f"{decision.rationale.detail}。ただし"
                    f"{'、'.join(reasons)}ので、空いているところへずらした"
                ),
            ),
        )

    @staticmethod
    def _shift_kind(by_quiet: bool, by_calendar: bool) -> str:
        if by_quiet and by_calendar:
            return "quiet_hours_and_calendar_shift"
        return "quiet_hours_shift" if by_quiet else "calendar_shift"

    def _quiet_hours_end_after(
        self, at: datetime, preferences: UserPreferences
    ) -> datetime | None:
        """抑止時間帯に入っていれば、明けた直後の時刻を返す。入っていなければ None。"""
        quiet_hours = preferences.quiet_hours
        if quiet_hours is None:
            return None
        local_moment = at.astimezone(self._timezone)
        if not quiet_hours.contains(local_moment):
            return None
        return self._first_allowed_after(local_moment, quiet_hours)

    def _free_moment_after(self, at: datetime) -> datetime | None:
        """考える余白が予定で埋まっていれば、重なった予定が終わる時刻を返す。

        重なりが複数あるときは最も遅い終わりへ送る。手前の予定の終わりへ
        送っても、次の予定にそのまま入り込むだけで一巡ぶんを空費する。
        """
        busy = self._calendar.busy_between(at, at + self._thinking_window)
        if not busy:
            return None
        return max(end for _, end in busy)

    def _first_allowed_after(
        self, local_moment: datetime, quiet_hours: QuietHours
    ) -> datetime:
        """抑止が解除される直近の時刻を UTC で返す。

        日付境界をまたぐ指定（23:00-07:00）では、開始時刻以降にいるか解除時刻の
        手前にいるかで、解除が当日か翌日かが変わる。
        """
        end_today = local_moment.replace(
            hour=quiet_hours.end.hour,
            minute=quiet_hours.end.minute,
            second=0,
            microsecond=0,
        )
        if end_today <= local_moment:
            end_today += timedelta(days=1)
        return end_today.astimezone(UTC)

    def _fallback(self, now: datetime) -> TimingDecision:
        """要件 2.5: 決定できないときの代替時刻。既定値が使われた事実を残す。"""
        return TimingDecision(
            scheduled_at=now + self._fallback_delay,
            rationale=TimingRationale(
                kind="fallback",
                policy_name=FALLBACK_POLICY_NAME,
                detail=(
                    "決め手がなかったので、"
                    f"代わりに {self._fallback_delay} 後にした"
                ),
            ),
        )
