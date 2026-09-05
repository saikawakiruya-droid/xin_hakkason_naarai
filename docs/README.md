# 発表資料の使い方

Human Time Hack / Thought Recall Reminder の発表一式。
**このブランチ（`demo/human-time-hack`）を受け取った人が、まずここを読む。**

---

## 3つの資料の関係

3つは役割が分かれていて、重複していない。片方だけ読んでも本番は回らない。

| 資料 | 答えるもの | 誰が読むか |
|---|---|---|
| [demo-runbook.md](demo-runbook.md) | **何を打つか** — 前日の準備、当日の点検、本番のコマンド、詰まったときの対処 | 手を動かす人 |
| [presentation-script.md](presentation-script.md) | **何を言うか** — 読み上げ用の全文、質疑への備え、削る順序 | 喋る人 |
| [overview.html](overview.html) | **後から見る人に何を渡すか** — 単体で完結する説明ページ | 渡される側 |

runbook の「本番の操作」と script の「4. デモ」は**同じ2分間を別の側から書いている。**
台本には手順を書いていないし、runbook には喋る内容を書いていない。
1人でやるなら両方を並べて開くこと。

---

## 読む順（初めて受け取った人）

1. **[overview.html](overview.html) をブラウザで開く**（3分）
   何を作ったのかが分かる。ここで全体像を掴んでから中に入る
2. **[presentation-script.md](presentation-script.md) を通しで読む**（5分）
   何を主張したいのかが分かる
3. **[demo-runbook.md](demo-runbook.md) の「前日」を実行する**（30分）
   ここで初めて手を動かす
4. **通しでリハーサルを1回**（10分）
   runbook の「本番の操作」を script を見ながらやる

合計1時間弱。**リハーサルは必ずやること。** 環境変数の設定漏れは本番で初めて分かる。

---

## 役割分担

### 1人でやる場合

画面共有するのはターミナルとブラウザ。台本はスマートフォンか手元の紙で見る。
**台本を画面に映さないこと。** 読んでいることが見える。

打つコマンドは3つだけなので、**手に覚えさせる**のが早い。

```bash
thought-recall add "夕食の献立"     # ①
python demo/demo.py fire           # ②
# ③④はブラウザの操作だけ
```

### 2人でやる場合

| 役 | やること |
|---|---|
| 喋る人 | script のとおりに話す。画面は見ない。**操作する人の手を待たない** |
| 操作する人 | runbook のとおりに打つ。**喋る人の合図で動く**（「実際に預けてみます」で①） |

合図の言葉を事前に決めておくこと。リハーサルで1回合わせれば十分。

---

## 人に渡すとき

### 渡していいもの

- このリポジトリ（ブランチごと）
- [overview.html](overview.html) 単体、または公開したページのリンク

### 渡してはいけないもの

- **Discord の Webhook URL** — 知っている人は誰でもそのチャンネルへ投稿できる
- **`CONSOLE_TOKEN`** — 預けた考えごとが全部読める
- **`~/.thought-recall-demo.env`** — 上の2つが入っている
- **`*.db` ファイル** — 預けた考えごとの中身そのもの

`.gitignore` で `.env` と `*.db` は追跡していないので、リポジトリを丸ごと渡しても
これらは付いてこない。**ただし手で渡さないこと。**

受け取った人は、自分の Discord Webhook と自分の `CONSOLE_TOKEN` を発行して使う。
手順は runbook の「前日」にある。

### リポジトリの渡し方（リモートがない場合）

このリポジトリはローカルのみで、GitHub などのリモートを設定していない。
そのまま渡すなら:

```bash
# 1ファイルにまとめる
git bundle create thought-recall.bundle --all

# 受け取った側
git clone thought-recall.bundle thought-recall
cd thought-recall && git checkout demo/human-time-hack
```

GitHub に置くなら、**リポジトリを private にすること。** 公開しても秘匿値は
入っていないが、預けた考えごとを扱う性質上、公開する判断は別途行う。

---

## 発表が終わったら

```bash
python demo/demo.py reset                    # 預けたものを消す
fly secrets set CONSOLE_TOKEN="<新しい値>"    # 画面に映したトークンを無効にする
```

**発表中、トークン付きの URL を画面に映すことになる。** 録画が残る場では特に、
必ずトークンを変えること。

---

## 中身について

- デモの操作コマンド: [`../demo/demo.py`](../demo/demo.py)。本番の経路を迂回しない。
  やるのは「時間を巻き戻す」ことと「予定時刻を今にする」ことの2つだけで、判断は代行しない
- システム自体の説明: [`../README.md`](../README.md)。セットアップと動きの要点
- 何を作って何を作っていないか: [`../.kiro/specs/thought-recall-reminder/`](../.kiro/specs/thought-recall-reminder/)

`overview.html` に載せた文字列（根拠、通知の中身、指標）は**実際に動いている
システムが出したもの**で、書き起こしではない。数字は `demo.py seed` で作った履歴に
よるもので、その旨をページに明記してある。
