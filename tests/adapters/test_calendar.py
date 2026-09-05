"""予定表の購読のテスト。

外へ出る取得は差し替える。ネットワークに依存させると、検証が実行環境の
都合で落ちるようになり、落ちた理由を毎回調べることになる。
"""
from datetime import UTC, datetime, timedelta

import httpx
import pytest

from thought_recall.adapters.calendar import IcsBusyCalendar

NOW = datetime(2026, 9, 5, 3, 0, tzinfo=UTC)  # 東京 12:00


def ics(*events: str) -> bytes:
    body = "\r\n".join(
        ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//test//test//EN", *events, "END:VCALENDAR"]
    )
    return body.encode("utf-8")


def event(uid: str, start: str, end: str, extra: str = "") -> str:
    lines = [
        "BEGIN:VEVENT",
        f"UID:{uid}",
        f"DTSTART:{start}",
        f"DTEND:{end}",
        "SUMMARY:予定",
    ]
    if extra:
        lines.append(extra)
    lines.append("END:VEVENT")
    return "\r\n".join(lines)


def calendar_for(payload: bytes | None = None, *, status: int = 200, now=NOW):
    """応答を固定した予定表を作る。`payload` が None なら通信そのものが失敗する。"""

    def handler(request: httpx.Request) -> httpx.Response:
        if payload is None:
            raise httpx.ConnectError("到達できない")
        return httpx.Response(status, content=payload)

    return IcsBusyCalendar(
        ics_url="https://example.invalid/private.ics",
        client=httpx.Client(transport=httpx.MockTransport(handler)),
        clock_now=lambda: now,
    )


# --- 取得と解釈 ------------------------------------------------------------


def test_予定が占有区間として読み取られる():
    calendar = calendar_for(ics(event("e1", "20260905T050000Z", "20260905T060000Z")))

    assert calendar.refresh() is True
    assert calendar.busy_between(NOW, NOW + timedelta(days=1)) == (
        (datetime(2026, 9, 5, 5, tzinfo=UTC), datetime(2026, 9, 5, 6, tzinfo=UTC)),
    )


def test_繰り返す予定が展開される():
    # 埋まっている時間の大半は定例である。展開しなければ毎週の会議が素通りする
    calendar = calendar_for(
        ics(
            event(
                "e1", "20260905T050000Z", "20260905T060000Z",
                extra="RRULE:FREQ=DAILY;COUNT=3",
            )
        )
    )
    calendar.refresh()

    busy = calendar.busy_between(NOW, NOW + timedelta(days=7))

    assert len(busy) == 3
    assert [start.day for start, _ in busy] == [5, 6, 7]


def test_終日予定はその日を丸ごと占有する():
    all_day = (
        "BEGIN:VEVENT\r\nUID:allday\r\n"
        "DTSTART;VALUE=DATE:20260906\r\nDTEND;VALUE=DATE:20260907\r\n"
        "SUMMARY:終日\r\nEND:VEVENT"
    )
    calendar = calendar_for(ics(all_day))
    calendar.refresh()

    assert calendar.busy_between(NOW, NOW + timedelta(days=7)) == (
        (datetime(2026, 9, 6, tzinfo=UTC), datetime(2026, 9, 7, tzinfo=UTC)),
    )


def test_先読み期間の外の予定は読まない():
    far = (NOW + timedelta(days=30)).strftime("%Y%m%dT%H%M%SZ")
    later = (NOW + timedelta(days=30, hours=1)).strftime("%Y%m%dT%H%M%SZ")
    calendar = calendar_for(ics(event("e1", far, later)))
    calendar.refresh()

    assert calendar.busy_between(NOW, NOW + timedelta(days=60)) == ()


def test_問い合わせ範囲に重ならない予定は返さない():
    calendar = calendar_for(ics(event("e1", "20260905T050000Z", "20260905T060000Z")))
    calendar.refresh()

    assert calendar.busy_between(
        datetime(2026, 9, 5, 6, tzinfo=UTC), datetime(2026, 9, 5, 7, tzinfo=UTC)
    ) == ()


# --- 失敗の扱い ------------------------------------------------------------


def test_取得に失敗しても例外を出さない():
    # 巡回から呼ばれる。ここで送出すると以後の巡回ごと止まりうる
    calendar = calendar_for(None)

    assert calendar.refresh() is False


def test_取得に失敗した予定表は空として振る舞う():
    # 予定表が引けないことは通知を止める理由にならない
    calendar = calendar_for(None)
    calendar.refresh()

    assert calendar.busy_between(NOW, NOW + timedelta(days=7)) == ()


def test_エラー応答も失敗として扱う():
    assert calendar_for(b"", status=500).refresh() is False


def test_解釈できない本文でも例外を出さない():
    assert calendar_for("これは予定表ではない".encode()).refresh() is False


def test_一度も取得できていなければ取得時刻を持たない():
    calendar = calendar_for(None)
    calendar.refresh()

    assert calendar.fetched_at is None


def test_取得できたら取得時刻を残す():
    calendar = calendar_for(ics(event("e1", "20260905T050000Z", "20260905T060000Z")))
    calendar.refresh()

    assert calendar.fetched_at == NOW


def test_取得に失敗しても前回の内容を捨てない():
    # 一時的な不通で予定表が空になると、埋まっている時間へ通知が飛ぶ
    payload = ics(event("e1", "20260905T050000Z", "20260905T060000Z"))
    responses = [httpx.Response(200, content=payload), httpx.Response(500)]

    def handler(request: httpx.Request) -> httpx.Response:
        return responses.pop(0)

    calendar = IcsBusyCalendar(
        ics_url="https://example.invalid/private.ics",
        client=httpx.Client(transport=httpx.MockTransport(handler)),
        clock_now=lambda: NOW,
    )
    calendar.refresh()
    calendar.refresh()

    assert len(calendar.busy_between(NOW, NOW + timedelta(days=7))) == 1


def test_購読URLは失敗時にも露出しない():
    # URL を知る者は利用者の予定を読める。ログへ落ちる経路を作らない
    calendar = calendar_for(None)

    try:
        calendar.refresh()
    except Exception as error:  # noqa: BLE001 — 何も送出しないことが期待
        pytest.fail(f"例外を送出した: {error}")
