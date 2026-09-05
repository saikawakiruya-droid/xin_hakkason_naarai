"""Web からの回答受付（要件 7.1, 7.5）。

`AnswerIntake` の Web 実装。ルーティングから切り離してあるのは、受付が
「複数の対象を持つ1件の通知に対して、回答は1つ」という判断を担うためである。
これをルートハンドラに置くと、後続で Discord Bot を足したときに同じ判断が
もう一度書かれる。

**業務判断は持たない。** 記録の可否はアプリケーション層が決める。
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime

from thought_recall.application.answers import (
    AnswerRecorded,
    AnswerRecordingService,
    AnswerRejected,
    AnswerResult,
)


class WebAnswerIntake:
    """`AnswerIntake` の Web 実装。"""

    def __init__(self, *, answers: AnswerRecordingService) -> None:
        self._answers = answers

    def submit(self, *, target: str, body: str, at: datetime) -> AnswerResult:
        return self._answers.submit(topic_id=target, body=body, at=at)

    def submit_all(
        self, *, targets: Sequence[str], body: str, at: datetime
    ) -> AnswerResult:
        """1件の通知に載った全対象へ同じ回答を記録する。

        ひとつでも拒否されたらその拒否を返す。部分的に記録された状態を
        利用者へ「成功」として見せると、入力を持ち帰る手立てがなくなる。
        対象が空の場合も拒否として扱い、記録なしの成功を作らない。
        """
        if not targets:
            return AnswerRejected(
                reason="unknown_target",
                message="回答の対象が存在しない",
                submitted_body=body,
            )

        recorded: AnswerRecorded | None = None
        for target in targets:
            result = self.submit(target=target, body=body, at=at)
            if isinstance(result, AnswerRejected):
                return result
            recorded = result
        return recorded
