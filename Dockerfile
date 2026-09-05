# 公開ホスティング用のイメージ。
#
# スケジューラと Web サーバーは同一プロセスで動く（design.md: LocalWebApp）。
# したがって**このコンテナは1インスタンスしか動かしてはならない**。複数に
# 増えると、同じ予定を複数のプロセスが同時に拾い、通知が重複する。台数の
# 固定は fly.toml が担う。
FROM python:3.11-slim AS base

# .pyc を書かず、出力を溜めない。ログは実行環境が拾うため、
# バッファに残ったまま停止すると最後の数行が失われる
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

# 依存だけを先に入れる。ソースの変更で依存の再取得を起こさないため
COPY pyproject.toml README.md ./
COPY src ./src
RUN pip install --no-cache-dir .

# 永続ボリュームの取り付け先。SQLite のファイルとスケジューラのジョブ表が
# ここに入る。ボリュームを付け忘れると、再起動のたびに預けたものが消える
VOLUME ["/data"]
ENV DATABASE_PATH=/data/thought_recall.db

# 実行環境が注入する待ち受けポート。fly.toml の internal_port と揃える
ENV PORT=8080
EXPOSE 8080

# root で走らせない。書き込むのはボリュームだけなので、その所有だけ渡す
RUN useradd --create-home --uid 10001 recall \
    && mkdir -p /data \
    && chown -R recall:recall /data
USER recall

# CLI の `serve` を入口にする。起動経路を2つに分けない（cli.py の方針）
CMD ["thought-recall", "serve"]
