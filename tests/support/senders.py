"""テスト用の送信差し替え実装。"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import UTC, datetime

from thought_recall.domain.values import SendResult, SendSuccess


class RecordingSender:
    """送信内容を記録するだけで外部へ出さない送信口。

    実行環境に送信先が設定されていても、テストがそこへ届かないことを保証する。

    配信時刻は注入された時刻源から取る。固定の定数を返すと、時刻に依存する
    判断（1日あたりの上限の計数など）を検証するテストが、実装の誤りではなく
    差し替え実装の都合で通ったり落ちたりする。
    """

    def __init__(
        self,
        results: Sequence[SendResult] | None = None,
        now: Callable[[], datetime] | None = None,
    ) -> None:
        self.sent: list[object] = []
        self._results = list(results or [])
        self._now = now or (lambda: datetime(2026, 1, 1, tzinfo=UTC))

    def send(self, content: object) -> SendResult:
        self.sent.append(content)
        if self._results:
            return self._results.pop(0)
        return SendSuccess(delivered_at=self._now())
