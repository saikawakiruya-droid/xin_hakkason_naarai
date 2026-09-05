"""利用者設定とデータ削除の面のテスト（要件 2.3, 2.7, 6.2, 6.4, 7.2, 9.3, 9.4）。

いずれも保存も削除も実装済みだったが、利用者から呼ぶ経路がなかった。
呼べない機能は、あるとは言えない。
"""
from datetime import UTC, datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient
from tests.support.wiring import seed_preferences, timing_registry

from thought_recall.adapters.link_issuer import AnswerLinkIssuer
from thought_recall.adapters.persistence.repositories import (
    SqlAnswerLinkTokenStore,
    SqlAnswerStore,
    SqlDeliveryLogStore,
    SqlDetectionStore,
    SqlQuestionStore,
    SqlReminderScheduleStore,
    SqlScheduleOverrideStore,
    SqlSuggestionFeedbackStore,
    SqlThoughtTopicStore,
    SqlUserPreferencesStore,
)
from thought_recall.adapters.web.app import WebDependencies, create_app
from thought_recall.application.answers import AnswerRecordingService
from thought_recall.application.detection.normalizer import (
    ExactMatcher,
    QuestionResolver,
    TextQuestionNormalizer,
)
from thought_recall.application.purge import UserDataPurgeService
from thought_recall.application.registration import TopicRegistrationService
from thought_recall.application.suggestion import SuggestionGenerator
from thought_recall.domain.preferences import QuietHours, UserPreferences

TOKYO = ZoneInfo("Asia/Tokyo")
NOW = datetime(2026, 9, 5, 3, 0, tzinfo=UTC)
USER = "u1"
TOKEN = {"t": "console-secret"}

# 保存できる形の最小の送信。個々のテストは検証したい項目だけを上書きする
FORM = {
    "daily_limit": "5",
    "max_detected_items": "2",
    "no_response_hours": "3",
    "auto_include_enabled": "on",
}


@pytest.fixture()
def ctx(database, fixed_clock):
    fixed_clock.set(NOW)
    preferences = SqlUserPreferencesStore(database)
    seed_preferences(database)
    topics = SqlThoughtTopicStore(database)
    schedules = SqlReminderScheduleStore(database)
    answer_store = SqlAnswerStore(database)
    overrides = SqlScheduleOverrideStore(database)
    feedback = SqlSuggestionFeedbackStore(database)
    restored: list[str] = []

    def restore() -> None:
        restored.append("restored")
        preferences.save(
            UserPreferences(
                user_id=USER, quiet_hours=None, daily_limit=5,
                max_detected_items=2, auto_include_enabled=True,
                common_opt_in=False, no_response_timeout=timedelta(hours=3),
            )
        )

    registration = TopicRegistrationService(
        topics=topics,
        questions=QuestionResolver(
            store=SqlQuestionStore(database), normalizer=TextQuestionNormalizer(),
            matcher=ExactMatcher(), clock=fixed_clock,
        ),
        clock=fixed_clock, schedules=schedules, overrides=overrides,
        timing=timing_registry(database, fixed_clock),
    )
    deps = WebDependencies(
        links=AnswerLinkIssuer(
            tokens=SqlAnswerLinkTokenStore(database),
            base_url="http://host:8000", ttl=timedelta(hours=12),
        ),
        answers=AnswerRecordingService(
            answers=answer_store, topics=topics, schedules=schedules
        ),
        answer_store=answer_store,
        questions=SqlQuestionStore(database),
        topics=topics,
        registration=registration,
        detections=SqlDetectionStore(database),
        suggestions=SuggestionGenerator(answers=answer_store, feedback=feedback),
        dispatch=None,
        deliveries=SqlDeliveryLogStore(database),
        clock=fixed_clock,
        console_token="console-secret",
        min_suggestion_history=3,
        schedules=schedules,
        timezone=TOKYO,
        overrides=overrides,
        feedback=feedback,
        preferences=preferences,
        purge=UserDataPurgeService(database=database),
        restore_preferences=restore,
    )
    return {
        "client": TestClient(create_app(deps)), "preferences": preferences,
        "registration": registration, "topics": topics, "answers": answer_store,
        "restored": restored, "database": database,
    }


# --- 到達制御（要件 9.1） --------------------------------------------------


def test_設定画面はコンソールの到達制御を受ける(ctx):
    assert ctx["client"].get("/settings").status_code == 401


def test_設定の保存もコンソールの到達制御を受ける(ctx):
    response = ctx["client"].post("/settings", data=FORM)

    assert response.status_code == 401


def test_削除もコンソールの到達制御を受ける(ctx):
    response = ctx["client"].post("/settings/purge", data={"confirmation": "削除する"})

    assert response.status_code == 401


# --- 設定の提示と保存 ------------------------------------------------------


def test_現在の設定が画面に出る(ctx):
    ctx["preferences"].save(
        UserPreferences(
            user_id=USER, quiet_hours=QuietHours(start=time(23, 0), end=time(7, 0)),
            daily_limit=4, max_detected_items=1, auto_include_enabled=True,
            common_opt_in=False, no_response_timeout=timedelta(hours=2),
        )
    )

    body = ctx["client"].get("/settings", params=TOKEN).text

    assert "23:00" in body and "07:00" in body
    assert 'value="4"' in body


def test_抑止時間帯を設定できる(ctx):
    ctx["client"].post(
        "/settings", params=TOKEN,
        data={**FORM, "quiet_enabled": "on", "quiet_start": "23:00", "quiet_end": "07:00"},
    )

    quiet_hours = ctx["preferences"].require(USER).quiet_hours
    assert quiet_hours == QuietHours(start=time(23, 0), end=time(7, 0))


