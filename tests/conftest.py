"""テスト全体で共有する土台。"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from tests.support.clock import FixedClock
from tests.support.senders import RecordingSender

from thought_recall.adapters.persistence.database import Database

# 外部へ出る経路を持つ設定。テスト中は環境から取り除く。
OUTBOUND_ENV_KEYS = ("DISCORD_WEBHOOK_URL",)


@pytest.fixture(autouse=True)
def _block_outbound(monkeypatch: pytest.MonkeyPatch) -> None:
    """実行環境に送信先が設定されていても、テストから外部へ出さない。

    これを autouse にしているのは、個々のテストの注意深さに依存させないため。
    """
    for key in OUTBOUND_ENV_KEYS:
        monkeypatch.delenv(key, raising=False)


@pytest.fixture()
def database(tmp_path) -> Database:
    """テストごとに作り直されるデータベース。"""
    db = Database(str(tmp_path / "test.db"))
    db.create_schema()
    return db


@pytest.fixture()
def fixed_clock() -> FixedClock:
    return FixedClock(datetime(2026, 9, 5, 10, 0, tzinfo=UTC))


@pytest.fixture()
def notification_sender() -> RecordingSender:
    return RecordingSender()
