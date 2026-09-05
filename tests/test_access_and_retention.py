"""到達制御と入力保持の追加検証（タスク 9.3 / 要件 1.3, 7.5, 9.1）。

完了条件: トークンなし・未知・失効での回答が拒否され、保存失敗時に Web と CLI の
双方で入力内容が保持される。

中核の実装で満たされる受入基準の追加的な網羅である。個々の層では検証済みだが、
結線した状態でも同じ性質が保たれることをここで押さえる。到達制御と入力保持は、
どこか一箇所でも破れると利用者の考えごとが漏れるか消えるかのどちらかになる。
"""
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from tests.support.clock import FixedClock
from tests.support.senders import RecordingSender

from thought_recall.adapters.cli_intake import CliAnswerIntake
from thought_recall.application.answers import AnswerRecordingService
from thought_recall.main import MOCK_USER_ID, build_application

NOW = datetime(2026, 9, 5, 10, 0, tzinfo=UTC)
USER = MOCK_USER_ID
CONSOLE = {"t": "console-secret"}

# コンソール側の画面。回答リンク以外もすべて到達制御の対象とする
CONSOLE_GET_PATHS = ("/topics", "/detections", "/metrics")


def env_for(tmp_path) -> dict[str, str]:
    return {
        "DISCORD_WEBHOOK_URL": "https://discord.example/api/webhooks/1/abc",
        "DATABASE_PATH": str(tmp_path / "app.db"),
        "PUBLIC_BASE_URL": "http://192.168.1.20:8000",
        "USER_TIMEZONE": "Asia/Tokyo",
        "CONSOLE_TOKEN": "console-secret",
    }


@pytest.fixture()
def app(tmp_path):
    clock = FixedClock(NOW)
    application = build_application(
        env=env_for(tmp_path), clock=clock, sender=RecordingSender(now=clock.now)
    )
    application.clock = clock
    return application


@pytest.fixture()
def client(app) -> TestClient:
    return TestClient(app.app)


def delivered_token(app) -> str:
    """1件配信し、その回答リンクのトークンを返す。"""
    topic = app.registration.register(user_id=USER, body="夕食の献立").topic
    app.timing.schedule(topic, app.clock.now())
    app.clock.set(app.schedules.get(topic.id).scheduled_at)
    app.dispatch.dispatch_due(app.clock.now())
    return app.sender.sent[-1].answer_link.token


# --- 到達制御（要件 9.1） --------------------------------------------------


def test_トークンなしでは回答ページへ到達できない(client):
    for path in ("/answer", "/answer/"):
        assert client.get(path).status_code in (404, 405), path


def test_未知のトークンでの閲覧が拒否される(client):
    assert client.get("/answer/知らないトークン").status_code == 404


def test_未知のトークンでの回答が拒否される(client, app):
    response = client.post("/answer/知らないトークン", data={"body": "和食にする"})

    assert response.status_code == 404
    assert app.answer_store.list_for_user(USER) == []


def test_失効したトークンでの回答が拒否される(client, app):
    token = delivered_token(app)
    client.post(f"/answer/{token}", data={"body": "和食にする"})

    response = client.post(f"/answer/{token}", data={"body": "やっぱり洋食"})

    assert response.status_code == 410
    assert [a.body for a in app.answer_store.list_for_user(USER)] == ["和食にする"]


def test_有効期限切れのトークンでの回答が拒否される(client, app):
    token = delivered_token(app)
    app.clock.set(app.clock.now() + timedelta(days=2))

    response = client.post(f"/answer/{token}", data={"body": "和食にする"})

    assert response.status_code == 410
    assert app.answer_store.list_for_user(USER) == []


def test_後回しの操作も未知のトークンでは拒否される(client):
    assert client.post("/answer/知らないトークン/defer").status_code == 404


@pytest.mark.parametrize("path", CONSOLE_GET_PATHS)
def test_コンソールの画面はトークンなしでは到達できない(client, path):
    assert client.get(path).status_code == 401


@pytest.mark.parametrize("path", CONSOLE_GET_PATHS)
def test_コンソールの画面は誤ったトークンでも到達できない(client, path):
    assert client.get(path, params={"t": "違うトークン"}).status_code == 401


