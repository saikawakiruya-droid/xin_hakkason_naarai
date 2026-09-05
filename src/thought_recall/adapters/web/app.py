"""手元にない端末から回答・閲覧を行う面（要件 1.4, 3.2, 4.4, 7.1, 7.3, 7.4, 8.2, 9.1）。

この面が存在する理由は、通知を見る端末と回答する端末が一致しないことにある。
夕食の献立のような問いは、PC の前にいない時間に届く（research.md の Decision）。

したがってサーバーは自分以外の端末へ開かれる。**トークンのない入口を作らない**
ことが、その代償として負う唯一の到達制御である。公開ホスティングに移した後も
この前提は変わらないが、到達しうる範囲が LAN から不特定へ広がるため、
トークンの推測困難性と失効が担う重みは増している。

ルーティングと入出力の変換だけを担い、業務判断はアプリケーション層から
引き取らない。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, time, timedelta
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Form, Query, Request
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates

from thought_recall.adapters.link_issuer import (
    AnswerLinkIssuer,
    LinkExpired,
    LinkResolved,
)
from thought_recall.adapters.web.intake import WebAnswerIntake
from thought_recall.application.answers import AnswerRecordingService, AnswerRejected
from thought_recall.application.registration import (
    RegistrationRejected,
    RescheduleRejected,
)
from thought_recall.domain.entities import TopicStatus
from thought_recall.domain.preferences import QuietHours, UserPreferences

TEMPLATES = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))

# 予定の一覧を得るための上限。予定は将来の時刻を持つため、
# 「到達済み」の問い合わせを流用して全件を引く
_FAR_FUTURE = datetime(9999, 12, 31, tzinfo=UTC)

# 記録に失敗した理由と、利用者へ返す HTTP の状態。入力の再表示が要る場合を
# 400/500 に、入口そのものが無効な場合を 410 に割り当てる
# 削除を実行するために打ち込ませる語。取り消せない操作なので、押し間違いでは
# 届かない距離を置く。確認ダイアログではなく入力にするのは、画面を見ずに
# 「はい」を押す動作と区別するため（要件 9.4）
PURGE_CONFIRMATION = "削除する"

REJECTION_STATUS = {
    "empty_body": 400,
    "unknown_target": 404,
    "already_answered": 410,
    "storage_failure": 500,
}


@dataclass
class WebDependencies:
    """Web 層が呼ぶ相手。すべてアプリケーション層かアダプタである。"""

    links: AnswerLinkIssuer
    answers: AnswerRecordingService
    answer_store: Any
    questions: Any
    topics: Any
    registration: Any
    detections: Any
    suggestions: Any
    dispatch: Any
    deliveries: Any
    clock: Any
    console_token: str
    min_suggestion_history: int
    recurring: Any = None
    recurrence_thresholds: Any = None
    metrics: Any = None
    schedules: Any = None
    timezone: Any = None
    overrides: Any = None
    feedback: Any = None
    preferences: Any = None
    purge: Any = None
    # 削除の後に最小の設定を置き直す手続き。設定ごと消えると、次の登録が
    # 「利用者設定が未設定」で止まる。値の出どころは結線側に1つだけ置く
    restore_preferences: Any = None
    # 希望する時期の選択肢。自由入力にすると、規則にない語が黙って
    # 既定へ落ちる。選ばせれば、指定が効いたかどうかが利用者に分かる
    periods: Any = ()


def create_app(deps: WebDependencies, *, lifespan: Any = None) -> FastAPI:
    # lifespan でスケジューラを同居させる。単一プロセスに保つことで
    # SQLite への書き込み主体が1つになる（design.md: LocalWebApp）
    app = FastAPI(title="Thought Recall Reminder", lifespan=lifespan)
    # 回答の受付は専用の実装へ委ねる。ルーティングは入出力の変換に徹する
    intake = WebAnswerIntake(answers=deps.answers)

    def require_console(token: str | None) -> None:
        """回答リンク以外の画面の到達制御。

        LAN 内の他者が到達しうるため、素通りできる画面を作らない。これは
        認証ではなく所持者確認であり、マルチユーザー化時に置き換わる。
        """
        from fastapi import HTTPException

        if token != deps.console_token:
            raise HTTPException(status_code=401, detail="到達が許可されていない")

    def message_page(
        request: Request, *, heading: str, message: str, status: int
    ) -> HTMLResponse:
        return TEMPLATES.TemplateResponse(
            request=request,
            name="message.html",
            context={"heading": heading, "message": message, "timezone": deps.timezone},
            status_code=status,
        )

    def answer_page(
        request: Request,
        resolved: LinkResolved,
        *,
        submitted_body: str = "",
        message: str | None = None,
        status: int = 200,
    ) -> HTMLResponse:
        """回答フォームと、通知本文には載せなかった情報を提示する。

        検出根拠（要件 4.4）と提案の根拠（要件 8.2）をここで出すのは、
        Discord の通知が問いと入口だけを運ぶと決めたためである。
        """
        items = []
        for topic_id in resolved.topic_ids:
            topic = deps.topics.get(topic_id)
            if topic is None:
                continue
            if topic.status is TopicStatus.ANSWERED:
                # 同じリンクに複数載っているとき、片方だけ先に答えることが
                # ある。答え終わったものを札に残すと、二度目の回答が
                # 拒否されるだけの入口として残り続ける
                continue
            detection = (
                deps.detections.find_for_question(resolved.user_id, topic.question_id)
                if topic.question_id
                else None
            )
            suggestion = (
                deps.suggestions.generate(topic.question_id, deps.min_suggestion_history)
                if topic.question_id
                else None
            )
            items.append(
                {
                    # 採用がどの対象への回答になるかは、画面が持ち回る。
                    # 1つのリンクに複数の対象が載るため、提案だけでは決まらない
                    "topic_id": topic.id,
                    "text": topic.body,
                    # いつ預けたかは、答えるときの手がかりになる。
                    # 「5日前の自分が何を気にしていたか」で書き方が変わる
                    "elapsed": _elapsed_label(topic.created_at, deps),
                    "evidence": detection.evidence if detection else None,
                    "suggestion": suggestion,
                }
            )
        return TEMPLATES.TemplateResponse(
            request=request,
            name="answer.html",
            context={
                "items": items,
                "token": resolved.token,
                "submitted_body": submitted_body,
                "message": message,
            },
            status_code=status,
        )

    def resolve_or_page(request: Request, token: str):
        """トークンを解決し、失効・未知はそのまま応答へ変える。

        利用者にとって「期限切れ」と「そんなリンクはない」は別の状況なので、
        410 と 404 を使い分ける。
        """
        resolution = deps.links.resolve(token, now=deps.clock.now())
        if isinstance(resolution, LinkResolved):
            return resolution, None
        if isinstance(resolution, LinkExpired):
            return None, message_page(
                request,
                heading="このリンクは使えない",
                message=resolution.reason,
                status=410,
            )
        return None, message_page(
            request,
            heading="リンクが見つからない",
            message="指定された回答リンクは存在しない",
            status=404,
        )

    @app.get("/answer/{token}", response_class=HTMLResponse)
    def show_answer_page(request: Request, token: str) -> HTMLResponse:
        resolved, failure = resolve_or_page(request, token)
        return failure if failure is not None else answer_page(request, resolved)

    @app.post("/answer/{token}", response_class=HTMLResponse)
    def submit_answer(
        request: Request, token: str, body: str = Form(default="")
    ) -> HTMLResponse:
        resolved, failure = resolve_or_page(request, token)
        if failure is not None:
            return failure

        result = intake.submit_all(
            targets=resolved.topic_ids, body=body, at=deps.clock.now()
        )
        if isinstance(result, AnswerRejected):
            rejected = result
            status = REJECTION_STATUS[rejected.reason]
            if status == 410:
                return message_page(
                    request,
                    heading="このリンクは使えない",
                    message=rejected.message,
                    status=410,
                )
            return answer_page(
                request,
                resolved,
                submitted_body=rejected.submitted_body,
                message=rejected.message,
                status=status,
            )

        # 記録できた場合にだけ入口を閉じる。失敗で閉じると、利用者は
        # 入力を持ったまま再試行する先を失う
        deps.links.consume(token, now=deps.clock.now())
        return message_page(
            request,
            heading="記録した",
            message="考えたことを記録した。ありがとう。",
            status=200,
        )

    @app.post("/answer/{token}/defer", response_class=HTMLResponse)
    def defer_answer(request: Request, token: str) -> HTMLResponse:
        """要件 3.2: 後回し。繰り延べの判断はアプリケーション層が持つ。"""
        resolved, failure = resolve_or_page(request, token)
        if failure is not None:
            return failure

        for topic_id in resolved.topic_ids:
            deps.dispatch.defer(topic_id, now=deps.clock.now())
        return message_page(
            request,
            heading="後回しにした",
            message="改めて通知する。",
            status=200,
        )

    def topics_page(
        request: Request,
        *,
        submitted_body: str = "",
        submitted_desired_period: str = "",
        message: str | None = None,
        status: int = 200,
    ) -> HTMLResponse:
        listed = []
        for topic in deps.registration.list_topics(_console_user(deps)):
            # 要件 2.1: 決定された予定時刻を利用者が確認できる形で示す。
            # 根拠を併記するのは要件 2.4 による
            schedule = deps.schedules.get(topic.id) if deps.schedules else None
            listed.append(
                {
                    "topic": topic,
                    "schedule": schedule,
                    "day": _day_label(schedule, deps) if schedule else "",
                }
            )
        return TEMPLATES.TemplateResponse(
            request=request,
            name="topics.html",
            context={
                "page": "topics",
                "topics": listed,
                "timezone": deps.timezone,
                "periods": deps.periods,
                "console_token": deps.console_token,
                "submitted_body": submitted_body,
                "submitted_desired_period": submitted_desired_period,
                "message": message,
            },
            status_code=status,
        )

    @app.get("/topics", response_class=HTMLResponse)
    def list_topics(
        request: Request, t: str | None = Query(default=None)
    ) -> HTMLResponse:
        """要件 1.4: 登録済みトピックの一覧。"""
        require_console(t)
        return topics_page(request)

    @app.post("/topics", response_class=HTMLResponse)
    def create_topic(
        request: Request,
        t: str | None = Query(default=None),
        body: str = Form(default=""),
        desired_period: str = Form(default=""),
    ) -> HTMLResponse:
        require_console(t)
        result = deps.registration.register(
            user_id=_console_user(deps),
            body=body,
            desired_period=desired_period.strip() or None,
        )
        if isinstance(result, RegistrationRejected):
            # 要件 1.3: 入力を破棄せず、そのまま再試行できる状態で返す
            return topics_page(
                request,
                submitted_body=result.submitted_body,
                submitted_desired_period=result.submitted_desired_period or "",
                message=result.message,
                status=400,
            )
        return topics_page(request, message="登録した。")

    @app.post("/topics/{topic_id}/edit", response_class=HTMLResponse)
    def edit_topic(
        request: Request,
        topic_id: str,
        t: str | None = Query(default=None),
        body: str = Form(default=""),
    ) -> HTMLResponse:
        require_console(t)
        try:
            result = deps.registration.edit(topic_id, body=body)
        except LookupError:
            return message_page(
                request,
                heading="見つからない",
                message="指定された考えごとは存在しない",
                status=404,
            )
        if isinstance(result, RegistrationRejected):
            return topics_page(
                request,
                submitted_body=result.submitted_body,
                message=result.message,
                status=400,
            )
        return topics_page(request, message="編集した。")

    @app.post("/topics/{topic_id}/delete", response_class=HTMLResponse)
    def delete_topic(
        request: Request, topic_id: str, t: str | None = Query(default=None)
    ) -> HTMLResponse:
        require_console(t)
        deps.registration.delete(topic_id)
        return topics_page(request, message="削除した。")

    @app.post("/topics/{topic_id}/reschedule", response_class=HTMLResponse)
    def reschedule_topic(
        request: Request,
        topic_id: str,
        t: str | None = Query(default=None),
        scheduled_at: str = Form(default=""),
    ) -> HTMLResponse:
        """要件 2.6: 提示された予定時刻を利用者が変更する。

        入力は利用者ローカル時刻として解釈する。画面が示すのもローカル時刻で
        あり、ここで UTC として読むと利用者の意図と時差の分だけずれる。
        """
        require_console(t)
        try:
            local = datetime.fromisoformat(scheduled_at).replace(
                tzinfo=deps.timezone
            )
        except ValueError:
            return topics_page(
                request,
                message="日時を解釈できなかった。もう一度指定すること",
                status=400,
            )

        result = deps.registration.reschedule(
            topic_id, new_at=local.astimezone(UTC), now=deps.clock.now()
        )
        if isinstance(result, RescheduleRejected):
            return topics_page(request, message=result.message, status=400)
        return topics_page(request, message="再通知の時刻を変更した。")

    def resolved_answer_link(token: str | None) -> LinkResolved | None:
        """有効な回答リンクを解決する。持っていなければ None。"""
        if not token:
            return None
        resolution = deps.links.resolve(token, now=deps.clock.now())
        return resolution if isinstance(resolution, LinkResolved) else None

    def every_topic_answered(topic_ids) -> bool:
        """リンクに載った対象がすべて答え終わったか。

        入口を閉じてよいかの判断に使う。1件答えただけで閉じると、同じ通知に
        載った残りの考えごとへ到達する手段が消える。
        """
        for topic_id in topic_ids:
            topic = deps.topics.get(topic_id)
            if topic is not None and topic.status is not TopicStatus.ANSWERED:
                return False
        return True

    @app.post("/suggestions/{suggestion_id}/feedback", response_class=HTMLResponse)
    def record_suggestion_feedback(
        request: Request,
        suggestion_id: str,
        t: str | None = Query(default=None),
        a: str | None = Query(default=None),
        question_id: str = Form(default=""),
        topic_id: str = Form(default=""),
        accepted: str = Form(default="false"),
    ) -> HTMLResponse:
        """要件 8.4, 8.5: 候補の採否。**採用はその本文で答えることである。**

        採否だけを記録して回答を残さないと、利用者は候補に同意した直後に
        同じ内容を書き写すことになる。それは要件8 が減らそうとした手間そのもので、
        候補を出す意味が消える。却下は記録して回答ページへ戻る——却下しても
        自分の言葉で答える余地は残さなければならない。

        回答ページからも呼ばれるため、コンソールの鍵か有効な回答リンクの
        いずれかで許す。候補が出るのは回答ページであり、そこで扱えなければ
        導線として意味を持たない。
        """
        resolved = resolved_answer_link(a)
        if resolved is None:
            require_console(t)

        adopted = accepted.lower() in ("true", "1", "yes", "on")
        recorded = None

        if adopted and resolved is not None and topic_id:
            # 記録するのは画面から届いた文字列ではなく、いま生成し直した候補で
            # ある。送られてきた本文をそのまま書き込むと、「システムが出した
            # 候補を採用した」という記録の意味が失われる
            suggestion = deps.suggestions.generate(
                question_id, deps.min_suggestion_history
            )
            if suggestion is None or suggestion.id != suggestion_id:
                return answer_page(
                    request,
                    resolved,
                    message="候補が変わっている。いまの候補を確かめること",
                    status=409,
                )

            # 記録するのは候補の言い回しではなく、それが提案している回答である。
            # 言い回しを残すと、次回の候補がそれを元に作られて入れ子になる
            result = intake.submit(
                target=topic_id, body=suggestion.answer_body, at=deps.clock.now()
            )
            if isinstance(result, AnswerRejected):
                status = REJECTION_STATUS[result.reason]
                if status == 410:
                    return message_page(
                        request,
                        heading="このリンクは使えない",
                        message=result.message,
                        status=410,
                    )
                return answer_page(
                    request, resolved, message=result.message, status=status
                )
            recorded = result

        deps.suggestions.record_feedback(
            suggestion_id=suggestion_id,
            user_id=_console_user(deps),
            question_id=question_id,
            accepted=adopted,
            at=deps.clock.now(),
        )

        if recorded is not None:
            if every_topic_answered(resolved.topic_ids):
                # 記録できた後にだけ入口を閉じる
                deps.links.consume(a, now=deps.clock.now())
                return message_page(
                    request,
                    heading="記録した",
                    message="前と同じ答えをそのまま残した。",
                    status=200,
                )
            return answer_page(
                request,
                resolved,
                message="前と同じ答えをそのまま残した。残りにも答えられる。",
            )

        if resolved is not None:
            return answer_page(
                request, resolved, message="この候補は以後出さない。"
            )

        return message_page(
            request,
            heading="記録した",
            message="以後の提案づくりに反映する。",
            status=200,
        )

    # --- 利用者設定とデータ削除（要件 2.3, 2.7, 6.2, 6.4, 7.2, 9.3, 9.4） ------

    def settings_page(
        request: Request, *, message: str | None = None, status: int = 200
    ) -> HTMLResponse:
        return TEMPLATES.TemplateResponse(
            request=request,
            name="settings.html",
            context={
                "page": "settings",
                "preferences": deps.preferences.require(_console_user(deps)),
                "console_token": deps.console_token,
                "timezone": deps.timezone,
                "confirmation": PURGE_CONFIRMATION,
                "message": message,
            },
            status_code=status,
        )

    @app.get("/settings", response_class=HTMLResponse)
    def show_settings(
        request: Request, t: str | None = Query(default=None)
    ) -> HTMLResponse:
        """しきい値を利用者が見て変えられる面。

        値が保存できるだけでは要件を満たさない。抑止時間帯も1日の上限も
        「利用者が決める」ことが要件の中身であり、決める場所がなければ、
        結線に書いた初期値が黙って利用者の意思の代わりになる。
        """
        require_console(t)
        return settings_page(request)

    @app.post("/settings", response_class=HTMLResponse)
    def save_settings(
        request: Request,
        t: str | None = Query(default=None),
        quiet_enabled: str = Form(default=""),
        quiet_start: str = Form(default=""),
        quiet_end: str = Form(default=""),
        daily_limit: str = Form(default=""),
        max_detected_items: str = Form(default=""),
        auto_include_enabled: str = Form(default=""),
        common_opt_in: str = Form(default=""),
        no_response_hours: str = Form(default=""),
    ) -> HTMLResponse:
        require_console(t)
        current = deps.preferences.require(_console_user(deps))

        try:
            quiet_hours = _parse_quiet_hours(quiet_enabled, quiet_start, quiet_end)
            updated = UserPreferences(
                user_id=current.user_id,
                quiet_hours=quiet_hours,
                daily_limit=_positive_int(daily_limit, "1日の通知件数の上限"),
                max_detected_items=_non_negative_int(
                    max_detected_items, "自動で組み込む件数の上限"
                ),
                auto_include_enabled=_checked(auto_include_enabled),
                common_opt_in=_checked(common_opt_in),
                no_response_timeout=timedelta(
                    hours=_positive_int(no_response_hours, "無応答と見なすまでの時間")
                ),
            )
        except ValueError as error:
            # 入力を捨てない。画面は保存済みの値を出し直すため、利用者は
            # どこが通らなかったかを見て入れ直せる
            return settings_page(request, message=str(error), status=400)

        deps.preferences.save(updated)
        return settings_page(request, message="設定を保存した。")

    @app.post("/settings/purge", response_class=HTMLResponse)
    def purge_user_data(
        request: Request,
        t: str | None = Query(default=None),
        confirmation: str = Form(default=""),
    ) -> HTMLResponse:
        """要件 9.4: 自分のデータを消し、消えたことを提示する。

        サービスは前からあったが、利用者から呼ぶ経路がなかった。呼べない
        削除は、あると言えない。
        """
        require_console(t)
        if confirmation.strip() != PURGE_CONFIRMATION:
            return settings_page(
                request,
                message=f"確認のため「{PURGE_CONFIRMATION}」と入力すること",
                status=400,
            )

        result = deps.purge.purge(_console_user(deps))
        if deps.restore_preferences is not None:
            # 設定ごと消えるので置き直す。置き直さないと、次の登録が
            # 「利用者設定が未設定」で止まり、削除した人が使えなくなる
            deps.restore_preferences()

        removed = sum(result.deleted_rows.values())
        return TEMPLATES.TemplateResponse(
            request=request,
            name="message.html",
            context={
                "heading": "削除した",
                "message": (
                    f"預けた考えごと・回答・検出結果・提案の採否を含め、"
                    f"{removed} 件を消した。残っていない。"
                ),
                "timezone": deps.timezone,
            },
            status_code=200,
        )

    @app.get("/history/{question_id}", response_class=HTMLResponse)
    def show_history(
        request: Request, question_id: str, t: str | None = Query(default=None)
    ) -> HTMLResponse:
        """要件 7.3: 過去の回答を対象の問いごとに時系列で提示する。"""
        require_console(t)
        question = deps.questions.get(question_id)
        if question is None:
            return message_page(
                request,
                heading="見つからない",
                message="指定された問いは存在しない",
                status=404,
            )
        return TEMPLATES.TemplateResponse(
            request=request,
            name="history.html",
            context={
                "page": "history",
                "question": question,
                "answers": deps.answer_store.list_for_question(question_id),
                "timezone": deps.timezone,
                "console_token": deps.console_token,
            },
        )

    def detections_page(
        request: Request, *, message: str | None = None
    ) -> HTMLResponse:
        """要件 4.4: 検出された問いの一覧と、その根拠を提示する。

        根拠を出すことが無効化の前提である。「なぜこれが出ているのか」が
        分からないまま外させると、利用者は検出そのものを信用しなくなる。
        """
        user_id = _console_user(deps)
        items = []
        for record in deps.detections.list_for_user(user_id):
            question = deps.questions.get(record.question_id)
            items.append(
                {
                    "record": record,
                    "text": question.representative_text
                    if question
                    else record.question_id,
                }
            )
        return TEMPLATES.TemplateResponse(
            request=request,
            name="detections.html",
            context={
                "page": "detections",
                "detections": items,
                "console_token": deps.console_token,
                "message": message,
            },
        )

    @app.get("/detections", response_class=HTMLResponse)
    def list_detections(
        request: Request, t: str | None = Query(default=None)
    ) -> HTMLResponse:
        require_console(t)
        return detections_page(request)

    @app.post("/detections/{detection_id}/suppress", response_class=HTMLResponse)
    def suppress_detection(
        request: Request, detection_id: str, t: str | None = Query(default=None)
    ) -> HTMLResponse:
        """要件 4.4: 検出結果を無効化する。

        正規化が無関係な問いを束ねた場合の逃げ道でもある。この経路がないと、
        文字列ベースの同一視を採用する前提が崩れる（research.md のリスク）。
        """
        require_console(t)
        if deps.detections.suppress(detection_id) is None:
            return message_page(
                request,
                heading="見つからない",
                message="指定された検出結果は存在しない",
                status=404,
            )
        return detections_page(request, message="以後この問いは自動で出さない。")

    @app.post("/detections/{detection_id}/reject", response_class=HTMLResponse)
    def reject_detection(
        request: Request, detection_id: str, t: str | None = Query(default=None)
    ) -> HTMLResponse:
        """要件 4.3: 却下を1回数える。上限との比較は検出側が行う。"""
        require_console(t)
        record = deps.detections.get(detection_id)
        if record is None:
            return message_page(
                request,
                heading="見つからない",
                message="指定された検出結果は存在しない",
                status=404,
            )
        deps.recurring.reject(
            record.user_id, record.question_id, at=deps.clock.now()
        )
        return detections_page(request, message="今回は出さない。")

    @app.get("/metrics", response_class=HTMLResponse)
    def show_metrics(
        request: Request, t: str | None = Query(default=None)
    ) -> HTMLResponse:
        """要件 10.3, 10.4: 応答の指標と、予定時刻を決めた根拠を提示する。

        時間帯ごとの内訳を出すのは、要件 10.2 の降格が何を見て働いたのかを
        利用者と開発者の双方が確かめられるようにするためである。
        """
        require_console(t)
        user_id = _console_user(deps)
        overall = deps.metrics.summary(user_id)
        by_hour = [
            (hour, summary)
            for hour, summary in (
                (
                    hour,
                    deps.metrics.summary(
                        user_id, local_hour=hour, timezone=deps.timezone
                    ),
                )
                for hour in range(24)
            )
            if summary.total
        ]
        schedules = (
            deps.schedules.list_due(_FAR_FUTURE) if deps.schedules else []
        )
        return TEMPLATES.TemplateResponse(
            request=request,
            name="metrics.html",
            context={
                "page": "metrics",
                "console_token": deps.console_token,
                "overall": overall,
                "by_hour": by_hour,
                "sources": sorted(deps.metrics.source_breakdown(user_id).items()),
                "schedules": schedules,
                "timezone": deps.timezone,
            },
        )

    @app.post("/answers/{answer_id}/delete", response_class=HTMLResponse)
    def delete_answer(
        request: Request, answer_id: str, t: str | None = Query(default=None)
    ) -> HTMLResponse:
        """要件 7.4: 回答を記録から削除する。

        記録そのものを消すのは、以後の提案生成に使わせないためである。
        提案は問い単位の回答履歴から導かれるので、行が残る限り根拠として
        生き続ける。
        """
        require_console(t)
        if not deps.answer_store.delete(answer_id):
            return message_page(
                request,
                heading="見つからない",
                message="指定された回答は存在しない",
                status=404,
            )
        return message_page(
            request,
            heading="削除した",
            message="この回答は以後の提案生成にも使われない。",
            status=200,
        )

    return app


def _console_user(deps: WebDependencies) -> str:
    """コンソールが対象とする利用者。

    単一利用者のモックでは固定値を取る。マルチユーザー化の際は、
    到達制御が認証へ置き換わるのに合わせてここが利用者の識別を返す。
    """
    return "u1"


def _day_label(schedule: Any, deps: WebDependencies) -> str:
    """予定日を「今日 / 明日 / 9月8日」の形で返す。

    時刻だけでは、それが何日後なのかが読み取れない。日付を毎行に出すと
    数字が増えて読みにくいので、近い日は言葉にする。
    """
    local = schedule.scheduled_at.astimezone(deps.timezone).date()
    today = deps.clock.now().astimezone(deps.timezone).date()
    delta = (local - today).days
    if delta == 0:
        return "今日"
    if delta == 1:
        return "明日"
    if delta == 2:
        return "明後日"
    return f"{local.month}月{local.day}日"


def _elapsed_label(moment: datetime, deps: WebDependencies) -> str:
    """預けてからの経過を言葉で返す。"""
    days = (deps.clock.now().astimezone(deps.timezone).date()
            - moment.astimezone(deps.timezone).date()).days
    if days <= 0:
        return "今日 預けた"
    if days == 1:
        return "昨日 預けた"
    return f"{days}日前に預けた"


def _checked(value: str) -> bool:
    """チェックボックスの送信値。未チェックの項目はそもそも送られてこない。"""
    return value.strip().lower() in ("on", "true", "1", "yes")


def _positive_int(raw: str, label: str) -> int:
    value = _non_negative_int(raw, label)
    if value < 1:
        raise ValueError(f"{label}は1以上にすること")
    return value


def _non_negative_int(raw: str, label: str) -> int:
    try:
        value = int(raw.strip())
    except ValueError as error:
        raise ValueError(f"{label}は数値で入力すること") from error
    if value < 0:
        raise ValueError(f"{label}は0以上にすること")
    return value


def _parse_quiet_hours(
    enabled: str, start: str, end: str
) -> QuietHours | None:
    """抑止時間帯。無効は `None` で表す（domain: QuietHours の約束）。"""
    if not _checked(enabled):
        return None
    try:
        parsed = QuietHours(
            start=time.fromisoformat(start.strip()),
            end=time.fromisoformat(end.strip()),
        )
    except ValueError as error:
        raise ValueError(f"通知しない時間帯を解釈できなかった: {error}") from error
    return parsed
