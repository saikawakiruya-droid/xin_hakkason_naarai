"""問いの正規化と同一視のテスト（タスク 2.1 / 要件 4.1, 8.1）。

完了条件: 表記の異なる同義の問いが同一のまとまりに束ねられ、別の問いは分かれる。

第1段階は正規化＋文字列類似度で判定する（research.md / tech.md「類似判定は段階導入する」）。
本テストは、その判定が **何を吸収し何を取りこぼすか** を明示的に固定する。
取りこぼしを失敗として扱わないのは、第2段階（埋め込み）への移行判断を、
思い込みではなくここに書かれた事実に基づいて行うためである。
"""
from datetime import UTC, datetime

import pytest

from thought_recall.adapters.persistence.database import Database
from thought_recall.adapters.persistence.repositories import SqlQuestionStore
from thought_recall.application.detection.normalizer import (
    ExactMatcher,
    QuestionResolver,
    SimilarityMatcher,
    TextQuestionNormalizer,
)
from thought_recall.domain.values import QuestionRef

NOW = datetime(2026, 9, 5, 10, 0, tzinfo=UTC)


@pytest.fixture()
def normalizer() -> TextQuestionNormalizer:
    return TextQuestionNormalizer()


def resolver_for(database, matcher, normalizer, clock) -> QuestionResolver:
    """しきい値と判定方式を呼び出し側が決める。既定値を実装内に持たせない。"""
    return QuestionResolver(
        store=SqlQuestionStore(database),
        normalizer=normalizer,
        matcher=matcher,
        clock=clock,
    )


# --- 正規化そのもの --------------------------------------------------------


@pytest.mark.parametrize(
    ("variant", "canonical"),
    [
        ("夕食の献立　", "夕食の献立"),          # 前後の全角空白
        ("夕食の 献立", "夕食の献立"),            # 語中の空白
        ("夕食の献立？", "夕食の献立"),           # 末尾の疑問符（全角）
        ("夕食の献立?", "夕食の献立"),            # 末尾の疑問符（半角）
        ("ＤＩＮＮＥＲの献立", "dinnerの献立"),   # 全角英字と大文字小文字
        ("夕食の献立。", "夕食の献立"),           # 末尾の句点
    ],
)
def test_表記のゆれを吸収して同じ正規形になる(normalizer, variant, canonical):
    assert normalizer.normalize(variant) == normalizer.normalize(canonical)


def test_空白のみの入力は空の正規形になる(normalizer):
    # 登録側が「内容が空」を判定できるようにするため（要件 1.3）
    assert normalizer.normalize("　 \n ") == ""


def test_正規化しても異なる問いは異なる正規形のままである(normalizer):
    assert normalizer.normalize("夕食の献立") != normalizer.normalize("明日の予定の振り返り")


# --- 同一視（まとまりへの解決） --------------------------------------------


def test_表記の異なる同義の問いが同一のまとまりに束ねられる(database, normalizer, fixed_clock):
    resolver = resolver_for(database, ExactMatcher(), normalizer, fixed_clock)

    first = resolver.resolve("夕食の献立")
    second = resolver.resolve("夕食の 献立？")

    assert second.id == first.id


def test_別の問いは別のまとまりに分かれる(database, normalizer, fixed_clock):
    resolver = resolver_for(database, ExactMatcher(), normalizer, fixed_clock)

    dinner = resolver.resolve("夕食の献立")
    tomorrow = resolver.resolve("明日の予定の振り返り")

    assert dinner.id != tomorrow.id


def test_まとまりは最初に登録された表記を代表として保持する(database, normalizer, fixed_clock):
    # 利用者が検出結果を確認する際、正規形ではなく人間が読める表記を示すため（要件 4.4）
    resolver = resolver_for(database, ExactMatcher(), normalizer, fixed_clock)

    resolver.resolve("夕食の献立")
    again = resolver.resolve("夕食の　献立")

    assert again.representative_text == "夕食の献立"


def test_同一視されたまとまりは個々の登録とは別の概念として保持される(database, normalizer, fixed_clock):
    # ThoughtTopic 2件が Question 1件を参照する（design.md: Domain Model の中心的不変条件）
    resolver = resolver_for(database, ExactMatcher(), normalizer, fixed_clock)

    resolver.resolve("夕食の献立")
    resolver.resolve("夕食の献立？")

    assert len(SqlQuestionStore(database).list_all()) == 1


