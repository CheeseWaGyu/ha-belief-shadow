# Phase 3 影モード — ローカル実装（未配備）

センサーゴーストに強い信念推定（phantom probability応用）の影モード実装。
**HAへは未配備**であり、このディレクトリのコードはローカルで作成・テストしただけである。
配備は下記「承認地点」を経てから行う。

- 設計正本: `../files/phase3-shadow-mode-design.md`
- 接続経路・言語構成の確認: `../files/phase3-varco-consumer-check.md`
- Phase 1a推論: `../phase1a/`（本実装はその資産をコピーして再利用）

## 構成

```text
HA entities（FP2 Presence Sensors 1–11、カタログ登録済みのみ）
  │  read / subscribe / history のみ、actions 0
  ▼
Varco-JIT grant（アドオン専用consumer identity、Mônがパネルで承認）
  ▼
addon/  Belief Shadow (phantom) アドオン
  ├─ app/consumer/shim.mjs   Node consumerシム（@varco/clientをvendor同梱）
  │    購読・history・再接続、信念更新へのEd25519署名とPOST
  ├─ app/belief/             Python推論（Phase 1a資産）＋拡張DB（SQLite）
  │    1分ティック、故障モード付きHMM、シナリオ包絡区間、用途別判断記録
  └─ vendor/                 @varco/client ソース同梱（改変しない。VENDOR.md参照）
  │  署名付き信念更新のみ（127.0.0.1、単方向）
  ▼
companion/custom_components/belief_shadow/
  信念エンティティの公開だけを行う最小integration（サービス登録なし）
  ▼
sensor / binary_sensor（belief_lower / belief_upper / suspect / decision /
health、shadow属性付き）。既存オートメーションには接続しない。
```

### アドオン（`addon/`）

- `config.yaml`: `host_network: true`、`homeassistant_api: false` 明記、
  configマウントなし（`map`指定なし）。永続化は `/data` のみ
  （拡張DBとconsumer秘密鍵）。optionsは `authority_id`（空の間は接続せず
  署名・転送のみ）、`bridge_url`（既定 `ws://127.0.0.1:8787`）、
  `ha_port`（既定8123）、`log_level`。
- `Dockerfile`: マルチステージ。buildステージでesbuildによりシム＋
  vendored `@varco/client` をバンドル（`@varco/client` 自体はレジストリから
  取得しない。`@noble/*` とesbuildのみpinして取得）。最終ステージは
  node:22-alpine＋python3。
- `app/consumer/shim.mjs`: manifestはFP2 Presence Sensors 1–11の
  read/subscriptions/historyのみ、`actions: []`、`camera_snapshots: []`。
  actionsを呼ぶコードを含まない（静的テストで担保）。
  `connectionStrategy: Relay` 固定、`reconnect: true`。
  起動時はまずconnectを試し、失敗した場合のみ `requestAccess` を1回送る
  （承認済み再起動で所有者通知を繰り返さないため）。自動再申請ループなし。
  identity（Ed25519秘密鍵seed）は `/data/consumer_identity.json` に0600で
  生成・保存し、ログに出さない。壊れたidentityファイルは上書きせず
  errorを報告する（鍵変更＝別consumerになりgrantが孤児化するため）。
- `app/belief/`: Phase 1aの `phantom_phase1a.py` と `config.json`
  （`model_version: phase1a-v2`）をコピーして再利用。
  - `db.py`: 拡張DB（SQLite、WAL）。設計書§2.1の9テーブル
    （observations / gaps / model_versions / beliefs / decisions /
    interventions / labels / episodes / health）。全テーブルに
    UPDATE/DELETE拒否トリガ（append-only）。observationsは
    prev_hash/row_hashのハッシュチェーン付き。
    `last_updated_utc` / `last_reported_utc` / `context_id` はNULL許容
    （Varcoの状態ペイロードは `last_changed` のみのため）。
    保持期間削除は未実装（トリガを外す別手続きが必要）。
  - `engine.py`: 観測追記＋センサー別Timeline、1分ティックで
    balcony（センサー4）/ window（センサー9）のObservationを構築
    （Phase 1a `build_observations` と同値であることをテストで固定）、
    ScenarioFilter前進、beliefs/decisions/health追記、信念更新payload生成。
    decisionsは用途別（notify / light_hold / vacuum_gate / ai_context）に
    recommendationを記録する（通知はsuspect条件維持・abstain単独通知なし、
    不在消灯はabstain中保留＋裏付け停止後30分上限、掃除機はabstainで
    起動しない）。切断中ティックは対象状態を `unknown` としてabstainにし、
    absentにしない。episodesは完了時に追記。
  - `guard.py`（0.3.0）: 判定層のdowngrade-onlyガード2種
    （設計: `files/freshness-asymmetric-guard-2026-12-29.md`）。
    鮮度ガードは観測経路の生存確認（シムstatus/heartbeat/観測受信）が
    180秒超途絶えたらdecisive判定（absent/present/suspect）をabstainへ
    落とす。非対称ガードは裏付けゾーン既知ONでabsentを即abstainへ落とす
    （presentは作らない）。公開区間はε=1e-9外向き拡大済み
    （浮動小数の内向き丸めに対する包含マージン）。
    シムは60秒ごとに現在statusをheartbeat再送する（アドオン内部通信
    のみ。grant manifestは0.2.0のまま不変で再承認不要）。
  - `main.py`: Nodeシムを子プロセス起動しJSONLで双方向通信。
    起動時に直近7日の観測を読み戻してリプレイでフィルタを温める
    （過去分のbeliefsは追記しない。欠測はgapsに記録）。
    再接続時に `backfill_request` を出す（historyは10エンティティ上限のため
    シム側で分割）。ティックは毎分0秒境界。
