"""通知内容の組み立てのテスト（タスク 4.1 / 要件 3.4, 6.1, 6.2, 6.3, 6.4）。

完了条件: 検出器が空を返す場合も含め、主従の順序と件数上限を満たした通知内容が
生成される。

主従の順序は本プロダクトの制約そのものである。自動検出された問いが利用者自身の
登録を埋もれさせた時点で、通知の主役が利用者の意図でなくなる（product.md）。
"""
from datetime import UTC, datetime, timedelta

import pytest

from thought_recall.adapters.link_issuer import AnswerLinkIssuer
from thought_recall.adapters.persistence.repositories import SqlAnswerLinkTokenStore
from thought_recall.application.composer import ComposeLimits, NotificationComposer
from thought_recall.domain.entities import ThoughtTopic, TopicStatus
from thought_recall.domain.preferences import UserPreferences
from thought_recall.domain.values import (
    DetectedQuestion,
    DetectionEvidence,
    RecurrenceThresholds,
    Suggestion,
    SuggestionBasis,
)

NOW = datetime(2026, 9, 5, 10, 0, tzinfo=UTC)
USER = "u1"
THRESHOLDS = RecurrenceThresholds(
    min_occurrences=3, window_tolerance_hours=1, max_rejections=3, lookback=timedelta(days=30)
)
MIN_HISTORY = 3


def topic(id_: str, body: str) -> ThoughtTopic:
    return ThoughtTopic(
        id=id_, user_id=USER, body=body, question_id=f"q-{id_}",
        status=TopicStatus.SCHEDULED, created_at=NOW,
    )


def evidence() -> DetectionEvidence:
    return DetectionEvidence(
        occurrence_count=5, representative_local_hour=19,
        period_start=NOW - timedelta(days=30), period_end=NOW,
    )


def detected(question_id: str, text: str) -> DetectedQuestion:
    return DetectedQuestion(question_id=question_id, text=text, evidence=evidence())


def preferences(**overrides) -> UserPreferences:
    base = {
        "user_id": USER, "quiet_hours": None, "daily_limit": 5,
        "max_detected_items": 2, "auto_include_enabled": True,
        "common_opt_in": False, "no_response_timeout": timedelta(hours=3),
    }
    return UserPreferences(**{**base, **overrides})


class FakeRecurringDetector:
    def __init__(self, results=()) -> None:
        self._results = list(results)
        self.calls: list[tuple] = []

    def detect(self, user_id, target_time, thresholds):
        self.calls.append((user_id, target_time, thresholds))
        return list(self._results)


class FakeCommonDetector:
    def __init__(self, results=()) -> None:
        self._results = list(results)

    def detect(self, period_start, period_end, min_users, excluded_users):
        return list(self._results)


class FakeSuggestionGenerator:
    """指定した問いにだけ提案を返す。履歴不足は `None` で表す（要件 8.3）。"""

    def __init__(self, by_question=None) -> None:
        self._by_question = by_question or {}
        self.calls: list[tuple] = []

    def generate(self, question_id, min_history):
        self.calls.append((question_id, min_history))
        return self._by_question.get(question_id)


def suggestion(question_id: str) -> Suggestion:
    return Suggestion(
        id=f"s-{question_id}", question_id=question_id, text="前回と同じ和食はどうか",
        answer_body="和食にする",
        basis=SuggestionBasis(answer_ids=("a1", "a2", "a3"), summary="過去3件の回答から"),
    )


@pytest.fixture()
def issuer(database) -> AnswerLinkIssuer:
    return AnswerLinkIssuer(
        tokens=SqlAnswerLinkTokenStore(database),
        base_url="http://192.168.1.20:8000",
        ttl=timedelta(hours=12),
    )


def composer_with(
    issuer, recurring=None, common=None, suggestions=None
) -> NotificationComposer:
    return NotificationComposer(
        recurring=recurring or FakeRecurringDetector(),
        common=common or FakeCommonDetector(),
        suggestions=suggestions or FakeSuggestionGenerator(),
        links=issuer,
        thresholds=THRESHOLDS,
        min_suggestion_history=MIN_HISTORY,
        common_min_users=5,
        common_period=timedelta(days=7),
    )


def compose(composer, topics, prefs=None, limits=None, delivery_id="d1"):
    return composer.compose(
        user_id=USER,
        topics=topics,
        target_time=NOW,
        delivery_id=delivery_id,
        preferences=prefs or preferences(),
        limits=limits or ComposeLimits(max_detected_items=2, max_total_items=10),
    )


