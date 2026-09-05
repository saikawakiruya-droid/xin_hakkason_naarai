"""依存の結線と起動（タスク 9.1）。

**唯一の合成地点である。** 各層は自分より外側を知らないため、実際の実装を
選んで束ねる場所が1つ必要になる。ここがそれで、ここ以外に組み立てを書かない。

運用で調整するしきい値もここに集める。判定ロジックに既定値を埋め込まないと
決めた以上（steering: testing.md）、値そのものはどこかに置かねばならず、
「調整するならここ」と一目で分かる場所に固めるのが最も安全である。
利用者ごとに変わる設定（抑止時間帯、1日の上限など）は `user_preferences` が持つ。
"""

from __future__ import annotations

from collections.abc import Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import time, timedelta
from typing import Any

import httpx

from thought_recall.adapters.calendar import IcsBusyCalendar
from thought_recall.adapters.clock import SystemClock
from thought_recall.adapters.discord_sender import DiscordWebhookSender
from thought_recall.adapters.link_issuer import AnswerLinkIssuer
from thought_recall.adapters.persistence.database import Database
from thought_recall.adapters.persistence.repositories import (
    SqlAnswerLinkTokenStore,
    SqlAnswerStore,
    SqlDeliveryLogStore,
    SqlDetectionStore,
    SqlQuestionStore,
    SqlReminderScheduleStore,
    SqlResponseHistoryStore,
    SqlScheduleOverrideStore,
    SqlSuggestionFeedbackStore,
    SqlThoughtTopicStore,
    SqlUserPreferencesStore,
)
from thought_recall.adapters.scheduler import SchedulerAdapter
from thought_recall.adapters.web.app import WebDependencies, create_app
from thought_recall.application.answers import AnswerRecordingService
from thought_recall.application.composer import ComposeLimits, NotificationComposer
from thought_recall.application.detection.common import CommonQuestionDetector
from thought_recall.application.detection.normalizer import (
    QuestionResolver,
    SimilarityMatcher,
    TextQuestionNormalizer,
)
from thought_recall.application.detection.recurring import RecurringQuestionDetector
from thought_recall.application.metrics import ResponseMetricsService
from thought_recall.application.no_response import NoResponseEvaluator
from thought_recall.application.purge import UserDataPurgeService
from thought_recall.application.registration import TopicRegistrationService
from thought_recall.application.suggestion import SuggestionGenerator
from thought_recall.application.timing.default_policy import (
    DefaultTimingPolicy,
    PeriodRule,
    UserSpecifiedPeriodPolicy,
)
from thought_recall.application.timing.demotion import NoResponseAwarePolicy
from thought_recall.application.timing.policy import NO_CALENDAR, TimingPolicyRegistry
from thought_recall.config import Settings
from thought_recall.domain.preferences import UserPreferences
from thought_recall.domain.values import RecurrenceThresholds

# 単一利用者のモックにおける固定の利用者。マルチユーザー化の際は認証が返す
MOCK_USER_ID = "u1"

# 希望時期の語をローカル時刻へ解決する規則。生活のリズムに属するもので、
# 普遍的な定義を持たないため設定として与える
PERIOD_RULES = {
    "今晩": PeriodRule(days_ahead=0, at=time(19, 0)),
    "今夜": PeriodRule(days_ahead=0, at=time(21, 0)),
    "明日の朝": PeriodRule(days_ahead=1, at=time(8, 0)),
    "明日": PeriodRule(days_ahead=1, at=time(20, 0)),
    "今週末": PeriodRule(days_ahead=5, at=time(10, 0)),
    "来週": PeriodRule(days_ahead=7, at=time(9, 0)),
}

# 既定ルールが選ぶ時刻。日中に浮かんだ考えごとを、夜の可処分時間に返す
DEFAULT_REMINDER_LOCAL_TIME = time(20, 0)
# 応答履歴で比較する時間帯の候補
CANDIDATE_LOCAL_HOURS = (8, 12, 20, 22)

# 運用データで見直す前提の値。ここが唯一の置き場
TUNING = {
    "fallback_delay": timedelta(hours=6),
    "failure_retry_delay": timedelta(minutes=30),
    "answer_link_ttl": timedelta(hours=24),
    "max_defer_count": 3,
    "budget_spread_days": 3,
    "max_total_items": 8,
    "min_suggestion_history": 3,
    "similarity_threshold": 0.85,
    "no_response_threshold": 0.5,
    "demotion_min_samples": 5,
    "common_min_users": 5,
    "common_period": timedelta(days=7),
    # 通知を受けてから考えるのに要る余白。予定がこの幅に食い込むなら、
    # 届いても考えられない。予定表を購読していないときは使われない
    "thinking_window": timedelta(minutes=30),
    "calendar_interval": timedelta(minutes=30),
    "dispatch_interval": timedelta(minutes=1),
    "no_response_interval": timedelta(minutes=5),
    "discord_default_retry_after": timedelta(seconds=5),
}

RECURRENCE_THRESHOLDS = RecurrenceThresholds(
    min_occurrences=3,
    window_tolerance_hours=1,
    max_rejections=3,
    lookback=timedelta(days=30),
)

