# Notion data flow

最終確認日: 2026-08-11

この文書は、現在の `main` とNotionの実スキーマを基準にしています。Notionのページタイトルは表示用で、日付処理のキーには使いません。Daily Logは `Target Date`、各入力DBはそれぞれの正式な日付プロパティを正本とします。

## 自動化の全体像

```text
iPhone / 外部サービス
  ├─ Health condition DB  ─┐
  ├─ Expenses DB          ├─ Phase A: Daily Log作成・入力転記
  ├─ Tasks DB             ┘
  └─ Location Log DB ─────── Phase B: Location summary生成
                                  ↓
                         Phase C: Weather / Expense F / Sleep
                                  / Notes / F Risk / Today advice / Diary
                                  ↓
                         Phase D: Mail送信 → 最終品質ゲート
                                  ↓
                         Notion read-only canary
```

Phase Aは `Daily Diary 01 - Ingest Daily Log`、Phase BはLocation summary、Phase Cは生成・保存、Phase Dはメール配信です。Healthの `no_data`、`stale`、`degraded` はsanitized warningを残して処理を継続し、Health欄なしで日記とメールを生成します。認証・HTTP・Notion API障害を表す `failed` だけは、他ソースの処理とDaily Log要約更新を終えた後にPhase Aを失敗させます。

## DBと責務

| DB | 設定 | このリポジトリの責務 | 読み書き |
| --- | --- | --- | --- |
| Daily Log | `DAILY_LOG_DB_ID` | 日次集約、生成結果、送信メタデータ | 読み書き |
| Health condition | `HEALTH_DB_ID` | 外部送信済みHealthの検証とDaily Log転記 | 読みのみ |
| Expenses | `EXPENSES_DB_ID` | 日次支出、Expense F教師データ | 読みのみ |
| Tasks | `TASK_DB_ID` | Done/DropとDaily Log relation | 主に読み |
| Inbox | `INBOX_DB_ID` | Notes入力 | 読み |
| Location Log | `LOCATION_LOG_DB_ID` | 滞在・天気地点の入力 | 読み |

Health condition DBへ値を送るiPhoneショートカット等は、このリポジトリの管理外です。Workerの `/execute/api/daily_log/ingest_health` はHealth DBを読み、Daily Logへ転記するだけです。

## Healthの品質契約

主要8項目は `Sleep Duration Min`、`Sleep Score`、`Readiness HRV`、`Readiness BPM`、`Kcal`、`Protein`、`Fat`、`Carb` です。

| 状態 | 意味 | Daily Log更新 | Phase A |
| --- | --- | --- | --- |
| `ok` | 主要項目の50%以上があり対象日と一致 | 値がある項目だけ更新 | 継続 |
| `degraded` | 主要項目はあるが50%未満 | 値がある項目だけ更新 | 継続し、診断を残す |
| `no_data` | ページなし、または主要項目が全て空 | 更新しない | 警告して継続 |
| `stale` | `data_date` が対象日と不一致 | 更新しない | 警告して継続 |
| `failed` | 認証、HTTP、Notion API等の失敗 | 更新しない | 失敗 |

診断値は `data_date`、`last_valid_at`、`completeness`、`available_fields`、`error_code` です。ログには項目名と状態だけを出し、Healthの実測値やトークンは出しません。

空値は削除命令として扱いません。栄養、体重、睡眠、Readiness、Meal summary、Meal Photosはいずれも、Health側に有効値がある場合だけDaily Logを更新します。部分的なHealthレコードを再処理しても、Daily Logの既存値を空欄で消しません。

## 食事写真のPFC同期

既定は無効。従来は `ingest_health` が体重だけでも Meal summary を更新していました。
`PFC_MODE=LIVE` かつ `PFC_CUTOVER_DATE`（JST 集計日、例 `2028-04-01`）以降は、
同処理から栄養4列と Meal summary を外し、下記の同期に限定します。体重、睡眠、既存写真添付は継続します。
栄養4列だけで Health の充足率は50%ですが、睡眠の有無は独立に判定します。

### 設定・権限