# --- 集約（要件 3.4） ------------------------------------------------------


def test_同一タイミングの複数トピックを1件の通知にまとめる(issuer):
    content = compose(
        composer_with(issuer), [topic("t1", "夕食の献立"), topic("t2", "明日の予定")]
    )

    assert [i.text for i in content.items] == ["夕食の献立", "明日の予定"]


# --- 主従の順序（要件 6.1, 6.3） -------------------------------------------


def test_利用者の登録を先頭に置き検出された問いをその後に配置する(issuer):
    recurring = FakeRecurringDetector([detected("q9", "晩ごはんどうする")])

    content = compose(composer_with(issuer, recurring=recurring), [topic("t1", "夕食の献立")])

    assert [i.source for i in content.items] == ["user_registered", "recurring_detected"]


def test_検出結果が複数あっても利用者の登録が常に先頭に来る(issuer):
    recurring = FakeRecurringDetector([detected("q8", "問いA"), detected("q9", "問いB")])

    content = compose(composer_with(issuer, recurring=recurring), [topic("t1", "夕食の献立")])

    assert content.items[0].source == "user_registered"


def test_各項目に出所が付く(issuer):
    recurring = FakeRecurringDetector([detected("q9", "晩ごはんどうする")])

    content = compose(composer_with(issuer, recurring=recurring), [topic("t1", "夕食の献立")])

    assert {i.source for i in content.items} == {"user_registered", "recurring_detected"}


def test_利用者の登録項目は対象のトピックを指す(issuer):
    content = compose(composer_with(issuer), [topic("t1", "夕食の献立")])

    assert content.items[0].topic_id == "t1"


# --- 件数上限（要件 6.2, 6.4） ---------------------------------------------


def test_自動で組み込む件数を設定された上限以内に収める(issuer):
    recurring = FakeRecurringDetector(
        [detected(f"q{n}", f"問い{n}") for n in range(5)]
    )

    content = compose(
        composer_with(issuer, recurring=recurring), [topic("t1", "夕食の献立")],
        limits=ComposeLimits(max_detected_items=2, max_total_items=10),
    )

    assert len(content.detected_items) == 2


def test_自動組み込みが無効なら検出結果を一切含めない(issuer):
    recurring = FakeRecurringDetector([detected("q9", "晩ごはんどうする")])

    content = compose(
        composer_with(issuer, recurring=recurring), [topic("t1", "夕食の献立")],
        limits=ComposeLimits(max_detected_items=0, max_total_items=10),
    )

    assert content.detected_items == ()


def test_件数上限は利用者設定から導ける(issuer):
    limits = ComposeLimits.from_preferences(
        preferences(auto_include_enabled=False, max_detected_items=5), max_total_items=10
    )

    assert limits.max_detected_items == 0


# --- 切り詰め -------------------------------------------------------------


def test_全体の上限に達したら検出分から切り詰める(issuer):
    recurring = FakeRecurringDetector([detected("q8", "問いA"), detected("q9", "問いB")])
    topics = [topic("t1", "登録1"), topic("t2", "登録2")]

    content = compose(
        composer_with(issuer, recurring=recurring), topics,
        limits=ComposeLimits(max_detected_items=2, max_total_items=3),
    )

    assert len(content.user_items) == 2, "利用者登録分が切り詰められている"
    assert len(content.detected_items) == 1


def test_利用者の登録は全体の上限を超えても切り詰めない(issuer):
    # 要件 6.1: 通知の主役は利用者自身の登録である
    topics = [topic(f"t{n}", f"登録{n}") for n in range(5)]

    content = compose(
        composer_with(issuer), topics,
        limits=ComposeLimits(max_detected_items=2, max_total_items=2),
    )

    assert len(content.user_items) == 5


def test_切り詰めが起きた事実を通知内容が持つ(issuer):
    recurring = FakeRecurringDetector([detected(f"q{n}", f"問い{n}") for n in range(5)])

    content = compose(
        composer_with(issuer, recurring=recurring), [topic("t1", "夕食の献立")],
        limits=ComposeLimits(max_detected_items=2, max_total_items=10),
    )

    assert content.truncated is True


def test_切り詰めが起きなければ通知内容はそれを示さない(issuer):
    recurring = FakeRecurringDetector([detected("q9", "晩ごはんどうする")])

    content = compose(
        composer_with(issuer, recurring=recurring), [topic("t1", "夕食の献立")],
        limits=ComposeLimits(max_detected_items=2, max_total_items=10),
    )

    assert content.truncated is False