# 初回起動時に置く利用者設定。以後は利用者が変更する
INITIAL_PREFERENCES = {
    "quiet_hours": None,
    "daily_limit": 5,
    "max_detected_items": 2,
    "auto_include_enabled": True,
    "common_opt_in": False,
    "no_response_timeout": timedelta(hours=3),
}


@dataclass
class Application:
    """組み上がった全体。テストと起動の双方がここから部品を取る。"""

    settings: Settings
    database: Database
    clock: Any
    # コマンドと画面が対象とする利用者。単一利用者のモックでは固定値で、
    # マルチユーザー化の際は認証が返す値に置き換わる
    user_id: str
    app: Any
    scheduler: SchedulerAdapter
    dispatch: Any
    registration: TopicRegistrationService
    answers: AnswerRecordingService
    answer_store: Any
    deliveries: Any
    schedules: Any
    preferences: Any
    timing: TimingPolicyRegistry
    no_response: NoResponseEvaluator
    purge: UserDataPurgeService
    # 削除の後に最小の設定を置き直す手続き。端末と画面の双方から呼ばれる
    restore_preferences: Any
    sender: Any
    # 予定表。購読していなければ常に空を返す既定が入る
    calendar: Any
    # 組み立てに使った部品。差し替えて別構成を作れるよう露出させる。
    # 隠すと、検証側が private 属性を辿ることになり結線の変更に脆くなる
    topics: Any
    questions: Any
    question_resolver: QuestionResolver
    overrides: Any
    detections: Any
    suggestions: SuggestionGenerator
    links: AnswerLinkIssuer
    metrics: ResponseMetricsService
    web_dependencies: WebDependencies


