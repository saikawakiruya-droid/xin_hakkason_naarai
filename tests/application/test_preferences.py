"""利用者設定の保持のテスト（タスク 2.2 / 要件 2.3, 2.7, 6.2, 6.4, 7.2, 9.3）。

完了条件: 各設定を変更すると、それを参照する判定の結果が変わる。

しきい値はすべてここから読み出す。判定側に既定値を埋め込むと、しきい値を
動かすたびにテストが壊れ、運用データで調整するという前提そのものが崩れる
（steering: testing.md「しきい値をテストに埋め込まない」）。
"""
from datetime import UTC, datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest

from thought_recall.adapters.persistence.repositories import SqlUserPreferencesStore
from thought_recall.domain.preferences import (
    PreferencesNotConfigured,
    QuietHours,
    UserPreferences,
)

TOKYO = ZoneInfo("Asia/Tokyo")


def preferences(**overrides) -> UserPreferences:
    """既定値を持たない設定を、テストが明示的に組み立てる。"""
    base = {
        "user_id": "u1",
        "quiet_hours": QuietHours(start=time(23, 0), end=time(7, 0)),
        "daily_limit": 5,
        "max_detected_items": 2,
        "auto_include_enabled": True,
        "common_opt_in": False,
        "no_response_timeout": timedelta(hours=3),
    }
    return UserPreferences(**{**base, **overrides})


# --- 永続化の往復 ----------------------------------------------------------


def test_全ての設定が保存され読み出せる(database):
    store = SqlUserPreferencesStore(database)
    saved = preferences(daily_limit=7, max_detected_items=3, common_opt_in=True)

    store.save(saved)
    loaded = store.get("u1")

    assert loaded == saved


def test_抑止時間帯が未設定でも保存され読み出せる(database):
    store = SqlUserPreferencesStore(database)
    store.save(preferences(quiet_hours=None))

    assert store.get("u1").quiet_hours is None


def test_保存し直すと設定が置き換わる(database):
    store = SqlUserPreferencesStore(database)
    store.save(preferences(daily_limit=5))

    store.save(preferences(daily_limit=1))

    assert store.get("u1").daily_limit == 1


def test_未設定の利用者は取得できない(database):
    assert SqlUserPreferencesStore(database).get("unknown") is None


def test_設定を要求すると未設定は明確な失敗になる(database):
    # 判定側が既定値で代替しないことの担保。黙って動くと誤った時刻へ通知が飛ぶ
    with pytest.raises(PreferencesNotConfigured):
        SqlUserPreferencesStore(database).require("unknown")


# --- 抑止時間帯の判定（要件 2.3） ------------------------------------------


@pytest.mark.parametrize(
    ("local_hour", "local_minute", "expected"),
    [
        (23, 0, True),    # 開始ちょうど
        (23, 30, True),
        (2, 0, True),     # 日付境界の向こう側
        (6, 59, True),
        (7, 0, False),    # 終了ちょうどは通知可能
        (12, 0, False),
    ],
)
def test_日付境界をまたぐ抑止時間帯の内外を判定する(local_hour, local_minute, expected):
    prefs = preferences(quiet_hours=QuietHours(start=time(23, 0), end=time(7, 0)))
    moment = datetime(2026, 9, 5, local_hour, local_minute, tzinfo=TOKYO)

    assert prefs.is_quiet(moment, TOKYO) is expected


@pytest.mark.parametrize(
    ("local_hour", "expected"),
    [(12, False), (13, True), (14, True), (15, False), (23, False)],
)
def test_日付境界をまたがない抑止時間帯の内外を判定する(local_hour, expected):
    prefs = preferences(quiet_hours=QuietHours(start=time(13, 0), end=time(15, 0)))
    moment = datetime(2026, 9, 5, local_hour, 0, tzinfo=TOKYO)

    assert prefs.is_quiet(moment, TOKYO) is expected


def test_抑止時間帯の判定は利用者ローカル時刻で行う(database):
    # UTC で 15:00 は東京の翌 0:00。UTC のまま判定すると抑止時間帯を素通りする
    prefs = preferences(quiet_hours=QuietHours(start=time(23, 0), end=time(7, 0)))
    moment = datetime(2026, 9, 5, 15, 0, tzinfo=UTC)

    assert prefs.is_quiet(moment, TOKYO) is True
    assert prefs.is_quiet(moment, ZoneInfo("UTC")) is False


