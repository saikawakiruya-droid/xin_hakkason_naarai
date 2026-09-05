"""Discord への通知送信のテスト（タスク 4.3 / 要件 3.1, 3.5）。

完了条件: 成功・レート制限・失敗の3種の応答それぞれに対して、対応する結果が返る。

実送信は行わない。送信はインタフェース越しに呼び、ここでは HTTP の層だけを
差し替える（steering: testing.md「Discord への送信は実行しない」）。
"""
import logging
from datetime import UTC, datetime, timedelta

import httpx
import pytest

from thought_recall.adapters.discord_sender import DiscordWebhookSender
from thought_recall.domain.values import (
    AnswerLink,
    NotificationContent,
    NotificationItem,
    SendFailure,
    SendRateLimited,
    SendSuccess,
)

NOW = datetime(2026, 9, 5, 10, 0, tzinfo=UTC)
WEBHOOK_URL = "https://discord.com/api/webhooks/000/secret-token-value"
DEFAULT_RETRY_AFTER = timedelta(seconds=5)


def content(*items: NotificationItem) -> NotificationContent:
    return NotificationContent(
        items=items or (NotificationItem(source="user_registered", text="夕食の献立"),),
        answer_link=AnswerLink(token="tok", url="http://192.168.1.20:8000/answer/tok"),
    )


def sender_returning(handler) -> DiscordWebhookSender:
    transport = httpx.MockTransport(handler)
    return DiscordWebhookSender(
        webhook_url=WEBHOOK_URL,
        client=httpx.Client(transport=transport),
        default_retry_after=DEFAULT_RETRY_AFTER,
        clock_now=lambda: NOW,
    )


def ok(request: httpx.Request) -> httpx.Response:
    return httpx.Response(204)


# --- 3種の応答（要件 3.1, 3.5） --------------------------------------------


def test_成功応答は成功として返る():
    result = sender_returning(ok).send(content())

    assert result == SendSuccess(delivered_at=NOW)


def test_レート制限は失敗ではなく遅延として返る():
    def rate_limited(request):
        return httpx.Response(429, headers={"Retry-After": "3"})

    result = sender_returning(rate_limited).send(content())

    assert result == SendRateLimited(retry_after=timedelta(seconds=3))


def test_レート制限の待機時間を本文から読める():
    # Discord は Retry-After を本文の JSON でも返す
    def rate_limited(request):
        return httpx.Response(429, json={"retry_after": 1.5})

    result = sender_returning(rate_limited).send(content())

    assert result == SendRateLimited(retry_after=timedelta(seconds=1.5))


def test_待機時間が読めないときは注入された既定値を使う():
    def rate_limited(request):
        return httpx.Response(429)

    result = sender_returning(rate_limited).send(content())

    assert result == SendRateLimited(retry_after=DEFAULT_RETRY_AFTER)


def test_サーバー側の失敗は再試行可能な失敗として返る():
    def server_error(request):
        return httpx.Response(503, text="unavailable")

    result = sender_returning(server_error).send(content())

    assert isinstance(result, SendFailure)
    assert result.retryable is True


def test_要求側の誤りは再試行不能な失敗として返る():
    # 400 は内容の誤り。同じ内容で再送しても直らない
    def bad_request(request):
        return httpx.Response(400, text="invalid embed")

    result = sender_returning(bad_request).send(content())

    assert isinstance(result, SendFailure)
    assert result.retryable is False


def test_通信の失敗でも例外を送出せず失敗として返る():
    def boom(request):
        raise httpx.ConnectError("接続できない", request=request)

    result = sender_returning(boom).send(content())

    assert isinstance(result, SendFailure)
    assert result.retryable is True


# --- 送信先の秘匿 ----------------------------------------------------------


def test_送信先のURLを戻り値に含めない():
    def server_error(request):
        return httpx.Response(500, text=f"failed for {WEBHOOK_URL}")

    result = sender_returning(server_error).send(content())

    assert WEBHOOK_URL not in result.reason


def test_送信先のURLを通信失敗の理由にも含めない():
    def boom(request):
        raise httpx.ConnectError(f"接続できない: {WEBHOOK_URL}", request=request)

    result = sender_returning(boom).send(content())

    assert WEBHOOK_URL not in result.reason


def test_送信先のURLをログに残さない(caplog):
    with caplog.at_level(logging.DEBUG):
        sender_returning(ok).send(content())

    assert WEBHOOK_URL not in caplog.text


# --- Discord の表現への変換 ------------------------------------------------


def test_通知内容がDiscordの表現へ変換される():
    captured = {}

    def capture(request):
        captured["payload"] = __import__("json").loads(request.content)
        return httpx.Response(204)

    sender_returning(capture).send(
        content(
            NotificationItem(source="user_registered", text="夕食の献立"),
            NotificationItem(source="recurring_detected", text="明日の予定の振り返り"),
        )
    )

    rendered = str(captured["payload"])
    assert "夕食の献立" in rendered
    assert "明日の予定の振り返り" in rendered