# --- 検出器が空を返す場合（要件5 未実装の吸収） ---------------------------


def test_検出器が空を返しても通知が生成される(issuer):
    content = compose(composer_with(issuer), [topic("t1", "夕食の献立")])

    assert [i.text for i in content.items] == ["夕食の献立"]
    assert content.truncated is False


def test_共通の問いは受け取りが有効な場合のみ含める(issuer):
    common = FakeCommonDetector([detected("q9", "年末の予定")])

    content = compose(
        composer_with(issuer, common=common), [topic("t1", "夕食の献立")],
        prefs=preferences(common_opt_in=True),
    )

    assert "common_detected" in {i.source for i in content.items}


def test_共通の問いの受け取りが無効なら含めない(issuer):
    # 要件 5.5 / 9.3: 無効化している間は当該利用者への通知に含めない
    common = FakeCommonDetector([detected("q9", "年末の予定")])

    content = compose(
        composer_with(issuer, common=common), [topic("t1", "夕食の献立")],
        prefs=preferences(common_opt_in=False),
    )

    assert "common_detected" not in {i.source for i in content.items}


# --- 根拠と提案（要件 4.4, 8.1, 8.2, 8.3） ---------------------------------


def test_検出項目には検出根拠が添えられる(issuer):
    # 通知本文へは展開しないが、回答ページで提示するために保持する
    recurring = FakeRecurringDetector([detected("q9", "晩ごはんどうする")])

    content = compose(composer_with(issuer, recurring=recurring), [topic("t1", "夕食の献立")])

    assert content.detected_items[0].evidence.occurrence_count == 5


def test_履歴が十分な問いには提案が添えられる(issuer):
    recurring = FakeRecurringDetector([detected("q9", "晩ごはんどうする")])
    suggestions = FakeSuggestionGenerator({"q9": suggestion("q9")})

    content = compose(
        composer_with(issuer, recurring=recurring, suggestions=suggestions),
        [topic("t1", "夕食の献立")],
    )

    assert content.detected_items[0].suggestion.basis.answer_ids


def test_履歴が不足する問いには提案を付けず問いのみを提示する(issuer):
    # 要件 8.3: これは失敗ではなく正常な結果である
    recurring = FakeRecurringDetector([detected("q9", "晩ごはんどうする")])

    content = compose(
        composer_with(issuer, recurring=recurring, suggestions=FakeSuggestionGenerator()),
        [topic("t1", "夕食の献立")],
    )

    assert content.detected_items[0].suggestion is None
    assert content.detected_items[0].text == "晩ごはんどうする"


def test_提案の生成に必要な履歴件数は注入された値で問い合わせる(issuer):
    recurring = FakeRecurringDetector([detected("q9", "晩ごはんどうする")])
    suggestions = FakeSuggestionGenerator()

    compose(
        composer_with(issuer, recurring=recurring, suggestions=suggestions),
        [topic("t1", "夕食の献立")],
    )

    assert suggestions.calls == [("q9", MIN_HISTORY)]


def test_検出のしきい値は注入された値で問い合わせる(issuer):
    recurring = FakeRecurringDetector()

    compose(composer_with(issuer, recurring=recurring), [topic("t1", "夕食の献立")])

    assert recurring.calls == [(USER, NOW, THRESHOLDS)]


# --- 回答リンク（要件 7.1, 9.1） -------------------------------------------


def test_回答リンクが発行され通知に含まれる(issuer):
    content = compose(composer_with(issuer), [topic("t1", "夕食の献立")])

    assert content.answer_link.url.endswith(content.answer_link.token)


def test_同一の配信を組み立て直しても同じトークンを使う(issuer):
    composer = composer_with(issuer)
    first = compose(composer, [topic("t1", "夕食の献立")], delivery_id="d1")

    second = compose(composer, [topic("t1", "夕食の献立")], delivery_id="d1")

    assert second.answer_link.token == first.answer_link.token


def test_回答リンクは対象のトピックに紐づく(issuer):
    compose(composer_with(issuer), [topic("t1", "夕食の献立"), topic("t2", "明日の予定")])

    from thought_recall.adapters.link_issuer import LinkResolved

    link = issuer.issue(delivery_id="d1", user_id=USER, topic_ids=[], now=NOW)
    resolved = issuer.resolve(link.token, now=NOW)
    assert isinstance(resolved, LinkResolved)
    assert resolved.topic_ids == ("t1", "t2")
