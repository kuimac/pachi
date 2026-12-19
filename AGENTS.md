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
- 「毎回／必ず／今後」系の運用指示は preferences に加え agent／skill にも記載。
- 分析のおすすめは先入観なし。追加で **プレイ結果を見ないおすすめ** と **見たおすすめ** を各10台。見ない側は台データ・期待値・スペックだけ。見た側はリポジトリのプレイ結果・日次収支を参照。