def test_各項目の出所が識別できる形で載る():
    captured = {}

    def capture(request):
        captured["payload"] = __import__("json").loads(request.content)
        return httpx.Response(204)

    sender_returning(capture).send(
        content(
            NotificationItem(source="user_registered", text="夕食の献立"),
            NotificationItem(source="recurring_detected", text="明日の予定の振り返り"),
        )
    )

    fields = captured["payload"]["embeds"][0]["fields"]
    assert fields[0]["name"] != fields[1]["name"], "出所が区別されていない"


def test_回答リンクが載る():
    captured = {}

    def capture(request):
        captured["payload"] = __import__("json").loads(request.content)
        return httpx.Response(204)

    sender_returning(capture).send(content())

    assert "http://192.168.1.20:8000/answer/tok" in str(captured["payload"])


def test_インタラクションを受け取る要素を含まない():
    # Webhook は押下を処理できない。置いても反応しない要素は利用者を欺く
    captured = {}

    def capture(request):
        captured["payload"] = __import__("json").loads(request.content)
        return httpx.Response(204)

    sender_returning(capture).send(content())

    assert "components" not in captured["payload"]


def test_切り詰めが起きた事実が通知に現れる():
    captured = {}

    def capture(request):
        captured["payload"] = __import__("json").loads(request.content)
        return httpx.Response(204)

    truncated = NotificationContent(
        items=(NotificationItem(source="user_registered", text="夕食の献立"),),
        answer_link=AnswerLink(token="tok", url="http://host/answer/tok"),
        truncated=True,
    )
    sender_returning(capture).send(truncated)

    assert "省略" in str(captured["payload"])


@pytest.mark.parametrize("status", [200, 204])
def test_成功とみなす応答コード(status):
    def responder(request):
        return httpx.Response(status)

    assert isinstance(sender_returning(responder).send(content()), SendSuccess)


# --- Discord の文字数上限（実機で 1025 字が 400 になることを確認済み） ------

# 項目1件の上限は仕様どおり。全体の上限は仕様（6,000）ではなく実装値を使う。
# 実機では約 3,700 文字で 500 が返るため、仕様値では守れない
FIELD_VALUE_LIMIT = 1024
EMBED_TOTAL_LIMIT = 3000


def rendered(*items: NotificationItem, truncated: bool = False) -> dict:
    captured = {}

    def capture(request):
        captured["payload"] = __import__("json").loads(request.content)
        return httpx.Response(204)

    sender_returning(capture).send(
        NotificationContent(
            items=items,
            answer_link=AnswerLink(token="tok", url="http://host:8000/answer/tok"),
            truncated=truncated,
        )
    )
    return captured["payload"]


def embed_total(payload: dict) -> int:
    embed = payload["embeds"][0]
    return (
        len(embed["title"])
        + len(embed["description"])
        + sum(len(f["name"]) + len(f["value"]) for f in embed["fields"])
    )


def test_長い本文は項目ごとの上限に収めて送る():
    # 上限を超えると Discord は 400 を返す。失敗は再送されるため、
    # 切り詰めないと同じ内容を永久に送り続けて一度も届かない
    payload = rendered(NotificationItem(source="user_registered", text="あ" * 5000))

    assert len(payload["embeds"][0]["fields"][0]["value"]) <= FIELD_VALUE_LIMIT


def test_上限ちょうどの本文はそのまま送る():
    payload = rendered(
        NotificationItem(source="user_registered", text="あ" * FIELD_VALUE_LIMIT)
    )

    assert payload["embeds"][0]["fields"][0]["value"] == "あ" * FIELD_VALUE_LIMIT


def test_切り詰めた本文には続きがある旨を示す():
    # 通知は問いと入口だけを運ぶ。全文は回答ページで読める
    payload = rendered(NotificationItem(source="user_registered", text="あ" * 5000))

    assert "回答ページ" in payload["embeds"][0]["fields"][0]["value"]


def test_全体の文字数上限にも収める():
    payload = rendered(
        *[NotificationItem(source="user_registered", text="あ" * 900) for _ in range(8)]
    )

    assert embed_total(payload) <= EMBED_TOTAL_LIMIT


def test_全体の上限は実機で通る範囲に収まっている():
    # 仕様値の 6,000 を使うと実機で 500 になる。実測の境界（約 3,700）より
    # 下に置いていることを、値の変更に気づけるよう固定する
    from thought_recall.adapters.discord_sender import EMBED_TOTAL_LIMIT as limit

    assert limit <= 3500


def test_全体の上限で項目を落としたら省略を伝える():
    payload = rendered(
        *[NotificationItem(source="user_registered", text="あ" * 900) for _ in range(8)]
    )

    assert len(payload["embeds"][0]["fields"]) < 8
    assert "省略" in payload["embeds"][0]["description"]


def test_全体の上限に達しても少なくとも1件は残す():
    # 何も載らない通知を送っても、利用者には何のことか分からない
    payload = rendered(NotificationItem(source="user_registered", text="あ" * 5000))

    assert len(payload["embeds"][0]["fields"]) >= 1


def test_通常の長さでは切り詰めない():
    payload = rendered(NotificationItem(source="user_registered", text="夕食の献立"))

    assert payload["embeds"][0]["fields"][0]["value"] == "夕食の献立"
    assert "省略" not in payload["embeds"][0]["description"]
