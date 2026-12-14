---
name: pachi-run
description: >-
  パチンコ店舗の4円台データ収集・分析・GitHub Pages公開。短い指示でスクリプトを叩く。
---

# pachi-run

**会話で全台を手作業取得しない。** スクリプト完結（`needs_ai=false`）。MD・攻略・台CSV・`docs/` は開かない。数値は `brief.py` か要約CSVだけ。

## 指示 → コマンド

詳細は Pages「指示」: `解説/指示一覧.md`

| 指示 | コマンド |
| --- | --- |
| `<店> 午後/全体分析` | `python3 tools/run_pachi.py --store <店> --collect --analyze --publish` |
| 複数店 | `python3 tools/run_pachi.py --stores A,B --collect --analyze --publish` |
| 時間次 | `python3 tools/hourly_update.py --store <店> --publish` |
| 電ホ比較 | `python3 tools/compare_stores.py --stores A,B --denho` |
| HTMLのみ | `./tools/publish.sh "msg" --build-only` |
| 全HTML | `./tools/publish.sh "msg" --full` |
| ユーザー評価一覧 | `python3 tools/fetch_dmm_user_ratings.py` → `python3 tools/build_html.py`（`攻略情報/ユーザー評価一覧.html`） |

店名は `brief.py store` が正規化。`--store` は1店（複数は `--stores`）。

## AIが読んでよいもの

- stdout JSON（`needs_ai` / `summary_csv`）
- `YYYY-MM-DD/<店>/1時間おすすめ_*.csv` など派生CSV
- `needs_ai=true`（exit 2）のときだけ例外確認

## モード

| 言い方 | mode |
| --- | --- |
| 朝イチ / 閉店後 | morning |
| 午後 / 昼 | afternoon |
| 任意 | adhoc |

## 制約（短）

- 4円全台。天井ありは落とさない（`天井ある台`）。
- 通常測り順必須。先入観なし。BDは等価/28玉。分析玉基準は250玉交換。
- 確率は `update_hit_rates`（AIで並べ替えない）。
- 当日フォルダだけ追っかけ。過去日はスナップショット。
- 秘密・`.env` は commit しない。Site Seven は Mac 住宅 IP。
- スマスロは `run_slot.py` 別系統。

## 公開（自動マージ・Pages）

`publish.sh` 既定は増分 HTML（出力は `HTML/`）。Pages: https://kuimac.github.io/pachi/  
レイアウト: `HTML/`・`data/stores`・`data/days`・`content/`（`tools/paths.py`）。

- **main に HTML 関連が入れば Pages 自動反映**（`.github/workflows/pages-build.yml`）。再生成は任意（workflow_dispatch `full`）。
- **公開系 PR は自動マージ**（`.github/workflows/auto-merge-html.yml`）。エージェントは HTML／攻略／data 更新の PR を出したあと、ユーザーに手動マージを求めない。
- Cloud Agent も同様。マージ完了〜Pages デプロイまで自動化が前提（`AGENTS.md` 参照）。
