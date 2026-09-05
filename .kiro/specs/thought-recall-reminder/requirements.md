# Requirements Document

## Project Description (Input)
基本的には考えることを教えることで、適切な時間（決め方は未定）に再通知されるシステムです。追加で、同じ人が同じタイミングで思いつく質問（夕食や明日の予定の振り返り）、もしくは多くの人が同時期に考えた質もんを検出し、自動で通知に入れることと解答を記録することで、提案を添えるようにすることです

## Introduction
Thought Recall Reminder は、利用者が「あとで考えたいこと（思考トピック）」をその場で登録すると、適切なタイミングでそれを再提示（再通知）するシステムである。加えて、同一利用者が特定の時間帯に繰り返し思いつく問い（例: 夕食の献立、明日の予定の振り返り）や、同時期に多くの利用者が考えている問いを検出し、通知に自動で組み込む。利用者の回答は記録され、蓄積された回答履歴をもとに、次に同じ問いを提示する際に提案を添える。

本仕様の中心的価値は「思い出す負荷をシステムが引き受けること」であり、記録・検出・提案はすべてこの再想起体験を強化する手段として位置づける。

なお、再通知タイミングの決定方法は未確定である。本要件では「決定ポリシーが存在し、その結果と根拠が利用者に観測可能であり、利用者が上書きできる」ことを要求し、具体的な決定アルゴリズムは設計フェーズで確定させる。

## Boundary Context
- **In scope**: 思考トピックの登録・保持、再通知タイミングの決定と配信、個人の反復的な問いの検出、複数利用者に共通する問いの検出、検出結果の通知への自動組み込み、回答の記録、回答履歴に基づく提案の付与、タイミング精度の観測。
- **Out of scope**: 汎用的なタスク管理・期限管理（完了率やプロジェクト進捗の管理）、思考トピックの他者との共同編集・共有、専門的助言（医療・法律・投資などの判断）を目的とした回答生成、外部カレンダー・タスク管理サービスとの双方向同期。
- **Adjacent expectations**: 利用者の識別（認証）、通知チャネル（Discord サーバーおよび Webhook の発行）、利用者のタイムゾーンおよび時刻情報は、隣接する仕組みから提供されることを前提とする。本システムはそれらを利用するが、その提供自体は所有しない。

### 段階的なスコープ

初回リリースは **Discord Incoming Webhook を通知チャネルとする単一ユーザー向けモック** とする。

| 区分 | 対象 |
|---|---|
| モック段階で実装する | 要件1・2・3・4・6・7・8・9・10 |
| 後続フェーズへ送る | 要件5（多くの利用者に共通する問いの検出） |

- 要件5 はマルチユーザーを前提とするため、モック段階では設計上の位置づけのみ確定し、実装は行わない。ただし思考トピックと回答の保持方法は、要件5 を後から有効化できる形を崩さないこと。
- 対象利用者を単一の Discord サーバー参加者に限定するのは、後続フェーズで要件5 を有効化した際に、参加者の生活リズムが近いという仮定のもとで少人数でも共起を検出できるようにするためである。
- Discord Incoming Webhook は送信専用であり、通知への応答をチャネル側で受け取れない。したがって要件7（回答の記録）の入力経路は通知の送信経路と分離し、モック段階では通知に添えた導線から回答を受け付ける。この制約は要件7 の受入基準そのものを変更しない。

## Requirements

### Requirement 1: 考えることの登録
**Objective:** 利用者として、頭に浮かんだ「あとで考えたいこと」をその場で素早く登録したい。そうすれば、考える余裕がない瞬間でも忘れずに済む。

#### Acceptance Criteria
1. When 利用者が考えることの内容を入力して登録を実行したとき, the Thought Recall Reminder shall その内容・登録日時・登録した利用者を思考トピックとして保存し、登録が完了したことを利用者に提示する.
2. When 利用者が登録時に希望する再通知時期（例: 今晩、明日の朝、来週）を指定したとき, the Thought Recall Reminder shall その指定を当該トピックの再通知タイミング決定における優先条件として保持する.
3. If 登録内容が空である、または保存に失敗した場合, then the Thought Recall Reminder shall 登録が完了していないことを利用者に通知し、入力内容を破棄せずに再試行できる状態を維持する.
4. The Thought Recall Reminder shall 登録済みの思考トピックを利用者が一覧・編集・削除できる形で提供する.
5. While 思考トピックが未回答かつ終了されていない間, the Thought Recall Reminder shall 当該トピックを再通知の対象として保持する.

### Requirement 2: 再通知タイミングの決定
**Objective:** 利用者として、登録した考えごとを自分が実際に考えられるタイミングで再提示してほしい。そうすれば、通知が単なる中断ではなく思考のきっかけになる。

