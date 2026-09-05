"""通知内容の組み立て（要件 3.4, 6.1, 6.2, 6.3, 6.4）。

送信先に依存しない中間表現を作る。Discord のメッセージ形式への変換は
アダプタの責務である（steering: structure.md）。

上限の適用順序がこのモジュールの要点である。**先に主を確保し、残り枠に従を
入れる。** 逆順にすると、検出された問いが利用者自身の登録を押し出し、
要件 6.1 が破れる。
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Protocol

from thought_recall.adapters.link_issuer import AnswerLinkIssuer
from thought_recall.domain.entities import ThoughtTopic
from thought_recall.domain.preferences import UserPreferences
from thought_recall.domain.values import (
    DetectedQuestion,
    NotificationContent,
    NotificationItem,
    RecurrenceThresholds,
    Suggestion,
)


@dataclass(frozen=True)
class ComposeLimits:
    """1件の通知に載せる件数の上限。

    `max_detected_items` は要件 6.2 の設定値、`max_total_items` は通知が
    一覧として読めなくなることを防ぐ全体の枠である。前者が 0 のとき、
    自動組み込みは無効（要件 6.4）を意味する。
    """

    max_detected_items: int
    max_total_items: int

    @classmethod
    def from_preferences(
        cls, preferences: UserPreferences, *, max_total_items: int
    ) -> ComposeLimits:
        return cls(
            max_detected_items=preferences.detected_item_allowance(),
            max_total_items=max_total_items,
        )


class RecurringDetector(Protocol):
    def detect(
        self, user_id: str, target_time: datetime, thresholds: RecurrenceThresholds
    ) -> Sequence[DetectedQuestion]: ...


class CommonDetector(Protocol):
    def detect(
        self,
        period_start: datetime,
        period_end: datetime,
        min_users: int,
        excluded_users: Sequence[str],
    ) -> Sequence[DetectedQuestion]: ...


class SuggestionSource(Protocol):
    def generate(self, question_id: str, min_history: int) -> Suggestion | None: ...


class NotificationComposer:
    """通知に載せる項目を選び、主従を区別し、上限を適用する。

    検出器と提案生成器が空を返しても正常に動作する。要件5 が未実装である
    状態は、ここで正常系として吸収される。
    """

    def __init__(
        self,
        *,
        recurring: RecurringDetector,
        common: CommonDetector,
        suggestions: SuggestionSource,
        links: AnswerLinkIssuer,
        thresholds: RecurrenceThresholds,
        min_suggestion_history: int,
        common_min_users: int,
        common_period: timedelta,
    ) -> None:
        self._recurring = recurring
        self._common = common
        self._suggestions = suggestions
        self._links = links
        self._thresholds = thresholds
        self._min_suggestion_history = min_suggestion_history
        self._common_min_users = common_min_users
        self._common_period = common_period

    def compose(
        self,
        *,
        user_id: str,
        topics: Sequence[ThoughtTopic],
        target_time: datetime,
        delivery_id: str,
        preferences: UserPreferences,
        limits: ComposeLimits,
    ) -> NotificationContent:
        user_items = tuple(
            NotificationItem(
                source="user_registered",
                text=topic.body,
                topic_id=topic.id,
                question_id=topic.question_id,
            )
            for topic in topics
        )

        candidates = self._detected_candidates(user_id, target_time, preferences)
        allowance = self._allowance(limits, len(user_items))
        detected_items = tuple(
            self._to_item(candidate) for candidate in candidates[:allowance]
        )

        link = self._links.issue(
            delivery_id=delivery_id,
            user_id=user_id,
            topic_ids=[topic.id for topic in topics],
            now=target_time,
        )
        return NotificationContent(
            items=user_items + detected_items,
            answer_link=link,
            truncated=len(detected_items) < len(candidates),
        )

    def _detected_candidates(
        self, user_id: str, target_time: datetime, preferences: UserPreferences
    ) -> list[tuple[DetectedQuestion, str]]:
        """検出された候補を、反復・共通の順に並べる。

        共通の問いを後ろに置くのは、他人の傾向より自分の反復のほうが
        利用者にとって関連が高いためである。
        """
        candidates: list[tuple[DetectedQuestion, str]] = [
            (question, "recurring_detected")
            for question in self._recurring.detect(user_id, target_time, self._thresholds)
        ]
        if preferences.participates_in_common_detection():
            candidates += [
                (question, "common_detected")
                for question in self._common.detect(
                    target_time - self._common_period,
                    target_time,
                    self._common_min_users,
                    [],
                )
            ]
        return candidates

    @staticmethod
    def _allowance(limits: ComposeLimits, user_item_count: int) -> int:
        """検出分に割り当てられる枠。

        利用者の登録分を先に確保してから残りを配る。全体の上限を利用者の
        登録が超えていても、その分は切り詰めない（要件 6.1）。
        """
        remaining_total = max(limits.max_total_items - user_item_count, 0)
        return min(limits.max_detected_items, remaining_total)

    def _to_item(self, candidate: tuple[DetectedQuestion, str]) -> NotificationItem:
        """検出結果を通知項目へ変える。

        検出根拠と提案は項目に保持するが、通知本文には展開しない。それらは
        回答ページが提示する（要件 4.4, 8.2）。通知は問いと入口のみを運ぶ。
        """
        question, source = candidate
        suggestion = (
            self._suggestions.generate(question.question_id, self._min_suggestion_history)
            if source == "recurring_detected"
            else None
        )
        return NotificationItem(
            source=source,
            text=question.text,
            question_id=question.question_id,
            suggestion=suggestion,
            evidence=question.evidence,
        )
