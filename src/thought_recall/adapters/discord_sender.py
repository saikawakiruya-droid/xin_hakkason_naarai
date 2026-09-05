"""Discord Incoming Webhook への送信（要件 3.1, 3.5）。

**送信専用である。** Webhook はインタラクションを受け取れないため、回答の
受信は別のアダプタが担う。両者を同居させると、後に Bot へ移行する際に
通知組み立てのロジックまで巻き込まれる（tech.md「送信と受信の分離」）。

例外を送出せず必ず結果を返すのは、呼び出し側の分岐を型で強制するため。
レート制限を失敗と同じ経路に流すと、遅延であるはずのものが再送されず
配信が落ちる。
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

import httpx

from thought_recall.domain.values import (
    ItemSource,
    NotificationContent,
    SendFailure,
    SendRateLimited,
    SendResult,
    SendSuccess,
)

logger = logging.getLogger(__name__)

# httpx は要求ごとに完全な URL を INFO で記録する。Webhook URL を知る者は
# 誰でも当該チャンネルへ投稿できるため、この既定の記録をそのままにすると
# ログが送信先の漏洩経路になる。アダプタが読み込まれた時点で止める。
logging.getLogger("httpx").setLevel(logging.WARNING)

# 要件 6.3: 各項目の出所を利用者が識別できる形にする
SOURCE_LABELS: dict[ItemSource, str] = {
    "user_registered": "あなたが登録した考えごと",
    "recurring_detected": "繰り返し登録している問い",
    "common_detected": "同じ時期に多くの人が考えている問い",
}

SUCCESS_STATUSES = frozenset({200, 201, 204})

# 項目1件の上限。仕様どおり 1024 文字で、1025 文字は 400 で拒否されることを
# 実機で確認した
FIELD_VALUE_LIMIT = 1024

# embed 全体の上限。仕様は 6,000 文字だが、**その値は信用できない。**
# 実機で日本語を送ると約 3,700 文字で 500 を返し、約 3,100 文字までは通った。
# 仕様値を採ると、拒否が再送を招き、同じ内容を送り続けて一度も届かなくなる。
# 実測の境界より十分下に置く。全文は回答ページで読めるため、通知を削っても
# 利用者は何も失わない
EMBED_TOTAL_LIMIT = 3000
CONTINUES_MARKER = "…（続きは回答ページで）"
RATE_LIMITED_STATUS = 429


class DiscordWebhookSender:
    """`NotificationSender` の Discord 実装。

    Webhook URL は結果・ログ・例外メッセージのいずれにも含めない。URL を知る者は
    誰でも当該チャンネルへ投稿できるため、漏らさない運用が唯一の防御である。
    """

    def __init__(
        self,
        *,
        webhook_url: str,
        client: httpx.Client,
        default_retry_after: timedelta,
        clock_now: Callable[[], datetime] | None = None,
    ) -> None:
        self._webhook_url = webhook_url
        self._client = client
        self._default_retry_after = default_retry_after
        self._now = clock_now or (lambda: datetime.now(UTC))

    def send(self, content: NotificationContent) -> SendResult:
        try:
            response = self._client.post(self._webhook_url, json=self._render(content))
        except httpx.HTTPError:
            # 例外メッセージに URL が載りうるため、内容を引き継がない
            logger.warning("通知の送信に失敗した（通信エラー）")
            return SendFailure(reason="通信に失敗した", retryable=True)

        if response.status_code in SUCCESS_STATUSES:
            return SendSuccess(delivered_at=self._now())
        if response.status_code == RATE_LIMITED_STATUS:
            return SendRateLimited(retry_after=self._retry_after(response))

        logger.warning("通知の送信が拒否された: status=%s", response.status_code)
        return SendFailure(
            reason=f"送信が拒否された（status={response.status_code}）",
            retryable=response.status_code >= 500,
        )

    def _retry_after(self, response: httpx.Response) -> timedelta:
        """待機時間を読む。読めない場合は注入された既定値へ落とす。

        Discord はヘッダと本文の双方で待機時間を返す。片方しかない応答が
        あるため、両方を見る。
        """
        header = response.headers.get("Retry-After")
        if header is not None:
            try:
                return timedelta(seconds=float(header))
            except ValueError:
                pass
        try:
            body = response.json()
        except ValueError:
            return self._default_retry_after
        if isinstance(body, dict) and "retry_after" in body:
            try:
                return timedelta(seconds=float(body["retry_after"]))
            except (TypeError, ValueError):
                return self._default_retry_after
        return self._default_retry_after

    @classmethod
    def _render(cls, content: NotificationContent) -> dict:
        """通知内容を Discord のメッセージ表現へ変換する。

        この変換は本アダプタの専任責務である。検出根拠・回答履歴・提案の根拠は
        載せない。それらは回答ページが提示する（要件 4.4, 7.3, 8.2）。
        押下を処理できない以上、`components` は用いない。

        文字数の上限もここで守る。上限は Discord 固有の制約であり、通知内容の
        組み立てが扱う件数の上限（要件 6.2）とは関心が違う。超えると 400 で
        拒否され、拒否は再送されるため、切り詰めないと同じ内容を送り続けて
        一度も届かない。全文は回答ページで読めるので、通知側を削っても
        利用者は何も失わない。
        """
        title = "考えごとの再通知"
        base = f"[回答する]({content.answer_link.url})"
        overflowed = content.truncated

        fields: list[dict] = []
        used = len(title) + len(base)
        for item in content.items:
            field = {
                "name": SOURCE_LABELS[item.source],
                "value": cls._fit(item.text),
                "inline": False,
            }
            cost = len(field["name"]) + len(field["value"])
            if fields and used + cost > EMBED_TOTAL_LIMIT:
                # 収まらない項目は落とす。ただし空の通知は送らない。
                # 何も載っていない通知は利用者にとって意味を持たない
                overflowed = True
                continue
            fields.append(field)
            used += cost

        description = base
        if overflowed:
            description = f"{description}\n（一部を省略した。すべては回答ページで）"

        return {
            "embeds": [
                {
                    "title": title,
                    "description": description,
                    "fields": fields,
                }
            ]
        }

    @staticmethod
    def _fit(text: str) -> str:
        """項目1件の本文を上限に収める。続きがあることを本文中で示す。"""
        if len(text) <= FIELD_VALUE_LIMIT:
            return text
        return text[: FIELD_VALUE_LIMIT - len(CONTINUES_MARKER)] + CONTINUES_MARKER
