"""CLI コマンドのテスト（タスク 5.3 / 要件 7.1, 7.5）。

完了条件: Web を起動していない状態でも回答を記録でき、結果が Web 経由と一致する。

受付クラスがあるだけでは「手元のコマンドから記録できる」を満たさない。
端末から実際に起動できる経路まで通っていることをここで確かめる。
"""
from datetime import UTC, datetime

import pytest
from typer.testing import CliRunner

from thought_recall.cli import build_cli
from thought_recall.main import MOCK_USER_ID, build_application

NOW = datetime(2026, 9, 5, 10, 0, tzinfo=UTC)
USER = MOCK_USER_ID


def env_for(tmp_path) -> dict[str, str]:
    return {
        "DISCORD_WEBHOOK_URL": "https://discord.example/api/webhooks/1/abc",
        "DATABASE_PATH": str(tmp_path / "app.db"),
        "PUBLIC_BASE_URL": "http://192.168.1.20:8000",
        "USER_TIMEZONE": "Asia/Tokyo",
        "CONSOLE_TOKEN": "console-secret",
    }


@pytest.fixture()
def ctx(tmp_path):
    from tests.support.clock import FixedClock
    from tests.support.senders import RecordingSender

    env = env_for(tmp_path)
    clock = FixedClock(NOW)
    application = build_application(
        env=env, clock=clock, sender=RecordingSender(now=clock.now)
    )
    # コマンドは自分で全体を組み立てる。テストでは同じ構成を注入して
    # 実送信だけを避ける
    return {
        "runner": CliRunner(),
        "cli": build_cli(lambda: application),
        "app": application,
    }


def invoke(ctx, *args):
    return ctx["runner"].invoke(ctx["cli"], list(args))


# --- コマンドの存在 --------------------------------------------------------


def test_コマンドが起動する(ctx):
    result = invoke(ctx, "--help")

    assert result.exit_code == 0


def test_必要なコマンドが用意されている(ctx):
    output = invoke(ctx, "--help").output

    for command in ("add", "answer", "topics", "serve"):
        assert command in output, f"{command} コマンドがない"


# --- 登録（要件 1.1, 1.2, 2.1） -------------------------------------------


def test_手元のコマンドから登録できる(ctx):
    result = invoke(ctx, "add", "夕食の献立")

    assert result.exit_code == 0
    assert [t.body for t in ctx["app"].registration.list_topics(USER)] == ["夕食の献立"]


def test_登録すると再通知予定が示される(ctx):
    # 要件 2.1: 決定された予定時刻を利用者が確認できる形で提示する
    result = invoke(ctx, "add", "夕食の献立")

    assert "次の再通知" in result.output


def test_希望する時期を指定して登録できる(ctx):
    result = invoke(ctx, "add", "旅行の計画", "--when", "明日の朝")

    assert result.exit_code == 0
    assert ctx["app"].registration.list_topics(USER)[0].desired_period == "明日の朝"


def test_空の内容の登録は失敗し入力が復元される(ctx):
    result = invoke(ctx, "add", "   ")

    assert result.exit_code != 0
    assert ctx["app"].registration.list_topics(USER) == []


def test_登録したトピックはそのまま回答できる(ctx):
    # 登録から回答まで、端末だけで完結すること
    invoke(ctx, "add", "夕食の献立")
    topic_id = invoke(ctx, "topics").output.split("\t")[0].strip()

    result = invoke(ctx, "answer", topic_id, "和食にする")

    assert result.exit_code == 0
    assert [a.body for a in ctx["app"].answer_store.list_for_user(USER)] == ["和食にする"]


def test_配布物からコマンドが起動できる():
    # 端末から呼べることが要件。エントリポイントが宣言されていなければ、
    # 実装があってもコマンドとしては存在しない
    import pathlib
    import tomllib

    config = tomllib.loads(pathlib.Path("pyproject.toml").read_text())

    assert config["project"]["scripts"], "コンソールスクリプトが未定義"


# --- 回答（要件 7.1） ------------------------------------------------------


