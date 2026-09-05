"""スケジューラ（要件 3.1, 7.2）。

APScheduler を薄く包む。**予定1件ごとにジョブを作らない。** 一定間隔で
「予定時刻に到達したもの」を問い合わせる形にしてある。理由は再起動にある。

プロセスが落ちている間に予定時刻を過ぎた場合、ジョブ方式では発火が失われるか
misfire の設定に依存する。到達済みを問い合わせる方式なら、起動後の最初の
巡回で自然に拾い直せる（要件: プロセス再起動後、予定時刻を過ぎたトピックから
処理を再開する）。
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta

from apscheduler.jobstores.memory import MemoryJobStore
from apscheduler.jobstores.sqlalchemy import SQLAlchemyJobStore
from apscheduler.schedulers.background import BackgroundScheduler
from sqlalchemy import Engine

# 巡回そのものはプロセスの付属物であり、起動のたびに作り直される。
# 永続ストアへ入れると呼び出し先を直列化できる必要が生じるうえ、
# 保存する意味もない。**永続化すべきは予定であって巡回ではない**——
# 予定は `reminder_schedule` が持つ
EPHEMERAL_STORE = "ephemeral"


class SchedulerAdapter:
    """配信と無応答判定を定期的に回す。

    ジョブストアを同一のデータベースに置くのは、Web サーバーと同一プロセスで
    動かす前提だからである。書き込み主体を1つに保てる。
    """

    def __init__(
        self,
        *,
        engine: Engine,
        dispatch_tick: Callable[[], None],
        no_response_tick: Callable[[], None],
        dispatch_interval: timedelta,
        no_response_interval: timedelta,
        calendar_tick: Callable[[], object] | None = None,
        calendar_interval: timedelta | None = None,
    ) -> None:
        persistent = SQLAlchemyJobStore(engine=engine)
        # 表を先に用意する。将来、直列化できる永続ジョブを足すときの置き場を
        # 同一のデータベース内に確保しておく（design.md: Physical Data Model）
        persistent.start(None, "default")
        self._scheduler = BackgroundScheduler(
            jobstores={"default": persistent, EPHEMERAL_STORE: MemoryJobStore()}
        )
        self._dispatch_tick = dispatch_tick
        self._no_response_tick = no_response_tick
        self._dispatch_interval = dispatch_interval
        self._no_response_interval = no_response_interval
        # 予定表の取り直し。購読していなければ巡回そのものを作らない
        self._calendar_tick = calendar_tick
        self._calendar_interval = calendar_interval

    @property
    def running(self) -> bool:
        return self._scheduler.running

    def start(self) -> None:
        # 巡回は揮発ストアへ置く。再起動のたびに作り直されるのが正しい
        self._scheduler.add_job(
            self._dispatch_tick,
            "interval",
            seconds=self._dispatch_interval.total_seconds(),
            id="dispatch_due",
            jobstore=EPHEMERAL_STORE,
            replace_existing=True,
        )
        self._scheduler.add_job(
            self._no_response_tick,
            "interval",
            seconds=self._no_response_interval.total_seconds(),
            id="evaluate_no_response",
            jobstore=EPHEMERAL_STORE,
            replace_existing=True,
        )
        if self._calendar_tick is not None and self._calendar_interval is not None:
            # 時刻決定の最中にネットワークへ出ないための巡回。決定は
            # 取得済みの内容だけを読む（adapters/calendar.py）
            self._scheduler.add_job(
                self._calendar_tick,
                "interval",
                seconds=self._calendar_interval.total_seconds(),
                id="refresh_calendar",
                jobstore=EPHEMERAL_STORE,
                replace_existing=True,
                # 起動直後に一度引く。初回まで待つと、最初の数十分は
                # 予定表がないのと同じ振る舞いになる
                next_run_time=datetime.now(UTC),
            )
        self._scheduler.start()

    def stop(self) -> None:
        if self._scheduler.running:
            self._scheduler.shutdown(wait=False)
