# 影モード配備チェックリスト

前提: 承認3点（アドオンインストール／companion integration配置・有効化／
grantパネル承認）をこの順で進める。どれかで止めても既存システムは
そのまま動く。信念エンティティは既存オートメーションに接続しない。

## 0. 配置ファイル

- アドオン: `shadow/addon/` の中身を HA の `/addons/belief_shadow/` へ
  （`config.yaml` が直下に来る形）。Samba / SSH / Studio Code Server 等。
- companion: リポジトリ直下の `custom_components/belief_shadow/` を
  Marketplace/HACS のカスタムリポジトリとしてインストールする
  （手動配置なら HA の `/config/custom_components/belief_shadow/` へ）。
  正本は `shadow/companion/custom_components/belief_shadow/` で、
  リポジトリ直下はそのコピー。変更時は両方を同期する。

## 1. アドオンインストール

1. 設定 → アドオン → アドオンストア → 右上メニュー「更新を確認」で
   ローカルアドオンを再読み込みし、「Belief Shadow (phantom)」を開く。
2. 権限表示を確認する: `host_network` あり（理由と代償は
   `docs/security-host-network.md`）、HA API なし、config マウントなし。
3. インストールする（Docker ビルドが走る。初回は数分かかることがある）。
4. 設定タブで options を入れる。
   - `authority_id`: Varco Authority ID（既存 consumer と同じ値）
   - `bridge_url`: `ws://127.0.0.1:8787`（既定のまま）
   - `ha_port`: `8123`（既定のまま。HA の HTTP ポートが違う場合のみ変更）
   - `log_level`: `info`
5. 起動し、ログで次を確認する。
   - `belief: consumer public key for companion pairing: ...`
   - `belief: consumer key fingerprint: ...`
   - 接続状態が `awaiting_approval` になること（grant 未承認のため正常）

公開鍵は秘密ではないので、ログからコピーしてよい。秘密鍵は
アドオンの `/data` のみにあり、どこにも貼らない。

## 2. grantパネル承認

1. Varco 承認パネルを開く。「Belief Shadow (phantom)」の申請が見えるはず。
2. 内容を確認する。
   - 対象: FP2 Presence Sensors 1–11 のみ
   - read / subscribe / history のみ、actions 0、camera 0
   - 制限（時間帯・在宅条件）なし
3. 承認する。アドオンログで接続状態が `connected` に変わることを確認。

申請が見えない場合は、アドオンの `authority_id` 設定とログの
エラー（allowlist 違反は起動エラーになる）を確認する。

## 3. companion integration配置・有効化

1. Marketplace/HACS でインストール（または手動配置）後、HA を再起動する
   （custom component の初回読み込みのため）。
2. 設定 → デバイスとサービス → 統合を追加 → 「Belief Shadow」を選ぶ。
3. アドオンログの公開鍵を貼り、`ha_port` はアドオン設定と同値にする。
4. fingerprint 確認画面で、アドオンログの fingerprint と一致するか
   照合して確定する。
5. エンティティ13件（room/ghost 下限・上限、suspect、decision、
   health 等）が作成され、数分以内に値が入ることを確認する。
   鮮度切れ2分超で unavailable になるのが正常な fail-closed 挙動。

## 4. 配管検証（最初の1週間）

- アドオン再起動・HA 再起動後に購読が復旧し、信念エンティティが
  unavailable から戻ること。
- 欠測区間が拡張 DB の gaps に記録されること（後で確認可能）。
- 既存オートメーションから信念エンティティへの参照が0件であること
  （影モード監査。Muse が週次で確認する）。

## 止め方（いつでも）

次のどれかで影モードは止まり、生活側には影響しない。

- アドオンを停止する
- companion integration を無効化する
- Varco パネルで grant を失効させる
