"""設定読み込みのテスト。

要件 9.1: 秘匿値をコードに埋め込まず環境から読む。
タスク 1.1 完了条件: 未設定のとき起動が明確な失敗として停止する。
"""
import pytest

from thought_recall.config import MissingConfiguration, Settings

COMPLETE_ENV = {
    "DISCORD_WEBHOOK_URL": "https://discord.example/api/webhooks/1/abc",
    "DATABASE_PATH": "/tmp/thought.db",
    "PUBLIC_BASE_URL": "http://192.168.1.10:8000",
    "USER_TIMEZONE": "Asia/Tokyo",
    "CONSOLE_TOKEN": "console-secret",
}


def test_環境変数が揃っていれば設定を構築できる():
    settings = Settings.from_env(COMPLETE_ENV)

    assert settings.discord_webhook_url == COMPLETE_ENV["DISCORD_WEBHOOK_URL"]
    assert settings.database_path == COMPLETE_ENV["DATABASE_PATH"]
    assert settings.public_base_url == COMPLETE_ENV["PUBLIC_BASE_URL"]
    assert settings.user_timezone.key == "Asia/Tokyo"


def test_環境が空なら既定値で起動せず失敗する():
    # 既定値をコードに埋め込まないことの検証。空の環境で成功してはならない。
    with pytest.raises(MissingConfiguration):
        Settings.from_env({})


def test_不足しているキーをすべて列挙して報告する():
    with pytest.raises(MissingConfiguration) as excinfo:
        Settings.from_env({"DATABASE_PATH": "/tmp/thought.db"})

    missing = excinfo.value.missing_keys
    assert set(missing) == {
        "DISCORD_WEBHOOK_URL",
        "PUBLIC_BASE_URL",
        "USER_TIMEZONE",
        "CONSOLE_TOKEN",
    }
    # 一度の失敗で不足がすべて分かること
    for key in missing:
        assert key in str(excinfo.value)


def test_空文字は未設定として扱う():
    env = {**COMPLETE_ENV, "DISCORD_WEBHOOK_URL": "   "}

    with pytest.raises(MissingConfiguration) as excinfo:
        Settings.from_env(env)

    assert excinfo.value.missing_keys == ("DISCORD_WEBHOOK_URL",)


def test_不正なタイムゾーンは明確な失敗になる():
    env = {**COMPLETE_ENV, "USER_TIMEZONE": "Mars/Olympus_Mons"}

    with pytest.raises(MissingConfiguration) as excinfo:
        Settings.from_env(env)

    assert "USER_TIMEZONE" in str(excinfo.value)


def test_設定を文字列化しても送信先URLが露出しない():
    # 要件 9.1 / design.md: Webhook URL をログや例外に含めない。
    settings = Settings.from_env(COMPLETE_ENV)

    rendered = f"{settings!r} {settings!s}"
    assert COMPLETE_ENV["DISCORD_WEBHOOK_URL"] not in rendered


# --- ホスティング環境から与えられる値 --------------------------------------


def test_待ち受け先は既定を持つ():
    # 送信先と違い、待ち受けアドレスは実行環境が決める値であって秘匿値でもない
    settings = Settings.from_env(COMPLETE_ENV)

    assert (settings.bind_host, settings.bind_port) == ("0.0.0.0", 8000)


def test_実行環境が注入したポートで待ち受ける():
    # ホスティング環境は PORT を注入する。読まないと、指定されたポートで
    # 上がらないまま起動成功に見える
    settings = Settings.from_env({**COMPLETE_ENV, "PORT": "8080"})

    assert settings.bind_port == 8080


def test_待ち受けアドレスも環境から取れる():
    settings = Settings.from_env({**COMPLETE_ENV, "HOST": "127.0.0.1"})

    assert settings.bind_host == "127.0.0.1"


def test_数値でないポートは黙って既定へ落とさない():
    # 別ポートで上がると、疎通しない事実が起動成功に隠れる
    with pytest.raises(MissingConfiguration) as excinfo:
        Settings.from_env({**COMPLETE_ENV, "PORT": "http"})

    assert excinfo.value.missing_keys == ("PORT",)


# --- 予定表の購読 ----------------------------------------------------------


def test_予定表の購読は必須ではない():
    # 設定しなくても全機能が成立する
    assert Settings.from_env(COMPLETE_ENV).calendar_ics_url is None


def test_予定表の購読URLを読み込める():
    settings = Settings.from_env(
        {**COMPLETE_ENV, "CALENDAR_ICS_URL": "https://example.test/private.ics"}
    )

    assert settings.calendar_ics_url == "https://example.test/private.ics"


def test_予定表の購読URLは文字列表現に出ない():
    # URL を知る者は利用者の予定を読める。ログへ落ちる経路を作らない
    settings = Settings.from_env(
        {**COMPLETE_ENV, "CALENDAR_ICS_URL": "https://example.test/private.ics"}
    )

    assert "private.ics" not in str(settings)
    assert "private.ics" not in repr(settings)