def test_抑止時間帯が未設定ならいつでも通知できる():
    prefs = preferences(quiet_hours=None)

    assert prefs.is_quiet(datetime(2026, 9, 5, 3, 0, tzinfo=TOKYO), TOKYO) is False


def test_抑止時間帯を変更すると判定結果が変わる():
    moment = datetime(2026, 9, 5, 3, 0, tzinfo=TOKYO)

    quiet = preferences(quiet_hours=QuietHours(start=time(23, 0), end=time(7, 0)))
    awake = preferences(quiet_hours=QuietHours(start=time(13, 0), end=time(15, 0)))

    assert quiet.is_quiet(moment, TOKYO) is True
    assert awake.is_quiet(moment, TOKYO) is False


# --- 1日あたりの上限（要件 2.7） -------------------------------------------


@pytest.mark.parametrize(
    ("limit", "delivered_today", "expected"),
    [(3, 2, True), (3, 3, False), (3, 4, False), (1, 0, True), (1, 1, False)],
)
def test_1日あたりの上限に達しているかを判定する(limit, delivered_today, expected):
    prefs = preferences(daily_limit=limit)

    assert prefs.allows_more_deliveries_today(delivered_today) is expected


def test_上限を変更すると同じ配信数でも判定結果が変わる():
    assert preferences(daily_limit=3).allows_more_deliveries_today(2) is True
    assert preferences(daily_limit=2).allows_more_deliveries_today(2) is False


# --- 自動組み込みの件数上限と有効・無効（要件 6.2, 6.4） -------------------


def test_自動組み込みが有効なら設定された件数まで許容する():
    assert preferences(auto_include_enabled=True, max_detected_items=2).detected_item_allowance() == 2


def test_自動組み込みが無効なら1件も許容しない():
    # 要件 6.4: 無効化以後は検出結果を一切含めない
    assert preferences(auto_include_enabled=False, max_detected_items=5).detected_item_allowance() == 0


def test_件数上限を変更すると許容数が変わる():
    assert preferences(max_detected_items=1).detected_item_allowance() == 1
    assert preferences(max_detected_items=4).detected_item_allowance() == 4


# --- 無応答と判定するまでの経過時間（要件 7.2） ----------------------------


@pytest.mark.parametrize(
    ("elapsed_minutes", "expected"),
    [(179, False), (180, True), (181, True)],
)
def test_経過時間を過ぎた配信を無応答と判定する(elapsed_minutes, expected):
    prefs = preferences(no_response_timeout=timedelta(hours=3))
    delivered_at = datetime(2026, 9, 5, 10, 0, tzinfo=UTC)

    now = delivered_at + timedelta(minutes=elapsed_minutes)

    assert prefs.is_no_response(delivered_at=delivered_at, now=now) is expected


def test_経過時間を変更すると同じ経過でも判定結果が変わる():
    delivered_at = datetime(2026, 9, 5, 10, 0, tzinfo=UTC)
    now = delivered_at + timedelta(hours=2)

    assert preferences(no_response_timeout=timedelta(hours=3)).is_no_response(
        delivered_at=delivered_at, now=now
    ) is False
    assert preferences(no_response_timeout=timedelta(hours=1)).is_no_response(
        delivered_at=delivered_at, now=now
    ) is True


# --- 集団的な傾向分析への参加可否（要件 9.3） ------------------------------


def test_傾向分析への参加可否を判定できる():
    assert preferences(common_opt_in=True).participates_in_common_detection() is True
    assert preferences(common_opt_in=False).participates_in_common_detection() is False


# --- 抑止時間帯の表現 ------------------------------------------------------


def test_抑止時間帯は文字列表現と往復する():
    quiet_hours = QuietHours(start=time(23, 0), end=time(7, 0))

    assert QuietHours.parse(quiet_hours.format()) == quiet_hours


def test_開始と終了が同じ抑止時間帯は成立しない():
    # 「常に抑止」か「抑止なし」かが決まらない。未設定は None で表す
    with pytest.raises(ValueError):
        QuietHours(start=time(23, 0), end=time(23, 0))
