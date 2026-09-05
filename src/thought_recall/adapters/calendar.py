"""予定表の占有区間を ICS 購読から得る（要件 2.1 の拡張）。

**取るのは時間だけで、件名も参加者も取らない。** 通知時刻の決定に必要なのは
「その瞬間に考える余白があるか」であって、何の予定かではない。取らないと
決めておけば、考えごとの本文と同じ厳しさで守るべきデータが増えない（要件 9.1）。

取得の失敗を例外にしないのは、予定表が引けないことが通知を止める理由に
ならないからである。空を返せば、時刻決定は予定表がなかった頃の振る舞いへ
そのまま戻る。ネットワークの不調で考えごとが宙に浮くほうが害が大きい。

購読 URL は秘匿値である。これを知る者は利用者の予定を読めるため、ログにも
例外メッセージにも残さない。

購読していない場合の実装はここに置かない。`timing.policy.NO_CALENDAR` が担う——
「予定表を見ない」は取得手段の話ではなく、時刻決定側の既定だからである。
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Sequence
from datetime import UTC, date, datetime, time, timedelta

import httpx
import icalendar
import recurring_ical_events

# 1回の取得で先読みする期間。再通知の予定は数日から1週間先に置かれるため、
# それを覆う長さがあればよい。長くすると繰り返し予定の展開が重くなる
LOOKAHEAD = timedelta(days=14)

# 取得に失敗したときの本文サイズ上限。予定表は本来数十 KB に収まる。
# 上限を置くのは、購読 URL の向き先が変わったときに際限なく読み込まないため
MAX_BYTES = 8 * 1024 * 1024


class IcsBusyCalendar:
    """ICS URL を定期的に取得し、占有区間を記憶しておく。

    **時刻決定の最中にネットワークへ出ない。** 決定は配信の直前にも走るため、
    そこで数秒待たされると通知そのものが遅れる。取得はスケジューラの巡回から
    `refresh()` を呼んで行い、決定は記憶した内容だけを読む。

    まだ一度も取得できていない間は空を返す。起動直後に「予定表を読めていない」
    ことと「予定が入っていない」ことは区別できないが、どちらであっても
    通知を止めない、という同じ結論になる。
    """

    def __init__(
        self,
        *,
        ics_url: str,
        client: httpx.Client,
        clock_now: Callable[[], datetime],
        lookahead: timedelta = LOOKAHEAD,
    ) -> None:
        self._ics_url = ics_url
        self._client = client
        self._now = clock_now
        self._lookahead = lookahead
        # 巡回スレッドが書き、決定が読む。区間の並びごと差し替えるだけなので
        # ロックは短く済む
        self._lock = threading.Lock()
        self._busy: tuple[tuple[datetime, datetime], ...] = ()
        self._fetched_at: datetime | None = None

    @property
    def fetched_at(self) -> datetime | None:
        """最後に取得できた時刻。取得できていなければ `None`。"""
        with self._lock:
            return self._fetched_at

    def busy_between(
        self, start: datetime, end: datetime
    ) -> Sequence[tuple[datetime, datetime]]:
        with self._lock:
            busy = self._busy
        return tuple(
            (event_start, event_end)
            for event_start, event_end in busy
            if event_start < end and event_end > start
        )

    def refresh(self) -> bool:
        """予定表を取り直す。成功したら True。

        例外を送出しない。呼び出し元はスケジューラの巡回であり、そこで
        送出すると以後の巡回ごと止まりうる。
        """
        try:
            payload = self._fetch()
        except (httpx.HTTPError, ValueError):
            # URL を含めない。購読 URL は予定を読める鍵であり、
            # 例外メッセージ経由でログへ落ちる経路を作らない
            return False

        try:
            busy = self._extract(payload)
        except Exception:  # noqa: BLE001 — 予定表の書式は発行元ごとに幅がある
            # 解釈できない1件で全体を失うより、取得できなかったものとして扱う
            return False

        with self._lock:
            self._busy = busy
            self._fetched_at = self._now()
        return True

    def _fetch(self) -> bytes:
        response = self._client.get(self._ics_url, follow_redirects=True)
        response.raise_for_status()
        content = response.content
        if len(content) > MAX_BYTES:
            raise ValueError("予定表の応答が想定より大きい")
        return content

    def _extract(self, payload: bytes) -> tuple[tuple[datetime, datetime], ...]:
        """先読み期間に重なる予定を、繰り返しを展開したうえで区間へ変換する。

        繰り返し予定を展開するのは、埋まっている時間の大半が定例だからである。
        展開しなければ、毎週の打ち合わせがすべて素通りする。
        """
        calendar = icalendar.Calendar.from_ical(payload)
        start = self._now()
        end = start + self._lookahead

        intervals: list[tuple[datetime, datetime]] = []
        for event in recurring_ical_events.of(calendar).between(start, end):
            interval = self._interval(event)
            if interval is not None:
                intervals.append(interval)
        return tuple(sorted(intervals))

    def _interval(self, event) -> tuple[datetime, datetime] | None:
        """1件の予定を UTC の区間へ変換する。

        終日予定はその日を丸ごと占有として扱う。終日の予定がある日は、
        通常その日の過ごし方そのものが変わる。
        """
        started = getattr(event.get("DTSTART"), "dt", None)
        ended = getattr(event.get("DTEND"), "dt", None)
        if started is None:
            return None

        if isinstance(started, datetime):
            if ended is None or not isinstance(ended, datetime):
                return None
            return (self._as_utc(started), self._as_utc(ended))

        if isinstance(started, date):
            # 終日予定。DTEND は排他的な日付なので、無ければ翌日とみなす
            finish = ended if isinstance(ended, date) and not isinstance(ended, datetime) else None
            finish = finish or started + timedelta(days=1)
            return (
                datetime.combine(started, time.min, tzinfo=UTC),
                datetime.combine(finish, time.min, tzinfo=UTC),
            )
        return None

    @staticmethod
    def _as_utc(moment: datetime) -> datetime:
        """タイムゾーンを持たない時刻は UTC とみなす。

        発行元によっては浮動時刻（タイムゾーンなし）で書かれる。捨てるより、
        どこかに寄せて占有として数えるほうが、埋まった時間を見落とさない。
        """
        if moment.tzinfo is None:
            return moment.replace(tzinfo=UTC)
        return moment.astimezone(UTC)
