"""利用者データの削除（要件 9.1, 9.4）。

**派生データを含めて消す。** 回答だけを消して、そこから導いた検出結果や
提案の採否を残せば、削除は形だけのものになる。考えごとが本人の管理下に
あるという確信が崩れれば、利用者は私的な内容を登録しなくなり、
データの価値そのものが失われる（product.md）。

問いのまとまり（`question`）は消さない。問いは利用者に紐づかず、要件 5.1 が
問いごとの利用者数を数えるためである。一人の削除で問いを消すと、他の
利用者の集計が壊れる。
"""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import delete

from thought_recall.adapters.persistence.database import Database
from thought_recall.adapters.persistence.models import Base


@dataclass(frozen=True)
class PurgeResult:
    """削除の完了。利用者へ何がどれだけ消えたかを示す（要件 9.4）。"""

    user_id: str
    deleted_rows: dict[str, int]


class UserDataPurgeService:
    """利用者を辿って、所有する全テーブルから削除する。"""

    def __init__(self, *, database: Database) -> None:
        self._database = database

    @staticmethod
    def user_owned_tables() -> list:
        """利用者識別列を持つテーブル。

        テーブル定義から導く。一覧を手で持つと、テーブルが増えたときに
        削除から漏れる。漏れは静かに起き、要件 9.4 を破ったことに気づけない。
        """
        return [
            table
            for table in Base.metadata.sorted_tables
            if "user_id" in table.columns
        ]

    def purge(self, user_id: str) -> PurgeResult:
        """当該利用者のデータを全テーブルから削除する。

        参照の向きに逆らって消せるよう、依存の深いものから順に処理する。
        SQLite では外部キーが既定で強制されないが、移行先で効くようにしておく。
        """
        deleted: dict[str, int] = {}
        with self._database.session() as session:
            for table in reversed(self.user_owned_tables()):
                result = session.execute(
                    delete(table).where(table.c.user_id == user_id)
                )
                deleted[table.name] = result.rowcount or 0
            session.commit()
        return PurgeResult(user_id=user_id, deleted_rows=deleted)
