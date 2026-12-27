# Agent notes (pachi)

## HTML / Pages 自動化

- 公開物は `HTML/`。GitHub Pages Source = **GitHub Actions**（`pages-build.yml`）。
- `main` に `HTML/`（や関連 path）が入ると **Pages HTML build** が自動デプロイする（人間の push / `workflow_dispatch`）。
- HTML・攻略・data・tools など公開系の PR は **Auto-merge HTML publish PRs** が自動マージする（draft / fork 除外）。
- GITHUB_TOKEN による自動マージの push では Pages の `on.push` が発火しないため、auto-merge はマージ後に **Pages HTML build を workflow_dispatch** する。
- エージェントは HTML 更新後に「手動でマージしてください」と止めない。PR を push し、自動マージと Pages 反映を前提にする。
- ローカル／Mac からの通常公開はこれまでどおり `./tools/publish.sh "msg"`（増分）→ push。`main` 直 push ならそのまま Pages 反映。

## 分析

詳細は `.cursor/skills/pachi-run/SKILL.md` と `.cursor/rules/pachi-analysis.mdc`。

- データ取得で台入れ替えがあれば、店舗の台一覧を更新しチャットで表形式報告。
- 台の入れ替えがあった場合、入れ替え前データは削除せず `data/archive/irekae/<店>/` へ移す。分析・おすすめ・履歴集計は入れ替え後の現行機種データだけを使う（`tools/archive_irekae.py`。マニフェストは `<店>/入れ替え現行.json`）。
- 「毎回／必ず／今後」系の運用指示は preferences に加え agent／skill にも記載。
- 収益記録のときは、記録したうえでチャットに **表形式**で返す。列は **打った台番号、機種名、使用金額、出玉数**。円が無い使用は原文、出玉が無い場合は未記載。玉から回収円を再計算しない。
- 収益記録は **Pages のプレイ履歴へ反映**し、PRだけで終わらせず **main まで**入れる。チャットの表も返す。更新: 2026-12-27
- 分析のおすすめは先入観なし。追加で **プレイ結果を見ないおすすめ** と **見たおすすめ** を各10台。見ない側は台データ・期待値・スペックだけ。見た側はリポジトリのプレイ結果・日次収支を参照。
- おすすめは GitHub Pages に反映する。チャットでも **表形式で全て**返す。対象は座る順、避ける台、新台、甘デジ、指定シリーズ、天井ある台、プレイ結果を見ない10台、見た10台。数字が揃った時点で、Pages の完了を待たずチャットへすぐ返す。Pages 反映はその後も main まで行う。
- 攻略情報を追加・更新するときは **電音部の攻略くらい詳しく**書く（構成は `content/攻略情報/Pドラムde電音部 超ドラ熱4500Ver.md`。スペック込み。設置店舗とデータ取得日時は残す）。1万発・3万発・5万発の確率は出典のある公開解析だけを使い、無い数字は作らない。出せない場合は理由を攻略に書く。
