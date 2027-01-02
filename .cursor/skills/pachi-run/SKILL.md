---
name: pachi-run
description: >-
  パチンコ店舗の4円台データ収集・分析・GitHub Pages公開。短い指示でスクリプトを叩く。
---

# pachi-run

**会話で全台を手作業取得しない。** スクリプト完結（`needs_ai=false`）。MD・攻略・台CSV・`docs/` は開かない（**見たおすすめ**のプレイ結果・日次収支だけ例外）。数値は `brief.py` か要約CSVだけ。

## 指示 → コマンド

詳細: Pages「指示」`解説/指示一覧.md`

| 指示 | コマンド |
| --- | --- |
| `<店> 午後/全体分析` | `./tools/pachi <店>` |
| 複数店 | `./tools/pachi A B` |
| 時間次 | `python3 tools/hourly_update.py <店>` |
| 電ホ比較 | `python3 tools/compare_stores.py A B --denho` |
| HTMLのみ | `./tools/publish.sh msg --build-only` |
| 全HTML | `./tools/publish.sh msg --full` |
| ユーザー評価一覧 | `./tools/pachi --ratings` |

店名は `brief.py store` が正規化。フラグなしの `./tools/pachi <店>` は収集+分析+公開。部分実行は `--collect` / `--analyze` のみ。

## AIが読んでよいもの

- stdout JSON（`needs_ai` / `summary_csv`）
- `YYYY-MM-DD/<店>/1時間おすすめ_*.csv` など派生CSV
- `needs_ai=true`（exit 2）のときだけ例外確認
- **見たおすすめ**を出すときだけ `content/プレイ履歴.md` と各日の `日次収支.md`

## モード

| 言い方 | mode |
| --- | --- |
| 朝イチ / 閉店後 | morning |
| 午後 / 昼 | afternoon |
| 任意 | adhoc |

例: `./tools/pachi <店> 午後` または `./tools/pachi <店> --mode afternoon`

## 制約（短）

- 4円全台。天井ありは落とさない（`天井ある台`）。
- 通常測り順必須。先入観なし。追加で **見ないおすすめ**／**見たおすすめ** 各10台。見ない側はプレイ結果を使わず台データ・期待値・スペックだけ。見た側はプレイ結果・日次収支を参照。BDは等価/28玉。分析玉基準は250玉交換。
- おすすめは GitHub Pages に反映する。チャットでも **表形式で全て**返す。対象は座る順、避ける台、新台、甘デジ、指定シリーズ、天井ある台、**スタート多・大当り少ランキング（上位20）**、プレイ結果を見ない10台、見た10台。数字が揃った時点で、Pages の完了を待たずチャットへすぐ返す。Pages 反映はその後も main まで行う。
- 確率は `update_hit_rates`（AIで並べ替えない）。
- 当日フォルダだけ追っかけ。過去日はスナップショット。
- データ取得で **台入れ替え**があれば、当該店舗の台一覧（設置・Pages店舗下層など既存フロー）を更新し、チャットで **表形式**報告。
- 台の**入れ替え**があった場合、入れ替え前データは削除せず **`data/archive/irekae/<店>/` へアーカイブ**し、分析・おすすめ・履歴集計では使わない。使うのは入れ替え後の現行機種データだけ（`python3 tools/archive_irekae.py --store <店>`。collect / analysis_exports からも実行）。
- 「毎回／必ず／今後」系の運用指示は preferences に加え **agent／skill にも記載**。
- 収益記録のときは、記録したうえでチャットに **表形式**で返す。列は **打った台番号、機種名、使用金額、出玉数**。円が無い使用は原文、出玉が無い場合は未記載。玉から回収円を再計算しない。
- 収益記録は **Pages のプレイ履歴へ反映**し、PRだけで終わらせず **main まで**入れる。チャットの表も返す。更新: 2026-12-27
- 攻略情報を追加・更新するときは **電音部の攻略くらい詳しく**書く（`content/攻略情報/Pドラムde電音部 超ドラ熱4500Ver.md` の構成と詳しさ。スペック込み。設置店舗とデータ取得日時は残す）。1万／3万／5万発の確率は出典のある公開解析だけ。無い数字は作らず、出せない理由を攻略に書く。
- **分析**報告・攻略では、機種に **引き戻し**／**ラッシュ終了後の左打ち**／**CZ・チャンスゾーン** がある場合は必ず明記（名称・回転・左右・やめ時／ハイエナ影響。例: ゴジエヴァ暴風ZONE、牙狼玖千ノ宴）。更新: 2026-12-29。
- 秘密・`.env` は commit しない。Site Seven は Mac 住宅 IP。
- スマスロは `run_slot.py` 別系統。

## 公開（自動マージ・Pages）

`publish.sh` 既定は増分 HTML（出力は `HTML/`）。Pages: https://kuimac.github.io/pachi/  
レイアウト: `HTML/`・`data/stores`・`data/days`・`content/`（`tools/paths.py`）。

- **main に HTML 関連が入れば Pages 自動反映**（`.github/workflows/pages-build.yml`）。再生成は任意（workflow_dispatch `full`）。
- **公開系 PR は自動マージ**（`.github/workflows/auto-merge-html.yml`）。エージェントは HTML／攻略／data 更新の PR を出したあと、ユーザーに手動マージを求めない。
- Cloud Agent も同様。マージ完了〜Pages デプロイまで自動化が前提（`AGENTS.md` 参照）。
