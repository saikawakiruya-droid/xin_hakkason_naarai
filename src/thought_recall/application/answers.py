"""回答の記録（要件 7.1, 7.2, 7.5）。

記録の判断をこの層に集約する。Web と CLI、そして後続の Bot は、いずれも
入出力の変換だけを担い、ここを呼ぶ。判断をアダプタへ散らすと、片方の経路だけが
空入力を通したり、保存失敗時に利用者の入力を捨てたりする。

失敗を例外ではなく結果型で返すのは登録（要件 1.3）と同じ理由による。
要件 7.5 は保存に失敗しても入力を保持することを求めており、入力を持ち帰る
責務を呼び出し側に負わせない。
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal

from thought_recall.domain.entities import TopicStatus
from thought_recall.domain.ports import (
    AnswerStore,
    ReminderScheduleStore,
    ThoughtTopicStore,
)
from thought_recall.domain.values import Answer

AnswerRejectionReason = Literal[
    "empty_body", "unknown_target", "already_answered", "storage_failure"
]


@dataclass(frozen=True)
class AnswerRecorded:
    answer: Answer


@dataclass(frozen=True)
class AnswerRejected:
    """記録されなかった結果。**入力をそのまま持ち帰る**（要件 7.5）。"""

    reason: AnswerRejectionReason
    message: str
    submitted_body: str


AnswerResult = AnswerRecorded | AnswerRejected


class AnswerRecordingService:
    """回答を記録し、対象を回答済みにする。"""

    def __init__(
        self,
        *,
        answers: AnswerStore,
        topics: ThoughtTopicStore,
        schedules: ReminderScheduleStore,
        responses: Any = None,
    ) -> None:
        self._answers = answers
        self._topics = topics
        self._schedules = schedules
        # 応答の記録先。記録の判断をこの層に集約する以上、応答指標への反映も
        # ここで行う。アダプタに任せると、経路ごとに記録の有無が食い違う
        self._responses = responses

    def submit(self, *, topic_id: str, body: str, at: datetime) -> AnswerResult:
        if not body.strip():
            return AnswerRejected(
                reason="empty_body",
                message="回答が空である。内容を入力して再試行すること",
                submitted_body=body,
            )

        topic = self._topics.get(topic_id)
        if topic is None:
            return AnswerRejected(
                reason="unknown_target",
                message="回答の対象が存在しない",
                submitted_body=body,
            )
        if topic.status is TopicStatus.ANSWERED:
            # 上書きしないのは、回答が思考の痕跡であり履歴だからである。
            # 訂正は削除（要件 7.4）を経て行う
            return AnswerRejected(
                reason="already_answered",
                message="この対象にはすでに回答済みである",
                submitted_body=body,
            )

        answer = Answer(
            id=uuid.uuid4().hex,
            user_id=topic.user_id,
            topic_id=topic.id,
            question_id=topic.question_id,
            body=body.strip(),
            answered_at=at,
        )
        try:
            stored = self._answers.add(answer)
        except Exception as error:  # noqa: BLE001 — 保存失敗は要件 7.5 が定める経路
            return AnswerRejected(
                reason="storage_failure",
                message=f"保存に失敗した。入力は保持されている: {error}",
                submitted_body=body,
            )

        # 記録できた後にだけ状態を進める。順序を逆にすると、保存に失敗した
        # 対象が回答済みとして扱われ、考えごとが黙って失われる
        self._topics.update(topic.with_status(TopicStatus.ANSWERED))
        self._schedules.delete(topic.id)
        if self._responses is not None:
            self._responses.record_response(
                topic.user_id, topic.id, kind="answered", at=at
            )
        return AnswerRecorded(answer=stored)
