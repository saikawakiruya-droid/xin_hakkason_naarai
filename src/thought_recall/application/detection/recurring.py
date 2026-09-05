"""反復的な問いの検出（要件 4.1, 4.2, 4.3, 4.4）。

「同じ人が同じ時間帯に繰り返し思いつく問い」を、登録しなくても提示できるように
する。検出の単位は正規化された問いのまとまりであり、個々の登録ではない。

時間帯を **24 時間の円周上** で扱うのが本モジュールの要点である。23 時と 0 時は
数直線上では 23 離れているが、生活のリズムとしては隣り合う。日付境界で時間帯が
分断されると、深夜の問いだけが永久に検出されない。

しきい値は一切持たない。すべて `RecurrenceThresholds` として注入される
（steering: testing.md）。
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from datetime import datetime, tzinfo

from thought_recall.domain.entities import ThoughtTopic
from thought_recall.domain.ports import (
    DetectionStore,
    QuestionStore,
    ThoughtTopicStore,
)
from thought_recall.domain.values import (
    DetectedQuestion,
    DetectionEvidence,
    DetectionRecord,
    RecurrenceThresholds,
)

HOURS_IN_DAY = 24


def circular_hour_distance(left: int, right: int) -> int:
    """24 時間を円周として見た時刻の隔たり。

    23 時と 0 時の隔たりを 1 とするための計算。これがないと、深夜に繰り返す
    問いが日付境界で二つに割れ、どちらも登録回数のしきい値に届かない。
    """
    gap = abs(left - right) % HOURS_IN_DAY
    return min(gap, HOURS_IN_DAY - gap)


class RecurringQuestionDetector:
    """同一利用者の反復を、根拠付きで抽出する。"""

    def __init__(
        self,
        *,
        topics: ThoughtTopicStore,
        questions: QuestionStore,
        detections: DetectionStore,
        timezone: tzinfo,
    ) -> None:
        self._topics = topics
        self._questions = questions
        self._detections = detections
        self._timezone = timezone

    def detect(
        self,
        user_id: str,
        target_time: datetime,
        thresholds: RecurrenceThresholds,
    ) -> list[DetectedQuestion]:
        """対象時刻の時間帯に該当する、反復的な問いを返す。

        空の返却は正常系である。組み立て側はこれを前提に動作する。
        """
        since = target_time - thresholds.lookback
        grouped = self._group_by_question(user_id, since, target_time)
        target_hour = target_time.astimezone(self._timezone).hour
        excluded = self._excluded_question_ids(user_id, thresholds)

        found: list[DetectedQuestion] = []
        for question_id, registrations in sorted(grouped.items()):
            if question_id in excluded:
                continue
            if len(registrations) < thresholds.min_occurrences:
                continue

            hours = [
                moment.astimezone(self._timezone).hour for moment in registrations
            ]
            representative = self._representative_hour(hours, thresholds)
            if representative is None:
                continue
            if (
                circular_hour_distance(representative, target_hour)
                > thresholds.window_tolerance_hours
            ):
                # 要件 4.2: 対応する時間帯の通知にのみ含める
                continue

            evidence = DetectionEvidence(
                occurrence_count=len(registrations),
                representative_local_hour=representative,
                period_start=min(registrations),
                period_end=max(registrations),
            )
            self._remember(user_id, question_id, evidence, target_time)
            question = self._questions.get(question_id)
            found.append(
                DetectedQuestion(
                    question_id=question_id,
                    text=question.representative_text if question else question_id,
                    evidence=evidence,
                )
            )
        return found

    def reject(self, user_id: str, question_id: str, *, at: datetime) -> int:
        """要件 4.3: 利用者が提示を却下した。上限との比較は `detect` が行う。"""
        record = self._detections.find_for_question(user_id, question_id)
        if record is None:
            record = self._detections.save(
                DetectionRecord(
                    id=uuid.uuid4().hex,
                    user_id=user_id,
                    question_id=question_id,
                    evidence=DetectionEvidence(
                        occurrence_count=0,
                        representative_local_hour=0,
                        period_start=at,
                        period_end=at,
                    ),
                    suppressed=False,
                    created_at=at,
                )
            )
        return self._detections.increment_rejection(record.id)

    # --- 内部 --------------------------------------------------------------

    def _group_by_question(
        self, user_id: str, since: datetime, until: datetime
    ) -> dict[str, list[datetime]]:
        """対象期間内の登録を、問いのまとまりごとの登録時刻に畳む。

        回答済みや終了したトピックも数える。検出の対象は「思いついた回数」で
        あって、その後どう扱ったかではない。
        """
        grouped: dict[str, list[datetime]] = {}
        for topic in self._topics.list_for_user(user_id):
            if not self._within(topic, since, until):
                continue
            if topic.question_id is None:
                continue
            grouped.setdefault(topic.question_id, []).append(topic.created_at)
        return grouped

    @staticmethod
    def _within(topic: ThoughtTopic, since: datetime, until: datetime) -> bool:
        return since <= topic.created_at <= until

    def _representative_hour(
        self, hours: Sequence[int], thresholds: RecurrenceThresholds
    ) -> int | None:
        """登録時刻に規則性があれば、その中心となる時刻を返す。

        各候補時刻について、許容幅に収まる登録の数を数え、最も多くを集める
        時刻を代表とする。最小登録回数に届かなければ規則性なしとみなす。
        """
        best_hour: int | None = None
        best_count = 0
        for candidate in sorted(set(hours)):
            covered = sum(
                1
                for hour in hours
                if circular_hour_distance(candidate, hour)
                <= thresholds.window_tolerance_hours
            )
            if covered > best_count:
                best_hour, best_count = candidate, covered
        if best_hour is None or best_count < thresholds.min_occurrences:
            return None
        return best_hour

    def _excluded_question_ids(
        self, user_id: str, thresholds: RecurrenceThresholds
    ) -> set[str]:
        """提示対象から外す問い。

        無効化（要件 4.4）と、却下の蓄積が上限に達したもの（要件 4.3）の二つの
        経路がある。上限との比較をここで行うのは、しきい値を保存側に持たせない
        ためである。
        """
        excluded: set[str] = set()
        for record in self._detections.list_for_user(user_id, include_suppressed=True):
            if record.suppressed or record.rejection_count >= thresholds.max_rejections:
                excluded.add(record.question_id)
        return excluded

    def _remember(
        self,
        user_id: str,
        question_id: str,
        evidence: DetectionEvidence,
        at: datetime,
    ) -> None:
        """検出結果を根拠とともに残す（要件 4.4）。

        既存の記録があれば根拠だけを更新し、却下の履歴は保つ。検出をやり直す
        たびに却下が消えると、要件 4.3 が機能しない。
        """
        existing = self._detections.find_for_question(user_id, question_id)
        self._detections.save(
            DetectionRecord(
                id=existing.id if existing else uuid.uuid4().hex,
                user_id=user_id,
                question_id=question_id,
                evidence=evidence,
                suppressed=existing.suppressed if existing else False,
                created_at=existing.created_at if existing else at,
                rejection_count=existing.rejection_count if existing else 0,
            )
        )
