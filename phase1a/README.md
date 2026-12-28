# Phase 1a オフライン試作

FP2 Balcony／Window のゴーストに強い信念推定のオフライン実装。HAへの接続・書き込みは一切行わない。

- 設計正本: `../files/design-philosophy-2026-12-27.md`
- Phase 1設計: `../files/phase1-offline-prototype.md`
- backtest報告: `../files/phase1a-backtest-2026-12-27.md`

## 構成

- `phantom_phase1a.py` — 入力正規化、故障モード付きHMM（潜在状態: absent/target/elsewhere/bed × 故障: normal/ghost/stuck_off/flicker/unavailable）、複数シナリオ包絡区間 `[L,U]`、present/absent/suspect/abstain判断。Python標準ライブラリのみ、フィルタリングのみ（未来参照なし）。
- `config.json` — パラメータ・シナリオ・閾値。`model_version` で版管理。調整時は版を上げ、理由を報告に記録する。
- `run_backtest.py` — 既存スナップショット `../hidden_files/history-check-20261227-*.json` を読み、`results/` に1分刻みCSVと `backtest-summary.json` を出す。2026-12-12再構成トレースも生成する。
- `tests/test_phantom_phase1a.py` — 単体テスト。
- `results/` — 1分刻み出力CSV、要約JSON、テスト出力、v1要約（監査用）。

## 実行

```sh
cd ~/workspace/goals/phantom-probability/phase1a
python3 -m unittest discover -s tests -v
python3 run_backtest.py
```

同じ入力＋同じ設定で同じ出力になる（2026-12-27に2回実行しSHA-256一致を確認）。

## 注意

- 出力区間はシナリオ集合に対する包絡であり、真のcredal下限・上限であることは主張しない。
- unavailable／unknown は不在証拠にしない（判断は必ず `abstain`、在室区間上限は下げない）。
- 部屋全体センサー（Presence Sensor 1）は独立証拠として数えない。Mechanics（8）は出力に記録するのみで尤度には使わない。