def build_application(
    *,
    env: Mapping[str, str],
    clock: Any = None,
    sender: Any = None,
) -> Application:
    """設定から全体を組み立てる。

    `clock` と `sender` を差し替えられるのは、時刻に依存する判断と外部への
    送信が、本システムで最も検証しにくい2点だからである。それ以外は本物を使う。
    """
    settings = Settings.from_env(env)
    clock = clock or SystemClock()
    database = Database(settings.database_path)
    database.create_schema()

    # --- 永続化 --------------------------------------------------------
    questions = SqlQuestionStore(database)
    topics = SqlThoughtTopicStore(database)
    schedules = SqlReminderScheduleStore(database)
    overrides = SqlScheduleOverrideStore(database)
    answer_store = SqlAnswerStore(database)
    deliveries = SqlDeliveryLogStore(database)
    detections = SqlDetectionStore(database)
    feedback = SqlSuggestionFeedbackStore(database)
    tokens = SqlAnswerLinkTokenStore(database)
    preferences = SqlUserPreferencesStore(database)
    history = SqlResponseHistoryStore(database)

    def restore_initial_preferences() -> None:
        """最小の設定を置き直す。

        初回起動と、利用者がデータを全消しした直後の 2箇所から呼ぶ。値の
        出どころを1つに保たないと、削除後だけ別の既定で復帰する事態が起きる。
        """
        preferences.save(
            UserPreferences(user_id=MOCK_USER_ID, **INITIAL_PREFERENCES)
        )

    if preferences.get(MOCK_USER_ID) is None:
        # 設定が空のまま起動できないと初回が成立しない。ここで最初の1件を置く
        restore_initial_preferences()

    # --- 送信（外部） --------------------------------------------------
    sender = sender or DiscordWebhookSender(
        webhook_url=settings.discord_webhook_url,
        client=httpx.Client(timeout=10.0),
        default_retry_after=TUNING["discord_default_retry_after"],
        clock_now=clock.now,
    )

    # --- 予定表（外部） ------------------------------------------------
    # 購読していなければ常に空を返す既定を入れる。呼び出し側に
    # 「予定表があるか」の分岐を持たせない
    calendar = (
        IcsBusyCalendar(
            ics_url=settings.calendar_ics_url,
            client=httpx.Client(timeout=10.0),
            clock_now=clock.now,
        )
        if settings.calendar_ics_url
        else NO_CALENDAR
    )

    # --- アプリケーション ----------------------------------------------
    metrics = ResponseMetricsService(deliveries=deliveries)
    resolver = QuestionResolver(
        store=questions,
        normalizer=TextQuestionNormalizer(),
        matcher=SimilarityMatcher(threshold=TUNING["similarity_threshold"]),
        clock=clock,
    )
    timing = TimingPolicyRegistry(
        policies=[
            # 順序が優先順位である。明示指定を最優先に置く（要件 2.2）
            UserSpecifiedPeriodPolicy(
                rules=PERIOD_RULES, timezone=settings.user_timezone
            ),
            NoResponseAwarePolicy(
                metrics=metrics,
                candidate_local_hours=CANDIDATE_LOCAL_HOURS,
                timezone=settings.user_timezone,
                no_response_threshold=TUNING["no_response_threshold"],
                min_samples=TUNING["demotion_min_samples"],
            ),
            DefaultTimingPolicy(
                local_time=DEFAULT_REMINDER_LOCAL_TIME,
                timezone=settings.user_timezone,
            ),
        ],
        preferences=preferences,
        history=history,
        schedules=schedules,
        fallback_delay=TUNING["fallback_delay"],
        timezone=settings.user_timezone,
        calendar=calendar,
        thinking_window=TUNING["thinking_window"],
    )
    registration = TopicRegistrationService(
        topics=topics, questions=resolver, clock=clock,
        schedules=schedules, overrides=overrides, timing=timing,
    )
    suggestions = SuggestionGenerator(answers=answer_store, feedback=feedback)
    recurring = RecurringQuestionDetector(
        topics=topics, questions=questions, detections=detections,
        timezone=settings.user_timezone,
    )
    links = AnswerLinkIssuer(
        tokens=tokens,
        base_url=settings.public_base_url,
        ttl=TUNING["answer_link_ttl"],
    )
    composer = NotificationComposer(
        recurring=recurring,
        common=CommonQuestionDetector(questions=questions),
        suggestions=suggestions,
        links=links,
        thresholds=RECURRENCE_THRESHOLDS,
        min_suggestion_history=TUNING["min_suggestion_history"],
        common_min_users=TUNING["common_min_users"],
        common_period=TUNING["common_period"],
    )
    answers = AnswerRecordingService(
        answers=answer_store, topics=topics, schedules=schedules, responses=metrics
    )

    from thought_recall.application.dispatch import ReminderDispatchService

    dispatch = ReminderDispatchService(
        topics=topics, schedules=schedules, deliveries=deliveries,
        preferences=preferences, timing=timing, composer=composer, sender=sender,
        timezone=settings.user_timezone,
        limits=ComposeLimits(
            max_detected_items=INITIAL_PREFERENCES["max_detected_items"],
            max_total_items=TUNING["max_total_items"],
        ),
        failure_retry_delay=TUNING["failure_retry_delay"],
        max_defer_count=TUNING["max_defer_count"],
        budget_spread_days=TUNING["budget_spread_days"],
        responses=metrics,
    )
    no_response = NoResponseEvaluator(
        deliveries=deliveries, topics=topics, schedules=schedules,
        preferences=preferences, timing=timing, responses=metrics,
    )

    purge = UserDataPurgeService(database=database)

    # --- スケジューラと Web ---------------------------------------------
    scheduler = SchedulerAdapter(
        engine=database.engine,
        dispatch_tick=lambda: dispatch.dispatch_due(clock.now()),
        no_response_tick=lambda: no_response.evaluate(clock.now()),
        dispatch_interval=TUNING["dispatch_interval"],
        no_response_interval=TUNING["no_response_interval"],
        calendar_tick=getattr(calendar, "refresh", None),
        calendar_interval=TUNING["calendar_interval"],
    )

    @asynccontextmanager
    async def lifespan(_app):
        """サーバーの生存期間にスケジューラを合わせる。

        別プロセスに分けないのは、SQLite への書き込み主体を1つに保つため
        （design.md: LocalWebApp）。
        """
        scheduler.start()
        try:
            yield
        finally:
            scheduler.stop()

    web_dependencies = WebDependencies(
        links=links,
        answers=answers,
        answer_store=answer_store,
        questions=questions,
        topics=topics,
        registration=registration,
        detections=detections,
        suggestions=suggestions,
        dispatch=dispatch,
        deliveries=deliveries,
        clock=clock,
        console_token=settings.console_token,
        min_suggestion_history=TUNING["min_suggestion_history"],
        recurring=recurring,
        recurrence_thresholds=RECURRENCE_THRESHOLDS,
        metrics=metrics,
        schedules=schedules,
        timezone=settings.user_timezone,
        overrides=overrides,
        feedback=feedback,
        preferences=preferences,
        purge=purge,
        restore_preferences=restore_initial_preferences,
        # 選択肢は解決規則そのものから作る。画面と規則が食い違うと、
        # 選んだ語が黙って既定へ落ちて、指定が効いていないことに気づけない
        periods=(("", "指定しない"), *((word, word) for word in PERIOD_RULES)),
    )
    web_app = create_app(web_dependencies, lifespan=lifespan)

    return Application(
        settings=settings, database=database, clock=clock, user_id=MOCK_USER_ID,
        app=web_app, scheduler=scheduler,
        dispatch=dispatch, registration=registration, answers=answers,
        answer_store=answer_store, deliveries=deliveries, schedules=schedules,
        preferences=preferences,
        timing=timing, no_response=no_response,
        purge=purge, restore_preferences=restore_initial_preferences, sender=sender,
        calendar=calendar,
        topics=topics, questions=questions, question_resolver=resolver,
        overrides=overrides, detections=detections, suggestions=suggestions,
        links=links, metrics=metrics, web_dependencies=web_dependencies,
    )


def main() -> None:
    """`python -m thought_recall.main` で起動する入口。

    端末から使う入口は `thought_recall.cli` にまとめてある。ここはそちらの
    起動コマンドを呼ぶだけで、二つの起動経路が別々に育たないようにする。
    """
    from thought_recall.cli import app as cli

    cli(["serve"])


if __name__ == "__main__":
    main()
