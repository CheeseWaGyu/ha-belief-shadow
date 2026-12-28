# ha-belief-shadow

センサーのゴースト（実在しない在室検知）やゴミデータが Home Assistant の
オートメーションと AI の判断を汚染しないようにするための、区間信念推定の
設計・試作・影モード実装をまとめたリポジトリです。

出発点は phantom probability（Izhakian & Izhakian, arXiv:0901.0902）ですが、
実体が「2つの古典的確率測度の組＝区間確率」であることを踏まえ、
**区間／credal 信念＋故障モード付き状態推定＋robust 意思決定（保留を含む）**
として再構成しています。

## 状態

- Phase 1 / 1a: オフライン設計・実装・backtest 完了（`phase1a/`、`docs/`）
- Phase 2: Lean 4 で数学的核 48 定理を証明、sorry なし（`lean/`）
- Phase 3: 影モードの設計とローカル実装完了、テスト 75 件合格（`shadow/`）。
  **HA への配備は未実施**で、所有者の承認待ちです。

## 構成

| パス | 内容 |
| --- | --- |
| `docs/design-philosophy-2026-12-27.md` | 設計思想の正本 |
| `docs/phase1-offline-prototype.md` | Phase 1 オフライン試作設計 |
| `docs/phase1a-backtest-2026-12-27.md` | Phase 1a backtest 報告 |
| `docs/phase1a-abstain-analysis-2026-12-27.md` | 保留（abstain）約11%の内訳分析 |
| `docs/phase3-shadow-mode-design.md` | Phase 3 影モード設計 |
| `docs/phase3-varco-consumer-check.md` | Varco-JIT consumer としてアドオンを登録できるかの確認 |
| `docs/security-host-network.md` | `host_network: true` 指摘への判断（リスク受容＋送信先 allowlist＋段階分け） |
| `docs/deployment-checklist.md` | 影モード配備の手順と確認項目 |
| `phase1a/` | 故障モード付き HMM＋シナリオ包絡のオフライン実装 |
| `lean/` | Lean 4 形式化（core + Rat のみ、Mathlib なし） |
| `shadow/` | 影モード実装（アドオン＋companion integration＋テスト） |
| `notebooks/` | marimo ノートブック（影モード設計の可視化） |

生のセンサー履歴データは含めていません。backtest の数値は `docs/` の報告に
記録したものが正で、再実行には別途履歴スナップショットが必要です。

## 設計上の不変条件（レビュー観点）

1. 既存センサー値と recorder DB は上書きしない。信念は新規エンティティとして公開する。
2. unavailable / unknown / stale を不在の証拠にしない。判断は
   present / absent / suspect / abstain の4値で、abstain 単独では通知しない。
3. 入力は所有者承認済み grant（read/subscribe/history のみ、actions 0）経由。
   アドオンに HA トークンや `/config` 権限を渡さない。
4. 影モードでは既存オートメーションへ接続しない。作用経路の不在で担保し、
   信念エンティティ参照0件を監査する。
5. 拡張 DB は append-only。観測・介入・ラベルを分離し、ゴースト起因の
   動作が「在室の証拠」として学習される自己確認ループを避ける。
6. シナリオ包絡が保証するのは「列挙したシナリオを囲む」ことまで。
   credal 極値の頂点達成と区間 HMM 前向き計算の包含は未証明（`lean/README.md`）。

## テスト

```bash
cd shadow && python3 -m unittest discover -s tests   # 75 tests
cd lean && lake build                                 # Lean 4.37.1
```
