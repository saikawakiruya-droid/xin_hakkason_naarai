"""提案の採否の記録のテスト（タスク 6.5 / 要件 8.5）。

完了条件: 採否の操作が記録され、履歴として確認できる。
"""
from datetime import UTC, datetime, timedelta

import pytest

from thought_recall.adapters.persistence.repositories import (
    SqlAnswerStore,
    SqlSuggestionFeedbackStore,
)
from thought_recall.application.suggestion import SuggestionGenerator
from thought_recall.domain.values import Answer

NOW = datetime(2026, 9, 5, 10, 0, tzinfo=UTC)
USER = "u1"
QUESTION = "q1"


@pytest.fixture()
def answers(database) -> SqlAnswerStore:
    return SqlAnswerStore(database)


@pytest.fixture()
def feedback(database) -> SqlSuggestionFeedbackStore:
    return SqlSuggestionFeedbackStore(database)


@pytest.fixture()
def generator(answers, feedback) -> SuggestionGenerator:
    return SuggestionGenerator(answers=answers, feedback=feedback)


def seed(answers, bodies):
    for index, body in enumerate(bodies):
        answers.add(
            Answer(
                id=f"a{index}", user_id=USER, topic_id=f"t{index}",
                question_id=QUESTION, body=body,
                answered_at=NOW + timedelta(days=index),
            )
        )


def test_採用した結果が記録される(generator, answers, feedback):
    seed(answers, ["和食にする"] * 3)
    suggestion = generator.generate(QUESTION, min_history=3)

    generator.record_feedback(
        suggestion_id=suggestion.id, user_id=USER, question_id=QUESTION,
        accepted=True, at=NOW,
    )

    [record] = feedback.list_for_user(USER)
    assert record.accepted is True
    assert record.suggestion_id == suggestion.id


def test_却下した結果が記録される(generator, answers, feedback):
    seed(answers, ["和食にする"] * 3)
    suggestion = generator.generate(QUESTION, min_history=3)

    generator.record_feedback(
        suggestion_id=suggestion.id, user_id=USER, question_id=QUESTION,
        accepted=False, at=NOW,
    )

    assert feedback.list_for_user(USER)[0].accepted is False


def test_採否は履歴として時系列で確認できる(generator, answers, feedback):
    seed(answers, ["和食にする"] * 3)
    suggestion = generator.generate(QUESTION, min_history=3)
    generator.record_feedback(
        suggestion_id=suggestion.id, user_id=USER, question_id=QUESTION,
        accepted=False, at=NOW,
    )
    generator.record_feedback(
        suggestion_id=suggestion.id, user_id=USER, question_id=QUESTION,
        accepted=True, at=NOW + timedelta(days=1),
    )

    assert [r.accepted for r in feedback.list_for_user(USER)] == [False, True]


def test_採否は問いごとに絞り込める(generator, answers, feedback):
    seed(answers, ["和食にする"] * 3)
    suggestion = generator.generate(QUESTION, min_history=3)
    generator.record_feedback(
        suggestion_id=suggestion.id, user_id=USER, question_id=QUESTION,
        accepted=True, at=NOW,
    )
    generator.record_feedback(
        suggestion_id="別の提案", user_id=USER, question_id="別の問い",
        accepted=True, at=NOW,
    )

    assert [r.question_id for r in feedback.list_for_question(QUESTION)] == [QUESTION]


def test_却下した候補は以後の提案生成に使われない(generator, answers):
    # 要件 8.5: 採否を以後の提案生成における入力として用いる。
    # 却下された候補を出し続けるなら、記録する意味がない
    seed(answers, ["和食にする"] * 3)
    suggestion = generator.generate(QUESTION, min_history=3)

    generator.record_feedback(
        suggestion_id=suggestion.id, user_id=USER, question_id=QUESTION,
        accepted=False, at=NOW,
    )

    assert generator.generate(QUESTION, min_history=3) is None


def test_採用した候補は引き続き提案される(generator, answers):
    seed(answers, ["和食にする"] * 3)
    suggestion = generator.generate(QUESTION, min_history=3)

    generator.record_feedback(
        suggestion_id=suggestion.id, user_id=USER, question_id=QUESTION,
        accepted=True, at=NOW,
    )

    assert generator.generate(QUESTION, min_history=3).id == suggestion.id


def test_却下されても他の候補があればそれを提案する(generator, answers):
    seed(answers, ["和食にする", "和食にする", "和食にする", "洋食にする", "洋食にする", "洋食にする"])
    first = generator.generate(QUESTION, min_history=3)

    generator.record_feedback(
        suggestion_id=first.id, user_id=USER, question_id=QUESTION,
        accepted=False, at=NOW,
    )

    second = generator.generate(QUESTION, min_history=3)
    assert second is not None
    assert second.id != first.id