#### Acceptance Criteria
1. When 思考トピックが登録されたとき, the Thought Recall Reminder shall 有効なタイミング決定ポリシーに基づいて次回の再通知予定時刻を決定し、その予定時刻を利用者が確認できる形で提示する.
2. Where 利用者が再通知時期を明示的に指定している場合, the Thought Recall Reminder shall その指定を他の推定条件より優先して再通知予定時刻を決定する.
3. When 利用者が通知を受け取らない時間帯を設定しているとき and 決定された再通知予定時刻がその時間帯に含まれるとき, the Thought Recall Reminder shall 通知可能となる直近の時刻まで再通知予定時刻を繰り延べる.
4. The Thought Recall Reminder shall 各再通知予定時刻について、その時刻が選ばれた根拠（利用者の明示指定・過去の応答傾向・既定ルールのいずれか）を利用者が確認できる形で記録する.
5. If タイミング決定ポリシーが再通知予定時刻を決定できない場合, then the Thought Recall Reminder shall 既定の代替タイミングを適用し、既定値が使用されたことを根拠として記録する.
6. When 利用者が提示された再通知予定時刻を変更したとき, the Thought Recall Reminder shall 変更後の時刻を採用し、その変更を以後のタイミング決定における入力として保持する.
7. The Thought Recall Reminder shall 利用者ごとの再通知の頻度を、利用者が設定した1日あたりの上限件数以内に収める.

### Requirement 3: 再通知の配信と応答
**Objective:** 利用者として、再通知を受け取った場で「答える」「後回しにする」「もう不要にする」を選びたい。そうすれば、通知が溜まり続けることを避けられる。

#### Acceptance Criteria
1. When 再通知予定時刻に到達したとき, the Thought Recall Reminder shall 対象の思考トピックを含む通知を利用者に配信し、配信日時を記録する.
2. When 利用者が通知に対して後回しを選択したとき, the Thought Recall Reminder shall 再通知予定時刻を繰り延べ、繰り延べの回数を当該トピックに記録する.
3. When 利用者が思考トピックを不要として終了したとき, the Thought Recall Reminder shall 以後そのトピックの再通知を行わない.
4. While 同一の通知タイミングに複数の思考トピックが対象となっている間, the Thought Recall Reminder shall それらを1件の通知にまとめて配信する.
5. If 通知の配信に失敗した場合, then the Thought Recall Reminder shall 配信失敗を記録し、次に配信可能となった時点で再配信を試みる.
6. If 同一トピックの繰り延べ回数が既定の上限を超えた場合, then the Thought Recall Reminder shall そのトピックを継続するか終了するかを利用者に確認する.

### Requirement 4: 個人の反復的な問いの検出
**Objective:** 利用者として、自分が毎回同じ時間帯に思いつく問い（夕食の献立、明日の予定の振り返りなど）を、いちいち登録しなくても提示してほしい。そうすれば、登録の手間そのものを減らせる。

#### Acceptance Criteria
1. When 同一の利用者が類似した内容の問いを既定回数以上登録しているとき and その登録時刻に規則性が認められるとき, the Thought Recall Reminder shall 当該の問いを反復的な問いとして抽出し、規則性のある時間帯とともに記録する.
2. While ある問いが反復的な問いとして記録されている間, the Thought Recall Reminder shall 利用者が明示的に登録しなくても、対応する時間帯の通知に当該の問いを候補として含める.
3. If 反復的な問いとして提示された問いを利用者が既定回数以上却下した場合, then the Thought Recall Reminder shall 当該の問いの自動提示を停止する.
4. The Thought Recall Reminder shall 検出された反復的な問いの一覧と、検出の根拠（登録回数および時間帯）を利用者が確認・無効化できる形で提供する.

### Requirement 5: 多くの利用者に共通する問いの検出
**Objective:** 利用者として、同じ時期に多くの人が考えている問いを知りたい。そうすれば、自分では思いつかなかった観点に気づける。

#### Acceptance Criteria
1. When 既定の期間内に類似した内容の問いを登録した利用者の数が既定のしきい値以上となったとき, the Thought Recall Reminder shall 当該の問いを共通の問いとして抽出する.
2. Where 共通の問いの受け取りが有効化されている場合, the Thought Recall Reminder shall 該当期間の通知に共通の問いを候補として含め、それが他の利用者の傾向に基づく提案であることを明示する.
3. The Thought Recall Reminder shall 共通の問いを抽出および提示する際に、個々の利用者を特定できる情報を含めない.
4. If 類似した問いを登録した利用者の数がしきい値未満である場合, then the Thought Recall Reminder shall 当該の問いを共通の問いとして提示しない.
5. While 利用者が共通の問いの受け取りを無効化している間, the Thought Recall Reminder shall 当該利用者への通知に共通の問いを含めない.

### Requirement 6: 検出された問いの通知への自動組み込みと制御
**Objective:** 利用者として、自動で追加された問いが自分の登録した考えごとを埋もれさせないでほしい。そうすれば、通知の主役が自分の意図であり続ける。

