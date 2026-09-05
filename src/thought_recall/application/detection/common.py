"""共通の問いの検出（要件 5.1-5.5, 9.2, 9.3）。**本フェーズは契約のみ。**

単一利用者のモックでは、最小利用者数を満たす母集団が存在しない。したがって
空を返すことは未実装の代替物ではなく、**仕様上正しい振る舞い**である
（要件 5.4: しきい値未満の問いは共通の問いとして提示しない）。

ここで契約を確定させておく理由は、マルチユーザー化の際にスキーマ移行を
伴わずに有効化できるようにするためである。問いのまとまり（`question`）が
利用者に紐づかないのも、要件 5.1 が問いごとの利用者数を数えるためであり、
その構造は永続化スキーマに最初から入っている。
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime

from thought_recall.domain.ports import QuestionStore
from thought_recall.domain.values import DetectedQuestion


class CommonQuestionDetector:
    """同一期間に複数利用者が登録した類似の問いを、非識別化して抽出する。

    集計は問いのまとまり単位の**利用者数**で行い、個々の利用者を特定できる
    情報を返さない（要件 5.3, 9.2）。返却型 `DetectedQuestion` が利用者識別子を
    持たないことが、その構造上の保証である。
    """

    def __init__(self, *, questions: QuestionStore) -> None:
        self._questions = questions

    def detect(
        self,
        period_start: datetime,
        period_end: datetime,
        min_users: int,
        excluded_users: Sequence[str],
    ) -> list[DetectedQuestion]:
        """共通の問いを返す。本フェーズでは常に空。

        `excluded_users` は集団的な傾向分析への参加を無効化した利用者
        （要件 9.3）。有効化の際は、この一覧を集計から除いたうえで、
        問いごとの利用者数が `min_users` 以上のものだけを返す。
        """
        return []