def test_抑止時間帯を外せる(ctx):
    ctx["client"].post(
        "/settings", params=TOKEN,
        data={**FORM, "quiet_enabled": "on", "quiet_start": "23:00", "quiet_end": "07:00"},
    )

    ctx["client"].post("/settings", params=TOKEN, data=FORM)

    assert ctx["preferences"].require(USER).quiet_hours is None


def test_1日の上限を変更できる(ctx):
    ctx["client"].post("/settings", params=TOKEN, data={**FORM, "daily_limit": "2"})

    assert ctx["preferences"].require(USER).daily_limit == 2


def test_自動組み込みを無効にできる(ctx):
    # 要件 6.4: 無効なら検出結果を一切含めない
    ctx["client"].post(
        "/settings", params=TOKEN,
        data={k: v for k, v in FORM.items() if k != "auto_include_enabled"},
    )

    assert ctx["preferences"].require(USER).auto_include_enabled is False
    assert ctx["preferences"].require(USER).detected_item_allowance() == 0


def test_集団的な傾向分析への参加を選べる(ctx):
    # 要件 9.3: 参加しない選択が取れること自体が要件である
    ctx["client"].post("/settings", params=TOKEN, data={**FORM, "common_opt_in": "on"})

    assert ctx["preferences"].require(USER).participates_in_common_detection() is True


def test_無応答と見なすまでの時間を変更できる(ctx):
    ctx["client"].post("/settings", params=TOKEN, data={**FORM, "no_response_hours": "6"})

    assert ctx["preferences"].require(USER).no_response_timeout == timedelta(hours=6)


# --- 入力の差し戻し（要件 1.3 と同じ考え方） --------------------------------


def test_数値でない上限は差し戻される(ctx):
    response = ctx["client"].post(
        "/settings", params=TOKEN, data={**FORM, "daily_limit": "たくさん"}
    )

    assert response.status_code == 400
    assert ctx["preferences"].require(USER).daily_limit == 5, "壊れた値で保存された"


def test_0件の上限は差し戻される(ctx):
    # 上限 0 は「通知しない」であって、抑止時間帯とは別の概念になってしまう
    response = ctx["client"].post(
        "/settings", params=TOKEN, data={**FORM, "daily_limit": "0"}
    )

    assert response.status_code == 400


def test_解釈できない抑止時間帯は差し戻される(ctx):
    response = ctx["client"].post(
        "/settings", params=TOKEN,
        data={**FORM, "quiet_enabled": "on", "quiet_start": "よる", "quiet_end": "あさ"},
    )

    assert response.status_code == 400
    assert ctx["preferences"].require(USER).quiet_hours is None


def test_開始と終了が同じ抑止時間帯は差し戻される(ctx):
    # 常時抑止か抑止なしかが決まらない（domain: QuietHours の約束）
    response = ctx["client"].post(
        "/settings", params=TOKEN,
        data={**FORM, "quiet_enabled": "on", "quiet_start": "23:00", "quiet_end": "23:00"},
    )

    assert response.status_code == 400


# --- データ削除（要件 9.4） ------------------------------------------------


def seed_data(ctx):
    topic = ctx["registration"].register(user_id=USER, body="夕食の献立").topic
    return topic


def test_確認の語がなければ削除しない(ctx):
    topic = seed_data(ctx)

    response = ctx["client"].post("/settings/purge", params=TOKEN, data={})

    assert response.status_code == 400
    assert ctx["topics"].get(topic.id) is not None


def test_確認の語が違えば削除しない(ctx):
    topic = seed_data(ctx)

    response = ctx["client"].post(
        "/settings/purge", params=TOKEN, data={"confirmation": "はい"}
    )

    assert response.status_code == 400
    assert ctx["topics"].get(topic.id) is not None


def test_確認したうえで削除できる(ctx):
    topic = seed_data(ctx)

    response = ctx["client"].post(
        "/settings/purge", params=TOKEN, data={"confirmation": "削除する"}
    )

    assert response.status_code == 200
    assert ctx["topics"].get(topic.id) is None


def test_削除の完了が利用者に提示される(ctx):
    # 要件 9.4 は削除だけでなく、完了の提示までを求める
    seed_data(ctx)

    body = ctx["client"].post(
        "/settings/purge", params=TOKEN, data={"confirmation": "削除する"}
    ).text

    assert "削除した" in body
    assert "残っていない" in body


def test_削除後も設定が置き直され使い続けられる(ctx):
    # 設定ごと消えると、次の登録が「利用者設定が未設定」で止まる
    seed_data(ctx)

    ctx["client"].post("/settings/purge", params=TOKEN, data={"confirmation": "削除する"})

    assert ctx["restored"] == ["restored"]
    assert ctx["client"].get("/settings", params=TOKEN).status_code == 200


def test_削除は全テーブルに及ぶ(ctx):
    seed_data(ctx)

    ctx["client"].post("/settings/purge", params=TOKEN, data={"confirmation": "削除する"})

    with ctx["database"].session() as session:
        for table in UserDataPurgeService.user_owned_tables():
            if table.name == "user_preferences":
                continue  # 置き直される。残っているのは削除漏れではない
            remaining = session.execute(
                table.select().where(table.c.user_id == USER)
            ).all()
            assert remaining == [], f"{table.name} に残っている"


# --- 導線 ------------------------------------------------------------------


def test_設定画面への導線が各面に現れる(ctx):
    body = ctx["client"].get("/topics", params=TOKEN).text

    assert "/settings" in body
