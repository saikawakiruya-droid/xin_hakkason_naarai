"""回答リンクトークンの発行と検証（要件 7.1, 9.1）。

Web サーバーは LAN 内の任意の端末から到達しうる。トークンのない入口を
作らないことが、本フェーズにおける唯一の到達制御である。

**トークンは認証ではない。** 所持者が本人であることの確認手段にすぎず、
マルチユーザー化の際には認証基盤に置き換わる。したがってここでは
「推測されないこと」と「失効すること」だけを担保する。
"""

from __future__ import annotations

import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta

from thought_recall.domain.ports import AnswerLinkTokenStore
from thought_recall.domain.values import AnswerLink, AnswerLinkToken

# 推測を困難にするための乱数長。URL 安全な表現で 43 文字前後になる
TOKEN_BYTES = 32


@dataclass(frozen=True)
class LinkResolved:
    token: str
    user_id: str
    delivery_id: str
    topic_ids: tuple[str, ...]


@dataclass(frozen=True)
class LinkExpired:
    """回答済み、または有効期限切れ。Web 層は 410 として扱う。"""

    reason: str


@dataclass(frozen=True)
class LinkUnknown:
    """未知のトークン。Web 層は 404 として扱う。"""


LinkResolution = LinkResolved | LinkExpired | LinkUnknown


class AnswerLinkIssuer:
    """トークンの発行・検証・失効。

    発行は通知の組み立て時に行う。配信時でないのは、配信が失敗して再送
    されうるためで、再送のたびにトークンが変わると1つの通知に複数の
    有効な入口が生まれる。
    """

    def __init__(
        self,
        *,
        tokens: AnswerLinkTokenStore,
        base_url: str,
        ttl: timedelta,
    ) -> None:
        self._tokens = tokens
        self._base_url = base_url.rstrip("/")
        self._ttl = ttl

    def issue(
        self,
        *,
        delivery_id: str,
        user_id: str,
        topic_ids: list[str] | tuple[str, ...],
        now: datetime,
    ) -> AnswerLink:
        """配信に対する入口を1つだけ用意する。

        既存のトークンがあれば有効期限を延ばさずに使い回す。再送で期限が
        延び続けると、失効という概念が実質的に消える。
        """
        existing = self._tokens.find_by_delivery(delivery_id)
        if existing is not None:
            return self._link(existing.token)

        issued = self._tokens.add(
            AnswerLinkToken(
                token=secrets.token_urlsafe(TOKEN_BYTES),
                user_id=user_id,
                delivery_id=delivery_id,
                topic_ids=tuple(topic_ids),
                issued_at=now,
                expires_at=now + self._ttl,
                consumed_at=None,
            )
        )
        return self._link(issued.token)

    def resolve(self, token: str, *, now: datetime) -> LinkResolution:
        """トークンを検証する。失効と未知を区別するのは、Web 層が 410 と 404 を
        使い分けるため。利用者にとって「期限切れ」と「そんなリンクはない」は別の状況である。
        """
        record = self._tokens.get(token)
        if record is None:
            return LinkUnknown()
        if record.consumed_at is not None:
            return LinkExpired(reason="この通知にはすでに回答済みである")
        if now >= record.expires_at:
            return LinkExpired(reason="回答リンクの有効期限が切れている")
        return LinkResolved(
            token=record.token,
            user_id=record.user_id,
            delivery_id=record.delivery_id,
            topic_ids=record.topic_ids,
        )

    def consume(self, token: str, *, now: datetime) -> bool:
        """回答済みとして失効させる。未知のトークンでは False を返す。"""
        return self._tokens.mark_consumed(token, now)

    def _link(self, token: str) -> AnswerLink:
        return AnswerLink(token=token, url=f"{self._base_url}/answer/{token}")