@pytest.mark.parametrize("path", CONSOLE_GET_PATHS)
def test_正しいトークンならコンソールへ到達できる(client, path):
    assert client.get(path, params=CONSOLE).status_code == 200


def test_書き込みの操作もトークンなしでは拒否される(client, app):
    response = client.post("/topics", data={"body": "夕食の献立"})

    assert response.status_code == 401
    assert app.registration.list_topics(USER) == []


def test_回答の削除もトークンなしでは拒否される(client, app):
    token = delivered_token(app)
    client.post(f"/answer/{token}", data={"body": "和食にする"})
    [answer] = app.answer_store.list_for_user(USER)

    assert client.post(f"/answers/{answer.id}/delete").status_code == 401
    assert app.answer_store.get(answer.id) is not None


# --- 入力の保持（要件 7.5, 1.3） -------------------------------------------


class FailingAnswerStore:
    """保存だけが失敗する差し替え。要件 7.5 の経路を通すため。"""

    def __init__(self, delegate) -> None:
        self._delegate = delegate

    def add(self, answer):
        raise RuntimeError("書き込みに失敗した")

    def __getattr__(self, name):
        return getattr(self._delegate, name)


def failing_answer_service(app) -> AnswerRecordingService:
    return AnswerRecordingService(
        answers=FailingAnswerStore(app.answer_store),
        topics=app.topics,
        schedules=app.schedules,
    )


def test_保存に失敗したときWebは入力内容を再表示する(app):
    # 記録の判断だけを差し替え、それ以外は本番と同じ結線で確かめる
    import copy

    from thought_recall.adapters.web.app import create_app

    token = delivered_token(app)
    deps = copy.copy(app.web_dependencies)
    deps.answers = failing_answer_service(app)
    client = TestClient(create_app(deps))

    response = client.post(f"/answer/{token}", data={"body": "和食にする"})

    assert response.status_code == 500
    assert "和食にする" in response.text, "Web で入力が失われた"
    assert app.answer_store.list_for_user(USER) == []


def test_保存に失敗したときCLIは入力内容を復元する(app, capsys):
    topic = app.registration.register(user_id=USER, body="夕食の献立").topic
    intake = CliAnswerIntake(answers=failing_answer_service(app), clock=app.clock)

    exit_code = intake.run(target=topic.id, body="和食にする")

    assert exit_code != 0
    assert "和食にする" in capsys.readouterr().out, "CLI で入力が失われた"
    assert app.answer_store.list_for_user(USER) == []


def test_空の回答はWebでもCLIでも入力を保持する(app, client, capsys):
    token = delivered_token(app)

    response = client.post(f"/answer/{token}", data={"body": "   "})
    assert response.status_code == 400
    assert "<form" in response.text

    topic = app.registration.list_topics(USER)[0]
    intake = CliAnswerIntake(
        answers=AnswerRecordingService(
            answers=app.answer_store, topics=app.topics, schedules=app.schedules
        ),
        clock=app.clock,
    )
    assert intake.run(target=topic.id, body="   ") != 0
    assert "   " in capsys.readouterr().out


def test_登録の保存に失敗しても入力が保持される(app):
    # 要件 1.3: 登録が完了していないことを伝え、入力を破棄しない
    from thought_recall.application.registration import RegistrationRejected

    class FailingTopicStore:
        def __init__(self, delegate):
            self._delegate = delegate

        def add(self, topic):
            raise RuntimeError("書き込みに失敗した")

        def __getattr__(self, name):
            return getattr(self._delegate, name)

    from thought_recall.application.registration import TopicRegistrationService

    failing = TopicRegistrationService(
        topics=FailingTopicStore(app.topics),
        questions=app.question_resolver,
        clock=app.clock,
        schedules=app.schedules,
        overrides=app.overrides,
            timing=app.timing,
    )

    result = failing.register(user_id=USER, body="夕食の献立", desired_period="今晩")

    assert isinstance(result, RegistrationRejected)
    assert result.submitted_body == "夕食の献立"
    assert result.submitted_desired_period == "今晩"
    assert app.registration.list_topics(USER) == []


def test_空の登録はページ上で入力を保持したまま差し戻される(client, app):
    response = client.post(
        "/topics", params=CONSOLE, data={"body": "   ", "desired_period": "今晩"}
    )

    assert response.status_code == 400
    assert "今晩" in response.text
    assert app.registration.list_topics(USER) == []
