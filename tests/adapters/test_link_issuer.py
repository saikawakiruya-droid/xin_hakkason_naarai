"""回答リンクトークンの発行と検証のテスト（タスク 4.2 / 要件 7.1, 9.1）。

完了条件: 有効なトークンでのみ回答ページに到達でき、未知・失効のトークンは
拒否される。

トークンは認証ではなく所持者確認である。サーバーは LAN 内の任意の端末から
到達しうるため、トークンのない入口を作らないことが唯一の到達制御になる
（design.md: AnswerLinkIssuer）。
"""
import logging
from datetime import UTC, datetime, timedelta

import pytest

from thought_recall.adapters.link_issuer import (
    AnswerLinkIssuer,
    LinkExpired,
    LinkResolved,
    LinkUnknown,
)
from thought_recall.adapters.persistence.repositories import SqlAnswerLinkTokenStore

NOW = datetime(2026, 9, 5, 10, 0, tzinfo=UTC)
USER = "u1"
BASE_URL = "http://192.168.1.20:8000"
TTL = timedelta(hours=12)


@pytest.fixture()
def issuer(database) -> AnswerLinkIssuer:
    """リンクのホスト部と有効期限は設定値として与える。実装内に埋め込まない。"""
    return AnswerLinkIssuer(
        tokens=SqlAnswerLinkTokenStore(database),
        base_url=BASE_URL,
        ttl=TTL,
    )


# --- 発行（要件 7.1） ------------------------------------------------------


def test_発行したトークンで到達できる(issuer):
    link = issuer.issue(delivery_id="d1", user_id=USER, topic_ids=["t1"], now=NOW)

    resolved = issuer.resolve(link.token, now=NOW)

    assert isinstance(resolved, LinkResolved)


def test_トークンは対象の配信とトピックに紐づく(issuer):
    link = issuer.issue(delivery_id="d1", user_id=USER, topic_ids=["t1", "t2"], now=NOW)

    resolved = issuer.resolve(link.token, now=NOW)

    assert resolved.delivery_id == "d1"
    assert resolved.topic_ids == ("t1", "t2")
    assert resolved.user_id == USER


def test_回答リンクのホスト部は設定値から構成される(issuer):
    link = issuer.issue(delivery_id="d1", user_id=USER, topic_ids=["t1"], now=NOW)

    assert link.url == f"{BASE_URL}/answer/{link.token}"


def test_ホスト部の末尾スラッシュは重複しない(database):
    issuer = AnswerLinkIssuer(
        tokens=SqlAnswerLinkTokenStore(database), base_url="http://host:8000/", ttl=TTL
    )

    link = issuer.issue(delivery_id="d1", user_id=USER, topic_ids=["t1"], now=NOW)

    assert "//answer/" not in link.url


def test_トークンは推測が困難な長さの乱数である(issuer):
    first = issuer.issue(delivery_id="d1", user_id=USER, topic_ids=["t1"], now=NOW)
    second = issuer.issue(delivery_id="d2", user_id=USER, topic_ids=["t2"], now=NOW)

    assert len(first.token) >= 32
    assert first.token != second.token


def test_発行時にトークンやURLをログに残さない(issuer, caplog):
    # URL を知る者は誰でも回答ページへ到達できる。ログは共有されうる経路である
    with caplog.at_level(logging.DEBUG):
        link = issuer.issue(delivery_id="d1", user_id=USER, topic_ids=["t1"], now=NOW)

    assert link.token not in caplog.text
    assert BASE_URL not in caplog.text


# --- 1配信に有効なトークンは高々1つ ---------------------------------------


def test_同一の配信には同じトークンを使い回す(issuer):
    # 再送のたびにトークンが変わると、1つの通知に複数の入口が生まれる
    first = issuer.issue(delivery_id="d1", user_id=USER, topic_ids=["t1"], now=NOW)

    second = issuer.issue(delivery_id="d1", user_id=USER, topic_ids=["t1"], now=NOW)

    assert second.token == first.token


def test_使い回したトークンの有効期限は延長されない(issuer):
    # 再送で無期限に延びると、失効という概念が実質的に消える
    issuer.issue(delivery_id="d1", user_id=USER, topic_ids=["t1"], now=NOW)

    later = NOW + timedelta(hours=6)
    link = issuer.issue(delivery_id="d1", user_id=USER, topic_ids=["t1"], now=later)

    assert isinstance(issuer.resolve(link.token, now=NOW + TTL - timedelta(minutes=1)), LinkResolved)
    assert isinstance(issuer.resolve(link.token, now=NOW + TTL), LinkExpired)


def test_異なる配信には異なるトークンを発行する(issuer):
    first = issuer.issue(delivery_id="d1", user_id=USER, topic_ids=["t1"], now=NOW)
    second = issuer.issue(delivery_id="d2", user_id=USER, topic_ids=["t1"], now=NOW)

    assert first.token != second.token


# --- 失効（要件 9.1） ------------------------------------------------------


def test_未知のトークンは拒否される(issuer):
    assert isinstance(issuer.resolve("存在しないトークン", now=NOW), LinkUnknown)


def test_有効期限を過ぎたトークンは拒否される(issuer):
    link = issuer.issue(delivery_id="d1", user_id=USER, topic_ids=["t1"], now=NOW)

    assert isinstance(issuer.resolve(link.token, now=NOW + TTL), LinkExpired)


def test_有効期限の直前までは到達できる(issuer):
    link = issuer.issue(delivery_id="d1", user_id=USER, topic_ids=["t1"], now=NOW)

    resolved = issuer.resolve(link.token, now=NOW + TTL - timedelta(seconds=1))

    assert isinstance(resolved, LinkResolved)


def test_有効期限は注入された値に従う(database):
    issuer = AnswerLinkIssuer(
        tokens=SqlAnswerLinkTokenStore(database), base_url=BASE_URL, ttl=timedelta(minutes=5)
    )
    link = issuer.issue(delivery_id="d1", user_id=USER, topic_ids=["t1"], now=NOW)

    assert isinstance(issuer.resolve(link.token, now=NOW + timedelta(minutes=5)), LinkExpired)


def test_回答済みのトークンは拒否される(issuer):
    link = issuer.issue(delivery_id="d1", user_id=USER, topic_ids=["t1"], now=NOW)

    issuer.consume(link.token, now=NOW + timedelta(minutes=1))

    assert isinstance(issuer.resolve(link.token, now=NOW + timedelta(minutes=2)), LinkExpired)


def test_回答済みの配信には新しいトークンを発行しない(issuer):
    # 失効させたはずの入口が再送で復活しては、失効の意味がない
    link = issuer.issue(delivery_id="d1", user_id=USER, topic_ids=["t1"], now=NOW)
    issuer.consume(link.token, now=NOW + timedelta(minutes=1))

    reissued = issuer.issue(delivery_id="d1", user_id=USER, topic_ids=["t1"], now=NOW)

    assert reissued.token == link.token
    assert isinstance(issuer.resolve(reissued.token, now=NOW + timedelta(minutes=2)), LinkExpired)


def test_未知のトークンの消費は失敗として返る(issuer):
    assert issuer.consume("存在しないトークン", now=NOW) is False
