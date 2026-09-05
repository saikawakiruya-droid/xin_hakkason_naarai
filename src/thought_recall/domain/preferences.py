"""利用者設定と、それを直接参照する判定。

しきい値の置き場をここに集約する。判定ロジック側に既定値を埋め込むと、
運用データでしきい値を調整するという本システムの前提が崩れる
（steering: testing.md）。したがって本モジュールも既定値を持たない。

判定を設定と同じ場所に置いているのは、しきい値と、それを解釈する規則を
離すと「どの値が何を決めるのか」が追えなくなるためである。ここにあるのは
純粋な述語だけで、永続化も現在時刻の取得も行わない。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, time, timedelta, tzinfo


class PreferencesNotConfigured(LookupError):
    """利用者設定が存在しない。

    既定値で代替せず失敗として扱う。黙って既定値が使われると、意図しない
    時間帯へ通知が飛び、その事実が根拠にも残らない。
    """

    def __init__(self, user_id: str) -> None:
        self.user_id = user_id
        super().__init__(f"利用者設定が未設定である: {user_id}")


@dataclass(frozen=True)
class QuietHours:
    """通知を受け取らない時間帯（要件 2.3）。利用者のローカル時刻で解釈する。

    `start > end` は日付境界をまたぐ指定（23:00-07:00）を表す。夜間の抑止は
    この形になるのが通常であり、例外ではなく主たる用法として扱う。
    終了時刻ちょうどは通知可能とする（半開区間）。
    """

    start: time
    end: time

    def __post_init__(self) -> None:
        if self.start == self.end:
            raise ValueError(
                "抑止時間帯の開始と終了は異なる時刻にすること。"
                "同一だと常時抑止か抑止なしかが決まらない。抑止なしは None で表す"
            )

    @property
    def crosses_midnight(self) -> bool:
        return self.start > self.end

    def contains(self, local_moment: datetime) -> bool:
        """利用者ローカル時刻の瞬間が抑止時間帯に含まれるか。"""
        at = local_moment.timetz().replace(tzinfo=None)
        if self.crosses_midnight:
            return at >= self.start or at < self.end
        return self.start <= at < self.end

    def format(self) -> str:
        return f"{self.start:%H:%M}-{self.end:%H:%M}"

    @classmethod
    def parse(cls, text: str) -> QuietHours:
        start_text, _, end_text = text.partition("-")
        return cls(
            start=time.fromisoformat(start_text.strip()),
            end=time.fromisoformat(end_text.strip()),
        )


@dataclass(frozen=True)
class UserPreferences:
    """利用者ごとのしきい値（要件 2.3, 2.7, 6.2, 6.4, 7.2, 9.3）。

    タイムゾーンを持たないのは意図的で、利用者の時刻情報は隣接する仕組みから
    与えられる（requirements.md: Adjacent expectations）。判定には呼び出し側が
    渡す。
    """

    user_id: str
    quiet_hours: QuietHours | None
    daily_limit: int
    max_detected_items: int
    auto_include_enabled: bool
    common_opt_in: bool
    no_response_timeout: timedelta

    def is_quiet(self, moment: datetime, timezone: tzinfo) -> bool:
        """要件 2.3: 抑止時間帯の判定。必ず利用者ローカル時刻へ変換してから行う。"""
        if self.quiet_hours is None:
            return False
        if moment.tzinfo is None:
            raise ValueError("naive な datetime では時間帯を判定できない")
        return self.quiet_hours.contains(moment.astimezone(timezone))

    def allows_more_deliveries_today(self, delivered_today: int) -> bool:
        """要件 2.7: 当日すでに `delivered_today` 件配信済みのとき、さらに配信できるか。"""
        return delivered_today < self.daily_limit

    def detected_item_allowance(self) -> int:
        """要件 6.2, 6.4: 1件の通知に自動で組み込める検出結果の件数。

        無効化されている場合は 0。「上限が 0」と「無効」を別の状態にせず、
        組み込み側の分岐を1本に保つ。
        """
        return self.max_detected_items if self.auto_include_enabled else 0

    def is_no_response(self, *, delivered_at: datetime, now: datetime) -> bool:
        """要件 7.2: 配信から経過時間を過ぎても回答がない状態か。

        無応答は観測できる事象ではなくタイムアウトによる確定である
        （design.md「無応答の定義」）。現在時刻は引数で受け取る。
        """
        return now - delivered_at >= self.no_response_timeout

    def participates_in_common_detection(self) -> bool:
        """要件 9.3: 集団的な傾向分析の集計対象に含めてよいか。"""
        return self.common_opt_in