def test_まとまりの生成時刻は注入された時刻源から取る(database, normalizer, fixed_clock):
    resolver = resolver_for(database, ExactMatcher(), normalizer, fixed_clock)

    question = resolver.resolve("夕食の献立")

    assert SqlQuestionStore(database).get(question.id).created_at == fixed_clock.now()


# --- 判定の差し替えとしきい値 ----------------------------------------------


def test_類似判定はしきい値ちょうどで同一視する(database, normalizer, fixed_clock):
    # 「夕食」と「夕飯」の類似度は 0.80。しきい値はテストから注入する
    resolver = resolver_for(database, SimilarityMatcher(threshold=0.80), normalizer, fixed_clock)

    dinner = resolver.resolve("夕食の献立")
    supper = resolver.resolve("夕飯の献立")

    assert supper.id == dinner.id


def test_類似判定はしきい値を上回る要求では別のまとまりにする(database, normalizer, fixed_clock):
    resolver = resolver_for(database, SimilarityMatcher(threshold=0.81), normalizer, fixed_clock)

    dinner = resolver.resolve("夕食の献立")
    supper = resolver.resolve("夕飯の献立")

    assert supper.id != dinner.id


def test_類似判定を緩めても無関係な問いは束ねない(database, normalizer, fixed_clock):
    resolver = resolver_for(database, SimilarityMatcher(threshold=0.50), normalizer, fixed_clock)

    dinner = resolver.resolve("夕食の献立")
    tomorrow = resolver.resolve("明日の予定の振り返り")

    assert tomorrow.id != dinner.id


def test_判定方式を差し替えると同一視の結果が変わる(tmp_path, normalizer, fixed_clock):
    # 後段で意味的な判定へ移行できることの担保（tech.md: 類似判定は段階導入する）
    # 判定方式ごとに独立した永続化を与える。同じ蓄積を共有すると、先に作られた
    # まとまりへ完全一致で吸い寄せられ、判定方式の違いが観測できなくなる
    def fresh(matcher):
        db = Database(str(tmp_path / f"{matcher.name}.db"))
        db.create_schema()
        return resolver_for(db, matcher, normalizer, fixed_clock)

    strict = fresh(ExactMatcher())
    assert strict.resolve("夕飯の献立").id != strict.resolve("夕食の献立").id

    loose = fresh(SimilarityMatcher(threshold=0.70))
    assert loose.resolve("夕飯の献立").id == loose.resolve("夕食の献立").id


def test_既存のまとまりとの完全一致は類似判定より優先される(database, normalizer, fixed_clock):
    # 「夕食」「夕飯」が別のまとまりとして既にある状態で「夕飯の献立」を解決すると、
    # 類似度で「夕食」側へ寄らず、完全一致する「夕飯」側に落ちる
    resolver = resolver_for(database, SimilarityMatcher(threshold=0.70), normalizer, fixed_clock)
    dinner = resolver.resolve("夕食の献立")
    supper_store = SqlQuestionStore(database)
    supper = supper_store.add(
        QuestionRef(
            id="supper",
            normalized_text=normalizer.normalize("夕飯の献立"),
            representative_text="夕飯の献立",
            created_at=fixed_clock.now(),
        )
    )

    resolved = resolver.resolve("夕飯の献立")

    assert resolved.id == supper.id != dinner.id


# --- 取りこぼしの可視化 ----------------------------------------------------


@pytest.mark.parametrize(
    ("synonym", "similarity_note"),
    [
        ("晩ごはんの献立", "類似度 0.50。文字の重なりが小さく、しきい値を下げると誤結合が増える"),
        ("夕食のこんだて", "類似度 0.50。漢字と平仮名の対応は文字列類似度では埋まらない"),
    ],
)
def test_第1段階は語彙の異なる同義語を取りこぼす(database, normalizer, fixed_clock, synonym, similarity_note):
    """束ねられないことを失敗ではなく既知の限界として固定する。

    第2段階（日本語埋め込みモデル）の導入判断は、この取りこぼしが実運用で
    問題になったときに行う。要件4 の対象は同一人物の反復であり、語彙の
    ばらつきは他人同士より小さいため、本フェーズでは許容する。
    """
    resolver = resolver_for(database, SimilarityMatcher(threshold=0.80), normalizer, fixed_clock)

    dinner = resolver.resolve("夕食の献立")
    other = resolver.resolve(synonym)

    assert other.id != dinner.id, f"想定外に束ねられた: {similarity_note}"