#### Acceptance Criteria
1. When 通知を組み立てるとき, the Thought Recall Reminder shall 利用者が自ら登録した思考トピックを主たる内容として提示し、検出された問いはそれと区別できる形で併記する.
2. The Thought Recall Reminder shall 1件の通知に自動で組み込む検出済みの問いの件数を、利用者が設定した上限以内に制限する.
3. The Thought Recall Reminder shall 通知内の各項目について、それが利用者自身の登録によるものか、反復的な問いの検出によるものか、共通の問いの検出によるものかを識別できる形で提示する.
4. When 利用者が検出された問いの自動組み込みを無効化したとき, the Thought Recall Reminder shall 以後の通知に検出された問いを含めない.

### Requirement 7: 回答の記録
**Objective:** 利用者として、通知に対して考えた結果をその場で残したい。そうすれば、同じことを毎回ゼロから考え直さずに済む。

#### Acceptance Criteria
1. When 利用者が通知内の思考トピックまたは問いに対して回答を入力したとき, the Thought Recall Reminder shall 回答内容・対象・回答日時を記録し、対象を回答済みとして扱う.
2. When 利用者が回答せずに通知を閉じたとき, the Thought Recall Reminder shall 対象を未回答として保持し、タイミング決定ポリシーに従って次回の再通知を予定する.
3. The Thought Recall Reminder shall 過去の回答履歴を、対象の問いごとに時系列で利用者が閲覧できる形で提供する.
4. When 利用者が過去の回答の削除を要求したとき, the Thought Recall Reminder shall 当該の回答を記録から削除し、以後の提案生成に使用しない.
5. If 回答の保存に失敗した場合, then the Thought Recall Reminder shall 保存されていないことを利用者に通知し、入力内容を保持したまま再試行できる状態を維持する.

### Requirement 8: 回答履歴に基づく提案の付与
**Objective:** 利用者として、繰り返し考える問いには過去の自分の答えを踏まえた提案を添えてほしい。そうすれば、判断が早くなり、同じ結論を繰り返し導き出す負担が減る。

#### Acceptance Criteria
1. When 反復的な問いを通知に含めるとき and 当該の問いに対する過去の回答が既定の件数以上記録されているとき, the Thought Recall Reminder shall 過去の回答から導いた提案を当該の問いに添えて提示する.
2. The Thought Recall Reminder shall 提示する各提案について、その根拠となった過去の回答または傾向を利用者が確認できる形で示す.
3. If 提案の根拠となる回答履歴が既定の件数に満たない場合, then the Thought Recall Reminder shall 提案を付与せず、問いのみを提示する.
4. The Thought Recall Reminder shall 提案を確定した指示ではなく候補として提示し、利用者が採用しない選択を取れるようにする.
5. When 利用者が提案を採用または却下したとき, the Thought Recall Reminder shall その結果を記録し、以後の提案生成における入力として用いる.

### Requirement 9: プライバシーとデータ管理
**Objective:** 利用者として、自分の考えごとと回答が自分の管理下にあると確信したい。そうすれば、私的な内容も安心して登録できる。

#### Acceptance Criteria
1. The Thought Recall Reminder shall 思考トピックおよび回答の内容を、登録した利用者本人と本人が許可した範囲に限って提示する.
2. When 共通の問いの検出のために複数利用者のデータを扱うとき, the Thought Recall Reminder shall 個人を識別できる情報を除いた形で集計する.
3. While 利用者が集団的な傾向分析への参加を無効化している間, the Thought Recall Reminder shall 当該利用者のデータを共通の問いの検出に使用しない.
4. When 利用者が自身のデータの削除を要求したとき, the Thought Recall Reminder shall 当該利用者の思考トピック・回答・検出結果を削除し、削除が完了したことを利用者に提示する.

### Requirement 10: タイミング精度の観測と改善
**Objective:** 運用者として、再通知タイミングが実際に適切だったかを測りたい。そうすれば、決定方法が未確定のまま運用を始めても、根拠をもって改善できる。

#### Acceptance Criteria
1. The Thought Recall Reminder shall 通知ごとに、配信時刻・利用者の応答種別（回答・後回し・無応答）・応答までの経過時間を記録する.
2. When ある利用者の特定の時間帯における無応答の割合が既定のしきい値を超えたとき, the Thought Recall Reminder shall 当該利用者に対するその時間帯の再通知の優先度を下げる.
3. The Thought Recall Reminder shall 運用者がタイミング決定ポリシーの効果を評価できるよう、回答率・後回し率・無応答率を確認できる形で提供する.
4. Where 複数のタイミング決定ポリシーが有効化されている場合, the Thought Recall Reminder shall どのポリシーによって各再通知予定時刻が決定されたかを記録する.
