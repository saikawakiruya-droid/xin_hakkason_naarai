# 発表者の作業手順

Human Time Hack 当日の段取り。**上から順にやれば終わる**ように書いてある。

デモの原則をひとつだけ先に置く。

> **落ちたときに黙らない。** 通知が届かなかったら、届かなかったと言って
> `/topics` の予定表を見せる。取り繕うより、そちらのほうが動いていると伝わる。

---

## 前日（30分）

### 1. 環境を確かめる

```bash
cd <このリポジトリ>
git checkout demo/human-time-hack
uv venv && uv pip install -e ".[dev]"
pytest -q          # 625 passed になること
```

### 2. Discord を用意する

発表で画面に出すチャンネルを**専用に1つ作る**。普段使いのチャンネルを使うと、
関係ない通知が混ざる。

1. チャンネル設定 → 連携サービス → ウェブフック → 新しいウェブフック
2. URL をコピー

### 3. 環境変数を1つのファイルにまとめる

```bash
cat > ~/.thought-recall-demo.env <<'EOF'
export DISCORD_WEBHOOK_URL="https://discord.com/api/webhooks/..."
export DATABASE_PATH="$HOME/.thought-recall/demo.db"
export PUBLIC_BASE_URL="https://<あなたのアプリ>.fly.dev"
export USER_TIMEZONE="Asia/Tokyo"
export CONSOLE_TOKEN="<英数字の長い文字列>"
EOF
mkdir -p "$HOME/.thought-recall"
```

**このファイルは絶対にコミットしない。** `.gitignore` で `.env` は除外してあるが、
ホームディレクトリに置くほうが事故が少ない。

### 4. デプロイする（公開ホスティングを使う場合）

README の「6. 公開ホスティング（Fly.io）」に従う。要点だけ:

```bash
fly launch --no-deploy --name <アプリ名> --region nrt
fly volumes create recall_data --size 1 --region nrt
fly secrets set DISCORD_WEBHOOK_URL="..." CONSOLE_TOKEN="..." PUBLIC_BASE_URL="https://<アプリ名>.fly.dev"
fly deploy
fly status          # マシンが1台だけ running であること
```

**手元の PC で動かす場合**は `PUBLIC_BASE_URL` を LAN アドレスにして、
`caffeinate -is` と併用する。ただし会場の Wi-Fi が端末間通信を遮断していると
スマートフォンからリンクが開けない。**公開ホスティングを強く勧める。**

### 5. 履歴を作る

```bash
source ~/.thought-recall-demo.env
python demo/demo.py seed
python demo/demo.py status
```

`status` に次が出ていれば準備完了。

- 繰り返す問い: `21 回／18 時ごろ`
- 届き方: `8 時: 無応答 83%` / `20 時: 無応答 0%`

### 6. 通しでリハーサルする

本番と同じ手順を1回やる。**やってから `reset` して、もう一度 `seed` する。**

```bash
python demo/demo.py reset
python demo/demo.py seed
```

---

## 当日・開始15分前

### 画面を4つ開いておく

| # | 何を | 備考 |
|---|---|---|
| 1 | ターミナル（環境変数を読み込み済み） | フォントを大きくする |
| 2 | Discord のデモ用チャンネル | 通知はここに出る |
| 3 | スマートフォンの Discord | 実機で開く様子を見せるなら |
| 4 | ブラウザ `/metrics?t=<CONSOLE_TOKEN>` | 最後に見せる |

**トークン付きの URL を画面に映すことになる。** 発表後に `CONSOLE_TOKEN` を
変えるか、`python demo/demo.py reset` でデータを消すこと。

### 直前チェック

```bash
source ~/.thought-recall-demo.env
python demo/demo.py status     # 履歴があるか
fly status                     # 1台だけ running か（ホスティング時）
```

Discord のチャンネルに前回のリハーサルの通知が残っていたら消しておく。

---

## 本番の操作（2分）

台本は [presentation-script.md](presentation-script.md)。ここには**手だけ**を書く。

### ① 預ける（15秒）

```bash
thought-recall add "夕食の献立"
```

画面に出る**根拠の行を指で示す**。ここが独自性の一番の見せどころ。

```
次の再通知: 2026-09-06 20:00
根拠: 時間帯 [8, 12] 時は無応答の割合が 50% 以上だったため優先度を下げ、20 時を選んだ
```

### ② 通知を出す（15秒）

```bash
python demo/demo.py fire
```

Discord の画面に切り替える。数秒で届く。

> 「本当は 20 時に届きます。いまは時刻だけ前倒ししています」と**必ず言う**。
> 黙って前倒しすると、聞いている側は「常時この操作が要る」と受け取る。

### ③ 開いて答える（60秒）

通知の「回答する」を押す。ページに並ぶものを順に指す。

1. 問い（夕食の献立）
2. **「21 回預けている。よく思いつくのは 18 時ごろ」** ← 検出の根拠
3. **「前は『和食にする』と答えている。今回もそれでどうか。」** ← 過去の回答からの候補
4. **［これで答える］を1回押す** ← ここが山場

押すと「前と同じ答えをそのまま残した。」と出る。

### ④ 届き方を見せる（30秒）

ブラウザのタブ4へ。

- 回答率・後回し率・無応答率
- **時間帯ごとの内訳** — 8 時の無応答が突出している
- ①で見せた根拠が、この表から出ていることを繋げる

---

## うまくいかないとき

| 症状 | 原因と対処 |
|---|---|
| `fire` で「配信されなかった」 | 1日の上限（既定5件）に達している。`/settings` で上限を上げるか `reset` → `seed` |
| Discord に届かない | `fly logs` を見る。Webhook URL が違うか、レート制限（`RateLimited` と出る）。**30秒待って再度 `fire`** |
| 回答ページが開けない | `PUBLIC_BASE_URL` がリンクのホストになる。デプロイ後のホスト名と一致しているか |
| 候補が出ない | 過去の回答が3件未満。`python demo/demo.py seed` をやり直す |
| 繰り返す問いが出ない | `seed` を実行していない。または 18 時ごろの通知でないと出ない（要件 4.2 の仕様どおり） |
| 画面が 401 | URL の `?t=` が抜けている |
| 通知が二重に届く | インスタンスが2台以上。`fly scale count 1` |

### 最後の手段

ネットワークが死んだら、**手元で動かす**。

```bash
export PUBLIC_BASE_URL="http://127.0.0.1:8000"
thought-recall serve
```

通知は届かないが、`thought-recall add` の根拠表示と `/metrics` は見せられる。
それだけでも「根拠を残す」「傾向が見える」という主張は通る。

---

## 発表のあと

```bash
python demo/demo.py reset      # 預けたものを消す
fly secrets set CONSOLE_TOKEN="<新しい値>"   # 映したトークンを無効にする
```
