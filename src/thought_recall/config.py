"""環境から読み込む実行時設定。

秘匿値と環境依存値をコードに埋め込まないための唯一の入口。
既定値を持たないのは意図的で、未設定のまま起動して誤った送信先へ
通知が飛ぶ事態を防ぐ（要件 9.1）。
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

REQUIRED_KEYS = (
    "DISCORD_WEBHOOK_URL",
    "DATABASE_PATH",
    "PUBLIC_BASE_URL",
    "USER_TIMEZONE",
    # 回答リンク以外の画面の到達制御。サーバーは外部から到達しうるため、
    # 既定値を持たせると誰でも素通りできる入口ができる（要件 9.1）
    "CONSOLE_TOKEN",
)

# 待ち受けアドレス。ホスティング環境が注入する値であって、利用者の判断でも
# 秘匿値でもない。既定値を持たせてよいのはこの性質による
DEFAULT_BIND_HOST = "0.0.0.0"
DEFAULT_BIND_PORT = 8000


def _read_port(environ: Mapping[str, str]) -> int:
    raw = environ.get("PORT", "").strip()
    if not raw:
        return DEFAULT_BIND_PORT
    try:
        return int(raw)
    except ValueError as error:
        raise MissingConfiguration(("PORT",)) from error


class MissingConfiguration(RuntimeError):
    """必須の設定が欠けている、または値として成立していない。"""

    def __init__(self, missing_keys: tuple[str, ...]) -> None:
        self.missing_keys = missing_keys
        joined = ", ".join(missing_keys)
        super().__init__(f"必須の環境変数が設定されていないか不正です: {joined}")


@dataclass(frozen=True)
class Settings:
    """実行時設定。

    `discord_webhook_url` は URL を知る者が誰でも当該チャンネルへ投稿できるため、
    実質的な秘匿値として扱う。repr に含めないのはそのため。
    """

    discord_webhook_url: str = field(repr=False)
    database_path: str
    public_base_url: str
    user_timezone: ZoneInfo
    console_token: str = field(repr=False)
    # 予定表の購読 URL。未設定なら予定表を見ない。設定しなくても全機能が
    # 成立するため必須にしない。URL を知る者は予定を読めるので秘匿値として扱う
    calendar_ics_url: str | None = field(default=None, repr=False)
    bind_host: str = DEFAULT_BIND_HOST
    bind_port: int = DEFAULT_BIND_PORT

    @classmethod
    def from_env(cls, environ: Mapping[str, str]) -> Settings:
        missing: list[str] = [
            key for key in REQUIRED_KEYS if not environ.get(key, "").strip()
        ]

        timezone: ZoneInfo | None = None
        if "USER_TIMEZONE" not in missing:
            try:
                timezone = ZoneInfo(environ["USER_TIMEZONE"].strip())
            except (ZoneInfoNotFoundError, ValueError):
                missing.append("USER_TIMEZONE")

        if missing:
            raise MissingConfiguration(tuple(missing))

        assert timezone is not None  # missing が空なら必ず解決済み
        return cls(
            discord_webhook_url=environ["DISCORD_WEBHOOK_URL"].strip(),
            database_path=environ["DATABASE_PATH"].strip(),
            public_base_url=environ["PUBLIC_BASE_URL"].strip().rstrip("/"),
            user_timezone=timezone,
            console_token=environ["CONSOLE_TOKEN"].strip(),
            calendar_ics_url=environ.get("CALENDAR_ICS_URL", "").strip() or None,
            bind_host=environ.get("HOST", "").strip() or DEFAULT_BIND_HOST,
            # ホスティング環境は待ち受けポートを PORT で注入する。読めない値は
            # 黙って既定へ落とさない。別ポートで上がると疎通しない事実が隠れる
            bind_port=_read_port(environ),
        )

    def __str__(self) -> str:  # 送信先を露出させない
        return (
            f"Settings(database_path={self.database_path!r}, "
            f"public_base_url={self.public_base_url!r}, "
            f"user_timezone={self.user_timezone.key!r})"
        )