- プロセス間契約:
  - シム→Python: `observation` / `history` / `status`（JSONL）
  - Python→シム: `belief_update`（`payload_json` 文字列）/
    `backfill_request` / `shutdown`
  - シム→integration: `POST http://127.0.0.1:<ha_port>/belief`、
    bodyは `{"payload_json", "signature", "consumer_public_key"}`。
    署名は `payload_json` のUTF-8バイト列そのものに対するEd25519
    （再シリアライズしない。Python/Node間の数値フォーマット差で
    検証が壊れるため）。

### companion integration（`companion/`）

- `custom_components/belief_shadow/`: 信念エンティティ公開のみ。
  サービス登録なし、他エンティティ操作なし、外部通信なし、
  既存オートメーションへの接続コードなし（静的テストで担保）。
- 受け口はHA http view `POST /belief`（`requires_auth = False`）。
  アドオンにHAトークンを渡さない設計のため、認証は127.0.0.1限定＋
  ペアリング公開鍵によるEd25519署名検証。seq単調増加とtick鮮度
  （未来60秒超・120秒より古いtickを拒否）も検証する。
  専用リスナは開けない（入口を二重化しない）。
- エンティティは設計書§3通り13件（ゾーンごとに room下限・上限、
  ghost下限・上限、suspect、decision enum ＋ `sensor.belief_shadow_health`）、
  専用device「Belief Shadow (phantom)」配下。属性に `shadow: true`、
  `model_version`、`interval_kind: scenario_envelope`、`updated_utc` 等。
  区間はシナリオ包絡であり真のcredal境界ではない。
- 鮮度切れ: 最終受理から2分超で全信念エンティティがunavailable
  （最後の値を保持しない）。
- config flow: アドオンconsumer公開鍵＋ `ha_port` を入力し、
  fingerprint（公開鍵SHA-256）確認ステップを挟んでentry作成。
  `ha_port` はアドオンoptionと一致させる pairing metadata。
- `belief_state.py` はHA非依存の純ロジック（Ed25519検証は標準ライブラリのみ、
  RFC 8032ベクタでテスト済み）。

### vendor同梱について

`addon/vendor/` は `~/workspace/varco-jit-work/varco-jit/packages/client`
（version 0.6.4、git短縮hash `a5d40ea`）のソースコピーで、改変しない。
同期手順は `addon/vendor/VENDOR.md`。vendoredライブラリ内には
`callService` 等actions用コードが含まれるが、シムは一切呼ばず、
申請するgrantのactionsも0である。作用経路の不在は
「一次コードに呼び出しが無いこと」と「grantにactionsが無いこと」の
両方で担保する。

## host_networkの代償

Varco bridgeはHAホストの `127.0.0.1:8787` のみでlistenしているため、
通常のアドオンコンテナからは届かない。信念アドオンに
`host_network: true` を付けて直接接続するのが現実解で、
bdzbridgeアドオンに前例がある。

代償として、アドオンはホストのネットワーク名前空間を共有し、
LANやlocalhost上の他サービスへも到達可能になる。
`homeassistant_api` なし・configマウントなしは維持できるが、
「必要なのは `/data` とローカル接続だけ」という権限最小化は
この点だけ緩む。アドオンのコードが自前で監査可能であること、
grantのactionsが0であることと合わせて、承認時に確認する事項である。

補償策として、シムは起動時に送信先allowlistを検証する。許可するのは
bridge `ws://127.0.0.1:<port>` と信念更新
`http://127.0.0.1:<port>/belief` の2つだけで、違反は起動エラー
（fail-closed）。URLリテラルが全てloopbackであること等は静的テストで
固定している。判断の経緯は `docs/security-host-network.md`（リポジトリ）
を参照。bridge側の複数listen化は、Phase 4接続前または公開検討時に
access_requestのレート制限とセットで実施判断する。

## 承認地点（配備時）

設計書§7のステップ2〜4が影モード開始の最小セット。どれか1つでも
承認されなければ影モードは始まらず、既存システムはそのまま動く。

