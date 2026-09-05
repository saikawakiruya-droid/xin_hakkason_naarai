"""端末からの入口（要件 1.4, 7.1, 7.5）。

回答の副次経路である。主経路は通知内のリンクから開くローカル Web ページで、
通知を見る端末と回答する端末が一致しないという問題はそちらが解く。それでも
端末を残すのは、Web を起動していない場面と、手元で素早く記録したい場面が
残るためである。

**ここに業務判断を置かない。** コマンドは引数を受け取り、結線された受付経路へ
渡し、結果を終了コードへ変換するだけを行う。判断を持たせると、Web と CLI で
振る舞いが分かれ、要件 7.1 の「同一の結果」が崩れる。
"""

from __future__ import annotations

import os
from collections.abc import Callable
from typing import Annotated

import typer

from thought_recall.adapters.cli_intake import CliAnswerIntake
from thought_recall.application.registration import RegistrationRejected

# 組み立てを遅らせるための型。コマンドが呼ばれて初めて設定を読む。
# 読み込み時点で環境を要求すると、`--help` すら設定なしでは出せなくなる
ApplicationFactory = Callable[[], object]


def _default_factory() -> object:
    from thought_recall.main import build_application

    return build_application(env=os.environ)


def build_cli(factory: ApplicationFactory | None = None) -> typer.Typer:
    """コマンド群を組み立てる。

    `factory` を差し替えられるのは、実際に外部へ送信する構成を作らずに
    端末経路を検証するためである。
    """
    build = factory or _default_factory
    cli = typer.Typer(
        help="考えたいことを預かり、適切なタイミングで再提示する",
        no_args_is_help=True,
    )

    @cli.command()
    def add(
        body: Annotated[str, typer.Argument(help="あとで考えたいこと")],
        when: Annotated[
            str | None,
            typer.Option("--when", help="希望する時期（例: 今晩 / 明日の朝 / 来週）"),
        ] = None,
    ) -> None:
        """考えたいことを預ける（要件 1.1, 1.2）。"""
        application = build()
        result = application.registration.register(
            user_id=application.user_id, body=body, desired_period=when
        )
        if isinstance(result, RegistrationRejected):
            typer.echo(f"登録できなかった: {result.message}")
            typer.echo("入力した内容（そのまま再試行できる）:")
            typer.echo(result.submitted_body)
            raise typer.Exit(code=1)

        typer.echo(f"登録した: {result.topic.body}")
        typer.echo(f"識別子: {result.topic.id}")
        if result.schedule is None:
            # 決定できなかった事実を黙って飲み込まない。通知が来ないまま
            # 待たされるより、決まっていないと分かるほうがよい
            typer.echo("次の再通知: 未定（時刻を決められなかった）")
        else:
            local = result.schedule.scheduled_at.astimezone(application.settings.user_timezone)
            typer.echo(f"次の再通知: {local:%Y-%m-%d %H:%M}")
            typer.echo(f"根拠: {result.schedule.rationale.detail}")

    @cli.command()
    def answer(
        topic_id: Annotated[str, typer.Argument(help="回答する考えごとの識別子")],
        body: Annotated[str, typer.Argument(help="考えたこと")],
    ) -> None:
        """考えごとに答える。識別子は `topics` で確認できる。"""
        application = build()
        intake = CliAnswerIntake(
            answers=application.answers, clock=application.clock
        )
        raise typer.Exit(code=intake.run(target=topic_id, body=body))

    @cli.command()
    def topics() -> None:
        """登録した考えごとを一覧する（要件 1.4）。

        回答の対象を指定するには識別子が要る。それを知る手段がなければ
        `answer` は端末から使えない。
        """
        application = build()
        registered = application.registration.list_topics(application.user_id)
        if not registered:
            typer.echo("まだ登録がない。")
            raise typer.Exit(code=0)
        timezone = application.settings.user_timezone
        for topic in registered:
            schedule = application.schedules.get(topic.id)
            when = (
                f"{schedule.scheduled_at.astimezone(timezone):%Y-%m-%d %H:%M}"
                if schedule
                else "予定なし"
            )
            typer.echo(f"{topic.id}\t{topic.status}\t{when}\t{topic.body}")

    @cli.command()
    def purge(
        yes: Annotated[
            bool, typer.Option("--yes", help="確認を省いて実行する")
        ] = False,
    ) -> None:
        """預けたもの・答え・検出結果・採否をすべて消す（要件 9.4）。

        取り消せないので、既定では確認を取る。`--yes` は、確認する相手が
        いない自動実行のために残す。
        """
        application = build()
        if not yes:
            typer.echo("預けた考えごと、答え、見つかった問い、候補の採否をすべて消す。")
            typer.confirm("取り消せない。続けるか", abort=True)

        result = application.purge.purge(application.user_id)
        # 何がどれだけ消えたかを示す。「消した」だけでは、要件 9.4 が求める
        # 「削除が完了したことの提示」として弱い
        for table, count in result.deleted_rows.items():
            if count:
                typer.echo(f"{table}\t{count}")
        typer.echo(f"合計 {sum(result.deleted_rows.values())} 件を消した。")

        # 設定ごと消えるので置き直す。置き直さないと次の登録が
        # 「利用者設定が未設定」で止まる
        application.restore_preferences()

    @cli.command()
    def serve(
        host: str | None = None,
        port: int | None = None,
    ) -> None:
        """スケジューラと回答ページを起動する。

        待ち受け先は既定で設定（`HOST` / `PORT`）から取る。ホスティング環境は
        ポートを注入してくるため、ここを引数だけに固定すると、指定された
        ポートで上がらず疎通しないまま起動成功に見える。

        リバースプロキシの前置を前提に `proxy_headers` を有効にする。
        これがないと、TLS 終端の背後で自分を平文の HTTP だと判断する。
        `PUBLIC_BASE_URL` は設定から与えるため回答リンク自体は正しく作られるが、
        リダイレクトとログの記録元アドレスがずれる。
        """
        import uvicorn

        application = build()
        settings = application.settings
        uvicorn.run(
            application.app,
            host=host or settings.bind_host,
            port=port if port is not None else settings.bind_port,
            proxy_headers=True,
            # 前段は実行環境のロードバランサに限られる。到達できるのは
            # そこだけなので、転送元を絞る意味が薄い
            forwarded_allow_ips="*",
        )

    return cli


app = build_cli()


if __name__ == "__main__":
    app()
