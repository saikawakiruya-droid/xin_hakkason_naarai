"""回答履歴に基づく提案の生成（要件 8.1-8.5）。

生成は**ローカルの集計に限る**。回答本文を外部サービスへ送らないのは要件 9.1 の
帰結であり、考えごとの内容が本人の管理下を離れれば、利用者は本音を登録しなくなる。
その時点でデータの価値そのものが失われる（product.md）。

履歴が足りないときに `None` を返すのは失敗ではない。要件 8.3 が明示する正常な
結果であり、モック段階ではこちらが常態になる見込みである。
"""

from __future__ import annotations

import hashlib
import unicodedata
import uuid
from collections import Counter
from collections.abc import Sequence
from datetime import datetime

from thought_recall.domain.ports import AnswerStore, SuggestionFeedbackStore
from thought_recall.domain.values import (
    Answer,
    Suggestion,
    SuggestionBasis,
    SuggestionFeedbackRecord,
)


def _canonical(body: str) -> str:
    """回答本文を数え上げるための正規形。

    表記のゆれで同じ答えが別々に数えられると、繰り返しが見えなくなる。
    問いの正規化と同じ考え方だが、こちらは集計のためだけに使い、保存はしない。
    """
    return unicodedata.normalize("NFKC", body).strip().casefold()


class SuggestionGenerator:
    """過去の回答が十分あるときに限り、根拠付きの候補を作る。"""

    def __init__(
        self, *, answers: AnswerStore, feedback: SuggestionFeedbackStore
    ) -> None:
        self._answers = answers
        self._feedback = feedback

    def generate(self, question_id: str, min_history: int) -> Suggestion | None:
        """要件 8.1, 8.3: 履歴が既定件数以上のときだけ候補を返す。"""
        history = self._answers.list_for_question(question_id)
        if len(history) < min_history:
            return None

        rejected = self._feedback.rejected_suggestion_ids(question_id)
        for canonical, supporting in self._candidates(history):
            suggestion = self._build(question_id, canonical, supporting)
            if suggestion.id not in rejected:
                return suggestion
        return None

    def record_feedback(
        self,
        *,
        suggestion_id: str,
        user_id: str,
        question_id: str,
        accepted: bool,
        at: datetime,
    ) -> SuggestionFeedbackRecord:
        """要件 8.5: 採否を記録し、以後の生成の入力とする。

        却下された候補を出し続けるなら、記録する意味がない。`generate` は
        ここに残った判断を読む。
        """
        return self._feedback.add(
            SuggestionFeedbackRecord(
                id=uuid.uuid4().hex,
                user_id=user_id,
                suggestion_id=suggestion_id,
                question_id=question_id,
                accepted=accepted,
                at=at,
            )
        )

    # --- 内部 --------------------------------------------------------------

    @staticmethod
    def _candidates(
        history: Sequence[Answer],
    ) -> list[tuple[str, list[Answer]]]:
        """繰り返された回答を、多い順の候補として並べる。

        同数の場合は新しいものを先にする。生活の変化が古い習慣に負けないようにする。
        """
        grouped: dict[str, list[Answer]] = {}
        for answer in history:
            grouped.setdefault(_canonical(answer.body), []).append(answer)

        counts = Counter({key: len(items) for key, items in grouped.items()})
        return sorted(
            grouped.items(),
            key=lambda pair: (
                -counts[pair[0]],
                -max(a.answered_at for a in pair[1]).timestamp(),
            ),
        )

    @staticmethod
    def _build(
        question_id: str, canonical: str, supporting: list[Answer]
    ) -> Suggestion:
        """候補を組み立てる。

        識別子は問いと根拠から決める。実行のたびに変わると、採否の記録
        （要件 8.5）が紐づく先を失う。
        """
        answer_ids = tuple(sorted(answer.id for answer in supporting))
        digest = hashlib.sha256(
            f"{question_id}:{canonical}".encode()
        ).hexdigest()[:16]
        latest = max(supporting, key=lambda answer: answer.answered_at)
        return Suggestion(
            id=digest,
            question_id=question_id,
            # 要件 8.4: 確定した指示ではなく候補として提示する
            text=f"前は「{latest.body}」と答えている。今回もそれでどうか。",
            answer_body=latest.body,
            basis=SuggestionBasis(
                answer_ids=answer_ids,
                summary=(
                    f"過去の回答 {len(supporting)} 件が同じ内容だったことによる"
                    f"（直近は {latest.answered_at.date()}）"
                ),
            ),
        )