1. **アドオンインストール**: 権限（`/data` のみ、`homeassistant_api` なし、
   configマウントなし、`host_network: true` の代償）、ネットワーク接続先
   （`ws://127.0.0.1:8787` と `127.0.0.1:<ha_port>`）を確認して承認。
   `authority_id` optionの設定もここ。
2. **companion integration配置・有効化**: `custom_components/belief_shadow`
   を配置し、作成されるエンティティ13件、サービス登録なしを確認。
   config flowでアドオンconsumer公開鍵のfingerprintを照合して承認。
3. **grantパネル承認**: アドオン専用Varco consumerの申請を承認パネルで確認。
   対象はFP2 Presence Sensors 1–11、read/subscribe/historyのみ、
   actions 0、camera 0。

その後の別承認（設計書§7ステップ5〜8）: 信念エンティティのカタログ登録、
Phase 3b入力追加（睡眠計測→Hub3 PIR→スマホ在宅、各々grant再申請）、
ラベル付けダイジェスト通知の有効化、Phase 4限定接続（用途ごと）。

## テスト

```sh
cd ~/workspace/goals/phantom-probability/shadow
python3 -m unittest discover -s tests -v
```

2026-12-28実行: **73 tests OK**（約2.6秒）。内訳:

- `test_engine_phase1a.py`: Phase 1aテスト複製11件
  （区間が[0,1]内、unavailableがabsent証拠にならない、未来参照なし等）
- `test_engine_db.py`: append-onlyトリガ（9テーブル全部）、
  ハッシュチェーン検証と改変検出、unavailable継続でabsentにならない、
  Observation構築のPhase 1a同値性、ティック→beliefs/decisions/healthと
  payload契約、再起動読み戻し再現、切断中abstain、episodes記録、
  モックシムとのJSONL往復
- `test_shim_static.py`: シム一次コードにactions系API参照が無いこと、
  manifestのactionsが空であること、config.yamlに `homeassistant_api: true`
  やconfigマウントが無いこと等の静的確認15件
- `test_companion_logic.py`: RFC 8032ベクタ、改竄・誤鍵・seq逆行・
  古い/未来tick・区間不正の拒否、鮮度2分境界、fingerprint、
  エンティティ表が設計書§3と一致すること、サービス登録等の文字列が
  integration内に無いことの静的監査29件
- `test_integration_mock.py`: モック観測→推論→DB→信念更新→
  シム（モックモード、実Ed25519署名）→HTTP POST→companion検証→受理、
  の一連の流れ。署名対象バイト列の同一性、改竄拒否、
  unavailableでabstain（absentにならない）を含む

シムのバンドル再生成（`dist/shim.mjs` は生成済み同梱、Dockerビルドでも再生成）:

```sh
cd addon/app/consumer
npm install   # @noble/* と esbuild（pin済み）
node build.mjs
```

## 未検証事項

- **実機接続は一切未検証**: host_networkアドオンから
  `ws://127.0.0.1:8787` への実接続、grant承認フロー、購読・再接続・
  HA再起動時の復旧の実挙動。配備後の配管検証（設計書§5.1の最初の1週間）で確認する。
- **Dockerイメージビルド未実行**（この環境にdocker無し）。
  buildステージの `npm install` はレジストリ取得を伴う
  （package-lockなし、直接依存は完全pin）。
  ローカルでは既存node_modules流用でesbuildバンドルと `node --check` を確認済み。
- **node:22-alpine上での動作未確認**（ローカルはNode 24で検証。
  global WebSocket/fetch/cryptoはNode 22で利用可能な想定）。
- **HA実機でのintegration動作未検証**（このVMにHAが無いため、
  HA依存ファイルは構文確認のみ）: config flowのUIとfingerprint確認画面、
  view登録と `request.remote` の実値（リバースプロキシ構成時含む）、
  entity_idの確定、鮮度タイマーによるunavailable遷移、
  entry unload/reload時の挙動（viewは登録解除できないためunload中は503）、
  decision enumセンサーの表示。manifestの `documentation` はプレースホルダURL。
- 時計ずれ検知（設計書§6、受信時刻とエンティティ時刻の差）は未実装。
  backfillで過去が埋まってもフィルタは巻き戻さない
  （append-onlyの判断履歴を優先し、将来ティックから反映）。
- 保持期間削除・バックアップ・tombstone削除コマンド（設計書§2.3）は未実装。
  拡張DBバックアップにはconsumer秘密鍵が含まれる点に注意
  （復元＝同一consumerとして継続、漏洩＝grant失効で止める）。
- 7日フルリプレイの所要時間は実データで未計測（最大約1万ティック）。
- 鍵ローテーション用のreconfigureフローは未実装
  （現状はentry削除→再追加。unique_idが安定しているので
  エンティティ同一性は保たれる想定）。
