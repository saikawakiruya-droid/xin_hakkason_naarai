"""ドメインのエンティティ。

永続化の行そのものではなく、業務上の同一性と規則を持つ表現を置く。
アプリケーション層はこちらを扱い、SQLAlchemy の行はアダプタ層に閉じる。
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime
from enum import StrEnum

from thought_recall.domain.values import TimingRationale


class TopicStatus(StrEnum):
    """思考トピックの状態（design.md: 思考トピックの状態遷移）。

    `CONFIRM_REQUIRED` は繰り延べ上限を超えた状態（要件 3.6）。この状態を
    持たないと繰り延べが無限に続き、上限が実質的に機能しない。
    """

    PENDING = "pending"
    SCHEDULED = "scheduled"
    NOTIFIED = "notified"
    ANSWERED = "answered"
    CONFIRM_REQUIRED = "confirm_required"
    CLOSED = "closed"


# 再通知の対象から外れる状態。要件 1.5 の「未回答かつ終了されていない」の裏返し
TERMINAL_STATUSES = frozenset({TopicStatus.ANSWERED, TopicStatus.CLOSED})


@dataclass(frozen=True)
class ThoughtTopic:
    """利用者の登録1件。

    `question_id` は正規化により同一視された問いのまとまりへの参照。個々の
    登録と問いを分けているのは、これがないと反復の検出（要件4）も回答履歴からの
    提案（要件8）も文字列の完全一致でしか動作しないためである。
    """

    id: str
    user_id: str
    body: str
    question_id: str | None
    status: TopicStatus
    created_at: datetime
    desired_period: str | None = None

    @property
    def awaits_reminder(self) -> bool:
        """要件 1.5: 未回答かつ終了されていない間は再通知の対象として保持する。"""
        return self.status not in TERMINAL_STATUSES

    def with_status(self, status: TopicStatus) -> ThoughtTopic:
        return replace(self, status=status)


@dataclass(frozen=True)
class ReminderSchedule:
    """再通知の予定と、その時刻が選ばれた根拠（要件 2.4, 10.4）。

    `defer_count` を予定と同じ場所に持つのは、繰り延べ上限の判定（要件 3.6）が
    時刻の再決定をまたいで持続しなければならないため。再決定のたびに 0 へ
    戻ると、上限が実質的に機能しない。
    """

    topic_id: str
    user_id: str
    scheduled_at: datetime
    rationale: TimingRationale
    defer_count: int = 0
    # 未完了の配信。再送で同じ回答リンクを使い回すために持ち越す
    pending_delivery_id: str | None = None
