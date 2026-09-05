"""回答履歴に基づく提案の生成のテスト（タスク 6.4 / 要件 8.1-8.4）。

完了条件: 履歴が不足する問いには提案が付かず、充足する問いには根拠付きの提案が付く。

提案は確定した指示ではなく候補である。断定すると思考の代行になり、
本プロダクトの価値そのものを損なう（product.md の制約）。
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
def generator(database, answers) -> SuggestionGenerator:
    return SuggestionGenerator(
        answers=answers, feedback=SqlSuggestionFeedbackStore(database)
    )


def record(answers, body, *, at=NOW, question_id=QUESTION, index=0):
    return answers.add(
        Answer(
            id=f"a{index}", user_id=USER, topic_id=f"t{index}",
            question_id=question_id, body=body, answered_at=at,
        )
    )


def seed(answers, bodies, question_id=QUESTION):
    for index, body in enumerate(bodies):
        record(
            answers, body, at=NOW + timedelta(days=index),
            question_id=question_id, index=index,
        )


# --- 履歴の件数（要件 8.1, 8.3） -------------------------------------------


@pytest.mark.parametrize(
    ("count", "expected"),
    [(2, False), (3, True), (4, True)],
)
def test_履歴件数の境界で提案の有無が変わる(generator, answers, count, expected):
    seed(answers, ["和食にする"] * count)

    suggestion = generator.generate(QUESTION, min_history=3)

    assert (suggestion is not None) is expected


def test_必要な履歴件数は注入された値に従う(generator, answers):
    seed(answers, ["和食にする"] * 3)

    assert generator.generate(QUESTION, min_history=4) is None
    assert generator.generate(QUESTION, min_history=3) is not None


def test_履歴が不足するときは提案を生成しない(generator, answers):
    # 要件 8.3: 提案を付与せず問いのみを提示する。これは失敗ではない
    seed(answers, ["和食にする"])

    assert generator.generate(QUESTION, min_history=3) is None


def test_履歴が全くなくても失敗にはならない(generator):
    assert generator.generate(QUESTION, min_history=3) is None


def test_他の問いの回答は数えない(generator, answers):
    seed(answers, ["和食にする"] * 3, question_id="別の問い")

    assert generator.generate(QUESTION, min_history=3) is None


# --- 根拠（要件 8.2） ------------------------------------------------------


def test_提案には根拠となった過去の回答が添えられる(generator, answers):
    seed(answers, ["和食にする"] * 3)

    suggestion = generator.generate(QUESTION, min_history=3)

    assert suggestion.basis.answer_ids != ()


def test_根拠は実在する回答を指す(generator, answers):
    seed(answers, ["和食にする"] * 3)

    suggestion = generator.generate(QUESTION, min_history=3)

    for answer_id in suggestion.basis.answer_ids:
        assert answers.get(answer_id) is not None


def test_根拠には人が読める説明が添えられる(generator, answers):
    seed(answers, ["和食にする"] * 3)

    suggestion = generator.generate(QUESTION, min_history=3)

    assert suggestion.basis.summary


def test_根拠を持たない提案は生成されない(generator, answers):
    seed(answers, ["和食にする"] * 3)

    suggestion = generator.generate(QUESTION, min_history=3)

    assert suggestion.basis.answer_ids and suggestion.basis.summary


def test_削除された回答は根拠に使われない(generator, answers):
    # 要件 7.4: 削除した回答は以後の提案生成に使用しない
    seed(answers, ["和食にする"] * 3)
    answers.delete("a0")

    assert generator.generate(QUESTION, min_history=3) is None


# --- 候補の選び方（ローカル集計のみ） --------------------------------------


def test_最も繰り返された回答が候補になる(generator, answers):
    seed(answers, ["和食にする", "洋食にする", "和食にする", "和食にする"])

    suggestion = generator.generate(QUESTION, min_history=3)

    assert "和食にする" in suggestion.text


def test_候補の根拠はその回答だけを指す(generator, answers):
    seed(answers, ["和食にする", "洋食にする", "和食にする"])

    suggestion = generator.generate(QUESTION, min_history=3)

    bodies = {answers.get(i).body for i in suggestion.basis.answer_ids}
    assert bodies == {"和食にする"}


def test_表記のゆれは同じ回答として数える(generator, answers):
    seed(answers, ["和食にする", "和食にする　", "洋食にする"])

    suggestion = generator.generate(QUESTION, min_history=3)

    assert len(suggestion.basis.answer_ids) == 2


def test_回答本文を外部サービスへ送らない():
    # 要件 9.1: 本フェーズの生成はローカルの集計に限る
    import thought_recall.application.suggestion as module

    with open(module.__file__, encoding="utf-8") as handle:
        source = handle.read()
    for forbidden in ("httpx", "requests", "urllib", "openai"):
        assert forbidden not in source, f"外部送出の経路がある: {forbidden}"


# --- 候補としての提示（要件 8.4） ------------------------------------------


def test_提案は確定した指示ではなく候補として提示される(generator, answers):
    seed(answers, ["和食にする"] * 3)

    suggestion = generator.generate(QUESTION, min_history=3)

    assert any(word in suggestion.text for word in ("かもしれない", "どうか", "候補"))


def test_同じ履歴に対して提案の識別子は安定する(generator, answers):
    # 採否（要件 8.5）を紐づける先が実行のたびに変わると、記録が意味を持たない
    seed(answers, ["和食にする"] * 3)

    first = generator.generate(QUESTION, min_history=3)
    second = generator.generate(QUESTION, min_history=3)

    assert first.id == second.id


def test_提案は対象の問いを指す(generator, answers):
    seed(answers, ["和食にする"] * 3)

    assert generator.generate(QUESTION, min_history=3).question_id == QUESTION


# --- 採用が回答として記録できる形か -----------------------------------------


def test_候補は提案している回答そのものを持つ(generator, answers):
    # 画面に出す言い回しは問いかけの形をとる（要件 8.4）。それをそのまま
    # 回答として記録すると、次回の候補がその言い回しを元に作られ、
    # 回答履歴が「候補の履歴」に化ける
    seed(answers, ["和食にする"] * 3)

    suggestion = generator.generate(QUESTION, min_history=3)

    assert suggestion.answer_body == "和食にする"
    assert suggestion.text != suggestion.answer_body, "言い回しと回答が同じでは区別が消える"


def test_候補を採用して記録しても入れ子にならない(generator, answers):
    # 採用で記録した本文から、次の候補が同じ形で作れること
    seed(answers, ["和食にする"] * 3)
    first = generator.generate(QUESTION, min_history=3)

    record(answers, first.answer_body, at=NOW + timedelta(days=9), index=9)

    second = generator.generate(QUESTION, min_history=3)
    assert second.answer_body == "和食にする"
