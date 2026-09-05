"""発表当日のためのデモ操作コマンド。

**本番の経路を迂回しない。** 登録も配信も回答も、実際に動いているサービスを
そのまま呼ぶ。デモ専用の近道を作ると、審査員が見ているものと動いている
ものが別になり、その時点で見せる意味が消える。

このコマンドが行うのは2つだけである。

1. **時間を巻き戻す** — 反復の検出にも応答指標にも数週間の履歴が要る。
   発表の日に数週間待つことはできないので、過去日付の履歴を作る
2. **予定時刻を今にする** — 通知は 20:00 に出る。発表は 20:00 ではない

どちらも「本来なら時間が解決すること」を前借りしているだけで、判断そのものは
一切代行していない。通知の中身も、時刻の根拠も、候補の出方も、本番と同じ経路が
決める。

使い方:

    python demo/demo.py seed      # 履歴を作る（発表前に1回）
    python demo/demo.py status    # いま何が入っているかを見る
    python demo/demo.py fire      # 直近の考えごとを「いま」通知する
    python demo/demo.py reset     # 全部消してやり直す
"""

from __future__ import annotations

import os
import sys
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import typer

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from thought_recall.adapters.persistence.models import DeliveryLog
from thought_recall.domain.entities import (
    ReminderSchedule,
    ThoughtTopic,
    TopicStatus,
)
from thought_recall.domain.values import Answer
from thought_recall.main import build_application

app = typer.Typer(help="発表当日のためのデモ操作", no_args_is_help=True)

# デモで主役になる問い。「答えが出ることより、考え続けることに価値がある問い」の
# 例として選んである。完了して消えるタスクではなく、毎日戻ってくる問いである
MAIN_QUESTION = "夕食の献立"

# 過去の回答。候補が出るには既定3件以上が要る（TUNING.min_suggestion_history）。
# 同じ答えが繰り返されているからこそ候補になる、という筋を見せるために
# 「和食にする」を厚くしてある
PAST_ANSWERS = [
    "和食にする",
    "和食にする",
    "冷蔵庫の残りで済ませる",
    "和食にする",
    "外に食べに行く",
]

# 一緒に預けておく考えごと。1つだけだと「リマインダーアプリ」に見える。
# 答えの出ない問いが並ぶことで、扱っているものがタスクでないと伝わる
SIDE_TOPICS = [
    ("来期のチーム編成をどうするか", "来週"),
    ("引っ越すかどうか", "今週末"),
]

# 応答履歴。時間帯ごとの偏りを作る。8時は無応答が多く、20時はよく答えている——
# この偏りが /metrics に出て、以後 8 時が選ばれなくなる（要件 10.2）
RESPONSE_PATTERN = {
    8: ["no_response"] * 5 + ["answered"] * 1,
    12: ["no_response"] * 3 + ["deferred"] * 2 + ["answered"] * 1,
    20: ["answered"] * 5 + ["deferred"] * 1,
}


def load():
    """本番と同じ組み立てを取り出す。差し替えは一切しない。"""
    try:
        return build_application(env=os.environ)
    except Exception as error:
        typer.echo(f"組み立てに失敗した: {error}")
        typer.echo("環境変数（DISCORD_WEBHOOK_URL ほか）を設定してから実行すること。")
        raise typer.Exit(code=1) from error


def local(application, moment: datetime) -> str:
    return f"{moment.astimezone(application.settings.user_timezone):%m/%d %H:%M}"