- 日記 Worker の環境ごとに既存の `HEALTH_DB_ID`、`DAILY_LOG_DB_ID` と
  `PFC_HEALTH_DATA_SOURCE_ID`、`PFC_DAILY_DATA_SOURCE_ID` を照合します。
  [Notion 2025-09-03](https://developers.notion.com/docs/upgrade-guide-2025-09-03) のデータソースを指定します。
  既存の Notion 接続に必要な権限は Health の読取と Daily Log の読取・更新です。DBや列の新設はありません。
- Health の Date、Daily Log の Target Date は日付のみ、両DBの Kcal、Protein、Fat、Carb は number、
  Daily Log の Meal summary は rich_text です。列名の別名やタイトルによる代替照合は行いません。
- Windows の呼出元と Worker のシークレットに同一の `PFC_SYNC_TOKEN` を設定します。
  専用に生成した32文字以上のランダム値を使い、通常の Worker 認証や Notion トークンと分けます。
  秘密を引数、ソース、ログに残さないでください。OFF、SHADOW、未設定では専用APIは404です。

### 同期契約

既存写真処理側から `POST /execute/api/daily_log/sync_meal_pfc` に専用 Bearer で送ります。合成例を示します。

```json
{"target_date":"2028-04-01","values":{"Kcal":625,"Protein":56.5,"Fat":15.2,"Carb":65.2},"previous":null}
```

初回は previous を null にし、更新時は前回同期確認済みの4値を指定します。
最後の明細を除外するときだけ values を null にして前回値を必ず指定します。
入力は Health の読戻しと一致する必要があります。未作成・重複・違う日付・既存編集との競合は409です。
Daily Log未作成なら通常の作成処理を待ち、次回に同期のみ再試行します。
成功応答は `{"ok":true,"values":...}` で、4値と Meal summary を再照合します。
同一データの再送では更新しません。503や応答不明時も同じ previous と values で再照合します。
日付・理由コード・件数のみ記録し、応答本文、署名URL、個別値はログに残しません。
Notion は読取と書込をまたぐ排他を保証しないため、送信元は単一にし、手修正は Meal Log に限定します。

専用APIはメール・生成処理を起動しません。LIVE対象日のアップロード写真は署名URLを返さず、
閲覧権限が必要な日記ページのリンクをメールに表示します。従来の外部添付は維持します。
Python 側は既送信を Mail Input Hash または Mail Sent At で検出し、その日の更新版送信も抑止します。
どちらも失われた場合の配信判定は既存の配信台帳に依存します。

### 検証と切戻し

1. 隔離環境で `workers` 内の `npm install`、`npm test`、`npx tsc --noEmit`、
   `npx wrangler deploy --dry-run`、ルートの `python -m pytest -q tests/test_meal_sync.py` を実行します。
   合成データで不正認証、日付、重複、訂正、取消、429、応答不明、署名URL、睡眠欠測、再送抑止を確認します。
2. 変更前の配備版・設定を保存し、Windows のローカル差分を残したまま `publish/read_daily_log.py` と
   `scripts/daily_job.py` の該当差分を検証します。Worker は OFF で準備します。
   7日間の SHADOW は試験用の食事2DBに限定し、日記側の本番データ・配信に変更がないことを毎日照合します。
3. 別途承認後に切替日と設定を両側で揃え、日記側を先に LIVE にします。
   409、503、同期保留、日次差異、同日配信件数を確認します。この同期の追加AI呼出は0回です。
4. 切戻しは写真側PFCを先にOFFにし、未確定の書込みを照合後に日記側をOFFへ戻します。
   既存起動経路は維持します。復元が必要なら保存済みの対象版・設定を使い、過去値の一括再処理やメール再送を避けます。

## Healthプロパティ対応

| Health condition | Daily Log | 用途 |
| --- | --- | --- |
| `Sleep Start` | `Sleep Start` | 睡眠開始 |
| `Sleep End` | `Sleep End` | 睡眠終了 |
| `Sleep Duration Min` | `Sleep Duration` | 睡眠分数 |
| `Sleep Score` | `Sleep Score` | 睡眠スコア |
| `Sleep Source` | `Sleep Source` | 睡眠取得元 |
| `Sleep Heart Rate` | `Sleep Heart Rate` | 睡眠時心拍 |
| `Deep Duration Min` | `Deep Duration` | 深い睡眠 |
| `REM Duration Min` | `REM Duration` | REM睡眠 |
| `Readiness Stars` | `Readiness Stars` | Readiness |
| `Readiness HRV` | `Readiness HRV` | HRV |
| `Readiness BPM` | `Readiness BPM` | 起床時心拍 |
| `Baseline HRV` | `Baseline HRV` | HRV基準値 |
| `Baseline Waking BPM` | `Baseline Waking BPM` | 起床時心拍基準値 |
| `Protein` / `Fat` / `Carb` / `Kcal` / `Weight` | 同名 | 栄養・体重 |
| `Meal Photos` | `Meal Photos` | 食事写真 |

表示名と内部名の差は、大文字小文字、空白、`_`、`-` を正規化して解決します。複数候補に一致した場合は安全のため書き込みません。

## 日付境界

標準の日付境界はJST 05:00です。睡眠、支出、栄養、位置情報はこの境界で日付帰属を決めます。Study/Ankiのみ意図的に04:00を使います。Today sleepとして使えるのは、対象日の保存済み値か、05:00境界で対象日に帰属する候補だけです。

## 生成データと正本

- Expense Fの正本はExpenses DBの `F` チェックボックスです。
- F Riskの永続状態は現在 `automation-state` ブランチです。Daily Logへの移行は別PRでdual-writeとreadbackを経て行います。
- `Sleep Analysis JP` と `Today Condition Forecast JP` は生成値です。Diaryのraw inputには混ぜません。
- `Location summary (GPT)` が正式な生成先です。`Location summary` は読取互換のみ残しています。
- `Weather Summary` と数値プロパティが正式な天気データです。`Weather` は互換表示として残っています。

## 監視と復旧

1. Phase Aで各入力を取得し、Healthの品質状態を確定します。
2. `no_data / stale / degraded` はDaily Logの既存Healthを保持し、警告を残して後続処理を継続します。
3. `failed` は認証・API障害としてPhase Aを失敗させます。
4. Phase Dはメール送信後に全ソースの品質を再評価し、Health欠損だけならwarningにします。
5. read-only canaryがNotionスキーマ、Expense F query、最新Health、Daily Log読取を独立確認します。
6. Health送信元の復旧手順は [health-recovery.md](health-recovery.md) を参照します。

棚卸し対象は [obsolete-inventory.md](obsolete-inventory.md)、古いOpen PRの扱いは [open-pr-disposition-2026-08-11.md](open-pr-disposition-2026-08-11.md) に分離しています。
