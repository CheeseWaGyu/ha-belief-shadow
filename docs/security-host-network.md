# host_network: true に関するセキュリティ判断

対象: `shadow/addon/config.yaml` の `host_network: true`
（GitHub Copilot のレビュー指摘「ネットワーク分離の不足、MEDIUM」への回答）

## 結論

指摘自体は妥当です。ただし対策は段階分けし、**影モード期間は
`host_network: true` を明示的なリスク受容として維持**します。
代わりに送信先 allowlist という補償策を実装し、bridge 側の再設計は
Phase 4（自動動作への限定接続）の前、または公開を検討する段階で
実施を判断します。

## なぜ host_network が必要か

- Varco bridge は HA ホストの `127.0.0.1:8787` のみで listen している
  （既存 consumer 全体が使う本番経路。Authority も Tailscale Service
  経由の外部 consumer もここへ接続する）。
- 通常のアドオンコンテナからは 127.0.0.1 に届かないため、信念
  アドオンが bridge へ接続するにはホストのネットワーク名前空間を
  共有するしかない。companion integration への信念更新
  （HA 自身の HTTP ポート上の `/belief` view）も同じ前提。
- 前例として bdzbridge アドオンも同じ形を採っている。

## 検討した選択肢

### 1. bridge をアドオン用ネットワークへ公開し host_network を外す

長期方向としては正しいが、今すぐ実施すると影響が影モードの外に出る。

- bridge は単一アドレス listen のため複数 listen への改修が要り、
  Authority 接続と Tailscale Service 転送の両方に波及する。
  全 consumer が使う本番経路の変更になる。
- アドオン用ネットワークへ公開すると、到達できるのは信念アドオン
  だけでなく全アドオンになる。到達範囲はそのまま
  「access_request を送れる範囲」であり、承認パネルが最後の砦になる。
  分離を強める一方で、別の信頼境界を動かす設計変更である。
- 信念更新の `/belief` 受け口も、127.0.0.1 限定からアドオン
  ネットワーク側の送信元を許す変更が要る。

実施する場合は、access_request のレート制限とセットで設計する。
時期は Phase 4 接続前、または公開検討時。

### 2. host_network 維持＋HA ホスト側ファイアウォールで送信先制限

採らない。HA OS はアプライアンス OS で、ホスト側 iptables 設定は
永続化・サポートとも弱く、OS アップデートで消える／他アドオンを
巻き込む運用負債になる。再現性がなく、このリポジトリでも完結しない。

### 3. 採用: リスク受容＋送信先 allowlist＋段階分け

脅威モデル: 実害は「アドオン内でコード実行を取られた場合に、LAN や
localhost の他サービスへ到達できる」こと。その段階では `/data` の
consumer 秘密鍵も既に手に入っており、host_network の有無は被害の
主因ではない。コードは自前で監査可能、HA トークンなし
（`homeassistant_api: false`）、config マウントなし、grant は
read/subscribe/history のみで actions 0、という現在の形では
MEDIUM はやや過大評価と考える。

補償策として実装したもの:

- シム起動時に送信先 allowlist を検証し、違反は起動エラー
  （fail-closed）にする。許可するのは次の2つだけ。
  - bridge: `ws://127.0.0.1:<port>`（ws のみ、資格情報なし）
  - 信念更新: `http://127.0.0.1:<port>/belief`（http のみ、パス固定）
- `/belief` への POST はリダイレクトをエラーとして扱い、許可された
  loopback 応答から別の宛先へ payload が転送されないようにする。
- 静的テストで固定する（`shadow/tests/test_shim_static.py`）。
  - allowlist 検証が両送信先に掛かっていること
  - シム一次コード内の URL リテラルが全て loopback であること
  - `fetch` の呼び出し箇所が allowlist 済み `BELIEF_URL` の1箇所だけ
  - 許可先への POST がリダイレクトを追従しないこと
  - 生ソケット／DNS 系 API への参照がないこと
- `host_network: true` の代償は、アドオン config のコメント、
  影モード設計書、配備承認事項に明記済み。

## 再検討のトリガー

次のいずれかで選択肢1（bridge 複数 listen 化＋access_request
レート制限）を実施判断する。

- Phase 4 で信念を実際の自動動作へ接続するとき
- このアドオンを公開・配布するとき
- bridge 側に別の理由で改修が入るとき（ついでに実施できる）