@app.command()
def seed(
    weeks: int = typer.Option(3, help="反復の検出に使う履歴の週数"),
) -> None:
    """発表に要る履歴を作る（発表前に1回）。

    作るのは3つ。**いずれも本来なら時間が経てば貯まるもの**である。

    - 反復して登録された「夕食の献立」（→ 繰り返す問いとして検出される）
    - その問いへの過去の回答（→ 候補が出るようになる）
    - 時間帯ごとに偏った応答履歴（→ 指標が出て、悪い時間帯が避けられる）
    """
    application = load()
    user = application.user_id
    now = application.clock.now()
    timezone = application.settings.user_timezone

    typer.echo("履歴を作る。")

    # --- 反復して登録された問い ---------------------------------------
    # 正規化を通して問いのまとまりを作る。ここを迂回すると、検出も候補も
    # 「同じ問い」として繋がらない
    question = application.question_resolver.resolve(MAIN_QUESTION)
    made = 0
    for offset in range(1, weeks * 7 + 1):
        day = now - timedelta(days=offset)
        # 毎日 18 時ごろに思いつく、という規則性を作る。この規則性そのものが
        # 検出の根拠になる（要件 4.2）
        created_at = (
            day.astimezone(timezone).replace(hour=18, minute=0, second=0, microsecond=0)
        ).astimezone(UTC)
        application.topics.add(
            ThoughtTopic(
                id=uuid.uuid4().hex,
                user_id=user,
                body=MAIN_QUESTION,
                question_id=question.id,
                status=TopicStatus.ANSWERED,
                created_at=created_at,
            )
        )
        made += 1
    typer.echo(f"  過去の登録: {made} 件（{MAIN_QUESTION}／毎日 18:00 ごろ）")

    # --- 過去の回答 -----------------------------------------------------
    for index, body in enumerate(PAST_ANSWERS):
        application.answer_store.add(
            Answer(
                id=uuid.uuid4().hex,
                user_id=user,
                topic_id=uuid.uuid4().hex,
                question_id=question.id,
                body=body,
                answered_at=now - timedelta(days=len(PAST_ANSWERS) - index),
            )
        )
    typer.echo(f"  過去の回答: {len(PAST_ANSWERS)} 件（候補が出るのに3件以上が要る）")

    # --- 応答履歴 -------------------------------------------------------
    # 配信記録は過去日付で入れる必要があり、サービス経由では作れない。
    # ここだけストアへ直接書く
    logs = 0
    with application.database.session() as session:
        for hour, kinds in RESPONSE_PATTERN.items():
            for offset, kind in enumerate(kinds):
                delivered_at = (
                    (now - timedelta(days=offset + 1))
                    .astimezone(timezone)
                    .replace(hour=hour, minute=0, second=0, microsecond=0)
                ).astimezone(UTC)
                session.add(
                    DeliveryLog(
                        id=uuid.uuid4().hex,
                        user_id=user,
                        delivered_at=delivered_at,
                        result="delivered",
                        response_kind=kind,
                        responded_at=(
                            delivered_at + timedelta(minutes=12)
                            if kind != "no_response"
                            else None
                        ),
                        evaluated_at=None,
                        item_sources="user_registered",
                    )
                )
                logs += 1
        session.commit()
    typer.echo(f"  応答履歴: {logs} 件（8時は無応答が多く、20時はよく答えている）")

    # --- 検出を走らせる -------------------------------------------------
    # 検出は「その時間帯の通知」に対して行われる（要件 4.2）。18 時に登録して
    # きた問いは 18 時ごろの通知でしか出てこないので、その時刻で走らせる。
    # 発表中に配信が走れば同じことが自動で起きるが、先に走らせておけば
    # /detections が最初から埋まっていて、根拠をその場で見せられる
    from thought_recall.main import RECURRENCE_THRESHOLDS

    target = (
        now.astimezone(timezone).replace(hour=18, minute=0, second=0, microsecond=0)
    ).astimezone(UTC)
    detected = application.web_dependencies.recurring.detect(
        user_id=user, target_time=target, thresholds=RECURRENCE_THRESHOLDS
    )
    typer.echo(f"  検出された繰り返す問い: {len(detected)} 件")

    # --- いま預かっている考えごと ---------------------------------------
    for body, when in SIDE_TOPICS:
        result = application.registration.register(
            user_id=user, body=body, desired_period=when
        )
        typer.echo(f"  預けた: {body}（{when} → {local(application, result.schedule.scheduled_at)}）")

    typer.echo("")
    typer.echo("できた。`python demo/demo.py status` で確認できる。")