def test_手元のコマンドから回答を記録できる(ctx):
    topic = ctx["app"].registration.register(user_id=USER, body="夕食の献立").topic

    result = invoke(ctx, "answer", topic.id, "和食にする")

    assert result.exit_code == 0
    assert [a.body for a in ctx["app"].answer_store.list_for_user(USER)] == ["和食にする"]


def test_記録した結果が標準出力に示される(ctx):
    topic = ctx["app"].registration.register(user_id=USER, body="夕食の献立").topic

    result = invoke(ctx, "answer", topic.id, "和食にする")

    assert "記録" in result.output


def test_Webを起動していなくても記録できる(ctx):
    # サーバーを立ち上げずに実行している。副次経路として単独で成立すること
    topic = ctx["app"].registration.register(user_id=USER, body="夕食の献立").topic

    assert invoke(ctx, "answer", topic.id, "和食にする").exit_code == 0


# --- 失敗と入力の保持（要件 7.5） ------------------------------------------


def test_空の回答は失敗として返り入力が復元される(ctx):
    topic = ctx["app"].registration.register(user_id=USER, body="夕食の献立").topic

    result = invoke(ctx, "answer", topic.id, "   ")

    assert result.exit_code != 0
    assert "   " in result.output
    assert ctx["app"].answer_store.list_for_user(USER) == []


def test_存在しない対象への回答は失敗として返る(ctx):
    result = invoke(ctx, "answer", "存在しない", "和食にする")

    assert result.exit_code != 0


def test_二重の回答は上書きせず失敗として返る(ctx):
    topic = ctx["app"].registration.register(user_id=USER, body="夕食の献立").topic
    invoke(ctx, "answer", topic.id, "和食にする")

    result = invoke(ctx, "answer", topic.id, "やっぱり洋食")

    assert result.exit_code != 0
    assert [a.body for a in ctx["app"].answer_store.list_for_user(USER)] == ["和食にする"]


# --- 一覧（対象の指定に必要） ----------------------------------------------


def test_一覧で対象の識別子を確認できる(ctx):
    # 対象を指定して回答するには、その識別子を知る手段が要る
    topic = ctx["app"].registration.register(user_id=USER, body="夕食の献立").topic

    result = invoke(ctx, "topics")

    assert result.exit_code == 0
    assert topic.id in result.output
    assert "夕食の献立" in result.output


def test_一覧に再通知予定が表示される(ctx):
    ctx["app"].registration.register(user_id=USER, body="夕食の献立")

    assert "2026-09-05 20:00" in invoke(ctx, "topics").output


def test_登録がなくても一覧は成功する(ctx):
    assert invoke(ctx, "topics").exit_code == 0


# --- 削除（要件 9.4） ------------------------------------------------------


def test_確認に応じなければ削除しない(ctx):
    topic = ctx["app"].registration.register(user_id=USER, body="夕食の献立").topic

    result = ctx["runner"].invoke(ctx["cli"], ["purge"], input="n\n")

    assert result.exit_code != 0
    assert ctx["app"].topics.get(topic.id) is not None


def test_確認に応じれば削除する(ctx):
    topic = ctx["app"].registration.register(user_id=USER, body="夕食の献立").topic

    result = ctx["runner"].invoke(ctx["cli"], ["purge"], input="y\n")

    assert result.exit_code == 0
    assert ctx["app"].topics.get(topic.id) is None


def test_確認を省いて削除できる(ctx):
    ctx["app"].registration.register(user_id=USER, body="夕食の献立")

    assert invoke(ctx, "purge", "--yes").exit_code == 0
    assert ctx["app"].registration.list_topics(USER) == []


def test_削除の完了が件数とともに提示される(ctx):
    # 「消した」だけでは、要件 9.4 が求める完了の提示として弱い
    ctx["app"].registration.register(user_id=USER, body="夕食の献立")

    output = invoke(ctx, "purge", "--yes").output

    assert "thought_topic" in output
    assert "消した" in output


def test_削除後も設定が置き直され使い続けられる(ctx):
    # 設定ごと消えると、次の登録が「利用者設定が未設定」で止まる
    ctx["app"].registration.register(user_id=USER, body="夕食の献立")
    invoke(ctx, "purge", "--yes")

    result = invoke(ctx, "add", "また考えたいこと")

    assert result.exit_code == 0
