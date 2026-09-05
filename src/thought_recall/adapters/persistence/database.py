"""データベース接続とスキーマ生成。

スケジューラのジョブも同一のファイルに置く。Web サーバーとスケジューラを
同一プロセスで動かす前提のため、書き込み主体をひとつに保てる。
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import Session, sessionmaker

from thought_recall.adapters.persistence.models import Base


class Database:
    def __init__(self, path: str) -> None:
        self._path = path
        self.engine: Engine = create_engine(f"sqlite:///{path}", future=True)
        self._session_factory = sessionmaker(bind=self.engine, expire_on_commit=False)

    @property
    def path(self) -> str:
        return self._path

    def create_schema(self) -> None:
        Base.metadata.create_all(self.engine)

    @contextmanager
    def session(self) -> Iterator[Session]:
        session = self._session_factory()
        try:
            yield session
        finally:
            session.close()
