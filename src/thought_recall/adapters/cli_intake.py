"""CLI からの回答受付（要件 7.1, 7.5）。

Web の副次経路である。通知を見る端末と回答する端末が一致しない問題は Web が
解くが、Web を起動していない場面や、手元で素早く記録したい場面が残る。

**業務判断を持たない。** 入出力の変換だけを行い、記録の可否はアプリケーション層が
決める。ここに判断を置くと Web と結果が食い違い、要件 7.1 の「同一の結果」が崩れる。
"""

from __future__ import annotations

from datetime import datetime

from thought_recall.application.answers import (
    AnswerRecordingService,
    AnswerRejected,
    AnswerResult,
)
from thought_recall.domain.ports import Clock

EXIT_OK = 0
EXIT_REJECTED = 1


class CliAnswerIntake:
    """`AnswerIntake` の CLI 実装。"""

    def __init__(self, *, answers: AnswerRecordingService, clock: Clock) -> None:
        self._answers = answers
        self._clock = clock

    def submit(self, *, target: str, body: str, at: datetime) -> AnswerResult:
        """`AnswerIntake` の実装。記録の結果をそのまま返す。

        端末向けの表現（標準出力・終了コード）はここでは作らない。Web と
        同じ契約に揃えることで、両経路が同じ結果を返すことが型で分かる。
        """
        return self._answers.submit(topic_id=target, body=body, at=at)

    def run(self, *, target: str, body: str) -> int:
        """端末から呼ばれる入口。結果を表示し、終了コードへ変換する。

        拒否された場合は入力を標準出力へ復元する。端末では入力欄に残せない
        ため、利用者が読み取って再投入できる形で返すのが唯一の手立てになる。
        """
        result = self.submit(target=target, body=body, at=self._clock.now())
        if isinstance(result, AnswerRejected):
            print(f"記録できなかった: {result.message}")
            print("入力した内容（そのまま再試行できる）:")
            print(result.submitted_body)
            return EXIT_REJECTED

        print(f"記録した: {result.answer.body}")
        return EXIT_OK
