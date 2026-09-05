"""問いの正規化と同一視（要件 4.1, 8.1）。

第1段階は正規化＋文字列類似度で判定する。要件4 の対象は「同一人物が繰り返す
問い」であり、語彙のばらつきは他人同士より小さいため、埋め込みモデルの導入は
要件5（他人同士の問いの照合）まで待つ（tech.md「類似判定は段階導入する」）。

そのため判定は `QuestionMatcher` として切り出し、第2段階で意味的な判定へ
差し替えられる形にしてある。差し替えの境界を後から引き直すのは、同一視の結果が
既に永続化された後になるため高くつく。
"""

from __future__ import annotations

import unicodedata
import uuid
from collections.abc import Sequence
from typing import Protocol

import neologdn
from rapidfuzz import fuzz

from thought_recall.domain.ports import Clock, QuestionStore
from thought_recall.domain.values import QuestionRef

# 問いの同一性に寄与しない末尾の記号。「夕食の献立」と「夕食の献立？」を分けない
TRAILING_NOISE = "?？。．.!！ 　\t\n"


class QuestionNormalizer(Protocol):
    """表記ゆれを吸収して正規形を返す。"""

    name: str

    def normalize(self, text: str) -> str: ...


class QuestionMatcher(Protocol):
    """正規形と既存のまとまりを突き合わせ、同一視できるものを1つ返す。

    該当なしは `None`。これは失敗ではなく「新しい問いである」という正常な結果。
    """

    name: str

    def match(
        self, normalized_text: str, candidates: Sequence[QuestionRef]
    ) -> QuestionRef | None: ...


class TextQuestionNormalizer:
    """Unicode 正規化と日本語の表記ゆれ吸収による正規化。

    neologdn が全角・半角と空白の揺れを吸収し、NFKC が残りの互換文字を畳み、
    小文字化が英字の大小を揃える。neologdn は英大文字小文字の統一を含まないため、
    この3段が揃って初めて「ＤＩＮＮＥＲ」と「dinner」が同じになる。
    """

    name = "text_normalizer_v1"

    def normalize(self, text: str) -> str:
        collapsed = neologdn.normalize(text)
        folded = unicodedata.normalize("NFKC", collapsed).lower()
        return folded.strip().rstrip(TRAILING_NOISE).strip()


class ExactMatcher:
    """正規形の完全一致のみで同一視する。

    最も保守的な判定。束ね過ぎによる誤結合が起きない代わりに、語彙の異なる
    同義語（「夕食」と「夕飯」）を取りこぼす。
    """

    name = "exact"

    def match(
        self, normalized_text: str, candidates: Sequence[QuestionRef]
    ) -> QuestionRef | None:
        return next((c for c in candidates if c.normalized_text == normalized_text), None)


class SimilarityMatcher:
    """文字列類似度で同一視する。

    しきい値は注入される。運用データで調整する前提の値を実装内に固定すると、
    しきい値を動かすたびにテストが壊れる（steering: testing.md）。
    """

    name = "similarity"

    def __init__(self, threshold: float) -> None:
        if not 0.0 <= threshold <= 1.0:
            raise ValueError("しきい値は 0.0 以上 1.0 以下で与えること")
        self._threshold = threshold

    def match(
        self, normalized_text: str, candidates: Sequence[QuestionRef]
    ) -> QuestionRef | None:
        scored = [
            (fuzz.ratio(normalized_text, c.normalized_text) / 100.0, c) for c in candidates
        ]
        eligible = [(score, c) for score, c in scored if score >= self._threshold]
        if not eligible:
            return None
        # 同点時は id で決める。同じ入力が実行ごとに別のまとまりへ落ちないようにするため
        return max(eligible, key=lambda pair: (pair[0], pair[1].id))[1]


class EmptyQuestionText(ValueError):
    """正規化の結果が空になった。問いとして成立しない（要件 1.3）。"""


class QuestionResolver:
    """登録された文言を、問いのまとまりへ解決する。

    既存のまとまりに該当すればそれを返し、しなければ新しく作る。
    「新しい問いだった」は失敗ではないため、例外ではなく生成で表現する。
    """

    def __init__(
        self,
        *,
        store: QuestionStore,
        normalizer: QuestionNormalizer,
        matcher: QuestionMatcher,
        clock: Clock,
    ) -> None:
        self._store = store
        self._normalizer = normalizer
        self._matcher = matcher
        self._clock = clock

    def resolve(self, text: str) -> QuestionRef:
        normalized = self._normalizer.normalize(text)
        if not normalized:
            raise EmptyQuestionText("正規化の結果が空になった。問いとして成立しない")

        exact = self._store.find_by_normalized_text(normalized)
        if exact is not None:
            return exact

        matched = self._matcher.match(normalized, self._store.list_all())
        if matched is not None:
            return matched

        return self._store.add(
            QuestionRef(
                id=uuid.uuid4().hex,
                normalized_text=normalized,
                representative_text=text.strip(),
                created_at=self._clock.now(),
            )
        )
