"""共通の問いの検出の契約のテスト（タスク 6.2 / 要件 5.1-5.5, 9.2, 9.3）。

完了条件: 通知の組み立てが、この検出器が空を返す前提で正常に動作する。

本フェーズでは振る舞いを実装しない。単一利用者では最小利用者数を満たす母集団が
存在せず、**空を返すことが仕様上正しい**（tasks.md「意図的な繰り延べ」）。
ここで確定させるのは契約と非識別集計の構造であり、マルチユーザー化の際に
スキーマ移行を伴わずに有効化できる形にすることが目的である。
"""
from datetime import UTC, datetime, timedelta

import pytest

from thought_recall.adapters.persistence.repositories import SqlQuestionStore
from thought_recall.application.detection.common import CommonQuestionDetector
from thought_recall.domain.values import QuestionRef

NOW = datetime(2026, 9, 5, 10, 0, tzinfo=UTC)
PERIOD_START = NOW - timedelta(days=7)


@pytest.fixture()
def detector(database) -> CommonQuestionDetector:
    return CommonQuestionDetector(questions=SqlQuestionStore(database))


def test_本フェーズでは常に空を返す(detector):
    # 単一利用者では最小利用者数を満たす母集団が存在しない（要件 5.4）
    assert detector.detect(PERIOD_START, NOW, min_users=2, excluded_users=[]) == []


def test_問いが存在していても空を返す(detector, database):
    SqlQuestionStore(database).add(
        QuestionRef(
            id="q1", normalized_text="年末の予定", representative_text="年末の予定",
            created_at=NOW,
        )
    )

    assert detector.detect(PERIOD_START, NOW, min_users=1, excluded_users=[]) == []


def test_期間と最小利用者数と除外対象を受け取る契約である(detector):
    # マルチユーザー化の際、この契約のまま中身だけを差し替えられること
    import inspect

    signature = inspect.signature(detector.detect)

    assert list(signature.parameters) == [
        "period_start", "period_end", "min_users", "excluded_users",
    ]


def test_集計は問いのまとまり単位の利用者数で行う(detector):
    # 要件 5.1 / 9.2: 個々の利用者を特定できる情報を返さない構造とする。
    # 返却型が利用者識別子を持たないことを、契約として固定する
    from thought_recall.domain.values import DetectedQuestion

    assert "user_id" not in DetectedQuestion.__dataclass_fields__
    assert "user_ids" not in DetectedQuestion.__dataclass_fields__


def test_傾向分析を無効化した利用者を除外できる契約である(detector):
    # 要件 9.3: 無効化している間はデータを共通の問いの検出に使用しない
    assert detector.detect(
        PERIOD_START, NOW, min_users=1, excluded_users=["u1", "u2"]
    ) == []


def test_通知の組み立てはこの検出器が空を返す前提で動作する(database):
    # 完了条件そのもの。要件5 未実装の状態が組み立て側で吸収されること
    from datetime import timedelta as td

    from thought_recall.adapters.link_issuer import AnswerLinkIssuer
    from thought_recall.adapters.persistence.repositories import SqlAnswerLinkTokenStore
    from thought_recall.application.composer import ComposeLimits, NotificationComposer
    from thought_recall.domain.entities import ThoughtTopic, TopicStatus
    from thought_recall.domain.preferences import UserPreferences
    from thought_recall.domain.values import RecurrenceThresholds

    class NoRecurring:
        def detect(self, user_id, target_time, thresholds):
            return []

    class NoSuggestions:
        def generate(self, question_id, min_history):
            return None

    composer = NotificationComposer(
        recurring=NoRecurring(),
        common=CommonQuestionDetector(questions=SqlQuestionStore(database)),
        suggestions=NoSuggestions(),
        links=AnswerLinkIssuer(
            tokens=SqlAnswerLinkTokenStore(database),
            base_url="http://host:8000", ttl=td(hours=12),
        ),
        thresholds=RecurrenceThresholds(
            min_occurrences=3, window_tolerance_hours=1, max_rejections=3,
            lookback=td(days=30),
        ),
        min_suggestion_history=3, common_min_users=5, common_period=td(days=7),
    )

    content = composer.compose(
        user_id="u1",
        topics=[
            ThoughtTopic(
                id="t1", user_id="u1", body="夕食の献立", question_id="q1",
                status=TopicStatus.SCHEDULED, created_at=NOW,
            )
        ],
        target_time=NOW,
        delivery_id="d1",
        preferences=UserPreferences(
            user_id="u1", quiet_hours=None, daily_limit=5, max_detected_items=2,
            auto_include_enabled=True, common_opt_in=True,
            no_response_timeout=td(hours=3),
        ),
        limits=ComposeLimits(max_detected_items=2, max_total_items=10),
    )

    assert [i.text for i in content.items] == ["夕食の献立"]
    assert content.truncated is False