@app.command()
def status() -> None:
    """いま何が入っているかを見る。発表直前の点検に使う。"""
    application = load()
    user = application.user_id
    timezone = application.settings.user_timezone

    typer.echo("── 預かっている考えごと ──")
    awaiting = application.topics.list_awaiting_reminder(user)
    if not awaiting:
        typer.echo("  なし")
    for topic in awaiting:
        schedule = application.schedules.get(topic.id)
        when = local(application, schedule.scheduled_at) if schedule else "予定なし"
        typer.echo(f"  {when}  {topic.body}")
        if schedule:
            typer.echo(f"          └ {schedule.rationale.detail}")

    typer.echo("")
    typer.echo("── 繰り返す問い ──")
    detections = application.detections.list_for_user(user)
    if not detections:
        typer.echo("  なし（seed を実行していないか、履歴が足りない）")
    for record in detections:
        evidence = record.evidence
        typer.echo(
            f"  {evidence.occurrence_count} 回／"
            f"{evidence.representative_local_hour} 時ごろ"
        )

    typer.echo("")
    typer.echo("── 届き方 ──")
    summary = application.metrics.summary(user)
    typer.echo(
        f"  回答 {summary.answered_rate:.0%} / "
        f"後回し {summary.deferred_rate:.0%} / "
        f"無応答 {summary.no_response_rate:.0%}（{summary.total} 件）"
    )
    for hour in (8, 12, 20):
        per_hour = application.metrics.summary(user, local_hour=hour, timezone=timezone)
        if per_hour.total:
            typer.echo(
                f"  {hour:>2} 時: 無応答 {per_hour.no_response_rate:.0%}"
                f"（{per_hour.total} 件）"
            )

    typer.echo("")
    typer.echo("── 画面 ──")
    base = application.settings.public_base_url
    typer.echo(f"  {base}/topics?t=<CONSOLE_TOKEN>")
    typer.echo(f"  {base}/detections?t=<CONSOLE_TOKEN>")
    typer.echo(f"  {base}/metrics?t=<CONSOLE_TOKEN>")


@app.command()
def fire(
    topic_id: str = typer.Argument(default="", help="通知する考えごと。省くと直近の1件"),
) -> None:
    """予定時刻を「いま」にして、その場で通知を出す。

    発表は 20:00 ではない。**時刻を前倒しするだけ**で、通知の組み立ても
    送信も回答リンクの発行も本番の経路が行う。
    """
    application = load()
    user = application.user_id
    now = application.clock.now()

    if topic_id:
        topic = application.topics.get(topic_id)
        if topic is None:
            typer.echo(f"その考えごとはない: {topic_id}")
            raise typer.Exit(code=1)
    else:
        awaiting = application.topics.list_awaiting_reminder(user)
        if not awaiting:
            typer.echo("預かっている考えごとがない。先に登録すること。")
            raise typer.Exit(code=1)
        topic = awaiting[-1]

    existing = application.schedules.get(topic.id)
    if existing is None:
        typer.echo("予定がない。時刻を決め直す。")
        existing = application.timing.schedule(topic, now)

    # 予定時刻だけを動かす。根拠は元のまま残す——「なぜこの時刻か」の説明を
    # デモの都合で書き換えると、根拠を残す設計そのものが嘘になる
    application.schedules.save(
        ReminderSchedule(
            topic_id=topic.id,
            user_id=topic.user_id,
            scheduled_at=now - timedelta(seconds=1),
            rationale=existing.rationale,
            defer_count=existing.defer_count,
            pending_delivery_id=existing.pending_delivery_id,
        )
    )

    typer.echo(f"通知する: {topic.body}")
    outcomes = application.dispatch.dispatch_due(now)
    if not outcomes:
        typer.echo("配信されなかった。1日の上限に達している可能性がある。")
        typer.echo("`python demo/demo.py status` で確認すること。")
        raise typer.Exit(code=1)

    for outcome in outcomes:
        typer.echo(f"  → {type(outcome).__name__}")
    typer.echo("Discord を見ること。")


@app.command()
def reset() -> None:
    """全部消してやり直す。リハーサルの後始末に使う。"""
    application = load()
    result = application.purge.purge(application.user_id)
    application.restore_preferences()
    typer.echo(f"{sum(result.deleted_rows.values())} 件を消した。")


if __name__ == "__main__":
    app()
