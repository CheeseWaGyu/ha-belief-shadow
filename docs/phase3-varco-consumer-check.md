# Phase 3影モード — Varco consumer前提の既存コード確認

- 作成: 2026-12-28
- 対象: `phase3-shadow-mode-design.md` §1推奨構成と§8未決事項（最重要: アドオンをVarco-JIT consumerにできるか）
- 方法: コード読解と文書確認のみ。HAへの書き込み、grant申請、オートメーション変更、Notion編集は行っていない。秘密情報の値は読んでいない。
- コード基準: `~/workspace/varco-jit-work/varco-jit/`（以下、相対パスはこのリポジトリ内）

## 0. 結論

**推奨構成はそのまま実装可能。再設計は不要。** ただし実装前に決めるべき調整点が4つある。

1. **consumerは元々汎用**で、Muse専用を前提にした箇所はコード内に無い。アドオンをconsumerにすることは想定内（§1）。
2. **read/subscribe/historyのみ・actions 0のgrantは表現でき、実績もある**（FP2 grant）。購読APIも実在し、再接続時の再購読までクライアントが持つ（§2）。
3. **接続経路が唯一の実質的な論点**。bridgeはHAホストの `127.0.0.1:8787` のみにlistenしているため、通常のアドオンコンテナからは届かない。現実解は信念アドオンに `host_network: true` を付けて `ws://127.0.0.1:8787` へ直接接続すること（bdzbridgeアドオンに前例あり）。Tailscale Service経由はアドオン内から名前解決できない見込みで不適。設計書§1.1の「権限最小化」とhost_networkのトレードオフを明記して承認事項に含める必要がある（§3）。
4. **クライアントはNode/TypeScript製**（`@varco/client` / `@varco/server`）。Phase 1a推論はPythonのため、アドオン内は「Node consumerシム＋Python推論」か「推論もNodeへ移植」のどちらかになる。Pythonでプロトコルを再実装することも可能だが、新規暗号コードの監査負担が増えるため非推奨（§5）。

加えて、状態ペイロードに `last_updated` / `last_reported` / `context_id` が無い（`last_changed` のみ）ため、設計書§2.1の `observations` 列は一部埋まらない。鮮度判定は受信時刻と購読死活で代替する（§2.3）。

## 1. Muse以外のconsumerを登録できるか

**できる。想定内の使い方である。**

- 定義自体が汎用: Consumerは「自身の鍵ペアと自己申告manifestを持ち、bridge経由でscoped accessを要求する外部アプリ／ダッシュボード／スクリプト／サーバ」（`CONTEXT.md:7-8`）。Server Consumer（サーバ側で常駐接続するconsumer）も正式な概念として定義されている（`CONTEXT.md:23-24`）。
- リポジトリ内に "muse" への言及は無い（`custom_components/`、`packages/`、`bridge/src/`、`CONTEXT.md`、`PRD.md` を検索して0件）。Museは多数のconsumerの1つに過ぎない。
- 非Claude consumerの実例が同梱されている: `examples/gazzetta-energy-showcase`（read/subscribe/history、actions空。`examples/gazzetta-energy-showcase/src/config.ts:74-81`）、`examples/consumer-dashboard`（同、`src/main.ts:13-20`）、`packages/server`（`@varco/server`、常駐Server Consumer）。
- identity発行: consumer側でEd25519鍵ペアを生成する。ブラウザ向けは `loadOrCreateIdentity`（`packages/client/src/identity.ts:78`、生成は同30行 `ed25519.utils.randomSecretKey()`）、サーバ向けは秘密鍵から `consumerIdentityFromPrivateKey`（同24行）。Authority側に登録手続きは無く、公開鍵は `access_request` に署名付きで載って届く（`custom_components/varco_jit/authority.py:395-435`、署名検証は400行）。つまり設計書§1.1の「アドオンが初回起動時に鍵生成→manifest申請→Mônがパネル承認」がそのまま既存フローに乗る。承認前は何も読めない（データプレーンは認証済みgrant必須、`authority.py:125-160`）。
- consumer名の制約: manifestの `name` は非空文字列のみ（`custom_components/varco_jit/manifest.py:29`、クライアント側も `packages/client/src/client.ts` の `assertManifest`）。「Belief Shadow (phantom)」のような名前で問題ない。既存の命名慣行（「Muse (FP2)」等）はMuse側connectorの運用であり、コードの制約ではない。
- grantはconsumer公開鍵に束縛されHA内に保存される（`CONTEXT.md:21`）。失効は有効セッションにも効く（`README.md` Core guarantees）。

## 2. read/subscribe/historyのみ・actions 0のgrant

### 2.1 表現可能で、実績がある

- manifestのスコープは `read_entities` / `subscriptions` / `history` / `camera_snapshots` / `actions` が独立した任意リスト（`manifest.py:32-38`）。`actions` を空または省略すればアクション0になる。`call_service` はgrantのactionスコープで毎回検査される（`authority.py:154-155`、`policy.py:79-80` の `action_scopes`）ため、空なら全サービス呼び出しが拒否される。
- 実績: FP2専用grantは read/subscriptions/history 各29、actions 0、camera 0 で承認・読み戻し検証済み（`~/workspace/custom-connectors/custom.varco-jit-fp2/CONNECTOR.md`）。Phase 3aで必要な形（FP2 Presence Sensorsのread/subscribe/historyのみ）はこれと同型。
- 注意: `subscriptions` スコープは `read_entities` を包含する（`policy.py:67-68`、`subscription_entities = subscriptions | read_entities`）。manifestでは両方に同じ一覧を書くのが既存慣行で、承認画面でもそのまま見える。

### 2.2 購読APIは実在する（ポーリング代替は不要）

- クライアントAPI: `subscribeEntities(entityIds, cb)`（`packages/client/src/types.ts:172`）、`queryHistory`（同174行）、`requestAccess`（同167行）。購読開始時に `state_snapshot` が返り、以後は `state_delta` がpushされる（`authority.py:545-556` の `_subscribe`、pushは `relay.py:212-230` の `_on_state_changed` → `_push_state_changed`。AuthorityはHAの `state_changed` イベントを購読している、`relay.py:89`）。
- 再接続: クライアントは `reconnect: true` で再認証後に購読を自動で張り直し、snapshotをコールバックへ再送する（`packages/client/src/client.ts` の `scheduleReconnect`）。Server Consumer用 `ConnectionManager` はこれを常駐前提で包んでいる（`packages/server/src/connection.ts:27-28`、`reconnect: true`＋`connectionStrategy: Relay`）。
- WebRTC注意: クライアントの既定戦略はWebrtcFirst。アドオンでは `connectionStrategy: Relay` を明示すること（Server Consumerはそうしている、`packages/server/src/connection.ts:28`）。コンテナ内でWebRTCを試みる意味は無い。
- 欠落の可能性: セッションが暗号化確立前／遅い場合、outboxで `state_delta` が購読単位にcoalesceされ（エンティティごとに最新のみ）、上限100件で古いものから落ちる（`authority.py:32`、`queue_event` 365行付近）。切断中の遷移は購読では戻らないため、設計書§1.3の「再接続時history backfill＋gap記録」は必須のまま。
- history上限: 1回最大10エンティティ・30日・1エンティティ5000点（`authority.py:42-44`、超過時は切り捨て `authority.py:585-586`。先頭5000点を残すため、長い範囲では新しい側が落ちる）。Phase 3aは11センサーなのでbackfillは2回に分割する。短い欠測区間のbackfillには十分。
- レート制限: データプレーンはconsumer公開鍵ごとに240重み/60秒（`authority.py:104-105`、historyは重み5、同35-39行）。1分刻み推論＋再接続時backfillの規模では問題にならない。`access_request` は同一公開鍵で5秒間隔制限（`authority.py:103,409-416`）があるため、アドオンの再申請ループは設計書§6通り「自動再申請しない」が正しい。

### 2.3 状態ペイロードの不足（設計書への反映事項）

- 購読・読み取りの状態ペイロードは `entity_id` / `state` / `attributes` / `last_changed` のみ（`authority.py:916-929` の `_state_payload`）。`last_updated`、`last_reported`、`context_id` は含まれない。
- historyの点は `t`（last_updated由来）/ `state` / `v`（数値化）のみで属性なし（`authority.py:930-972`）。
- 影響: 設計書§2.1 `observations` の `last_updated_utc` / `last_reported_utc` / `context_id` 列は購読経由では埋まらない。Phase 1aで既知だった「stale検出不可」は影モードでも残る。代替は、受信時刻（received_utc）の記録、購読死活とsnapshot再送の記録、history backfillとの突き合わせ。列は残してNULL許容にし、将来Authority側がペイロードを拡張したら埋める形がよい。`last_changed` は二値在室センサーの遷移時刻としては十分機能する。

## 3. アドオンからbridgeへの接続経路

### 3.1 現在の到達範囲

- bridgeアドオンは `host_network: true` で、既定 `listen_host: "127.0.0.1"`、`port: 8787`（`bridge-addon/config.yaml:18-21`）。LANには露出していない。
- 到達経路は2つだけ: (a) HA Authorityが同一ホストから `ws://127.0.0.1:8787` で接続（`~/workspace/custom-connectors/custom.varco-jit/CONNECTOR.md`。HA Coreはts.net名を解決できないため）、(b) 外部consumer（Muse）がTailscale Service経由で同じ127.0.0.1:8787へ転送される。
- bridge自体の認証: Authority接続はallowlist＋チャレンジ署名（`bridge/src/node.ts:90-96`、`bridge-addon/entrypoint.mjs` のfail-closed起動）。consumer接続は到達できれば開けるが、grant判定と暗号化はAuthority側で行われ、bridgeは平文を見ない（`CONTEXT.md` Bridge定義）。つまり到達範囲がそのまま「access_requestを送れる範囲」になる。

### 3.2 選択肢の評価

| 経路 | 可否 | 評価 |
|---|---|---|
| 信念アドオンに `host_network: true`、`ws://127.0.0.1:8787` 直接接続 | **推奨** | bridge側変更なし、Tailscale不要、Authorityと同じ経路。bdzbridgeアドオンが同じ形の前例（`~/workspace/bdzbridge/addon/config.yaml:19`）。代償はアドオンがホストのネットワーク名前空間を共有し、LANやlocalhost上の他サービスへも到達可能になること。設計書§1.1の「必要なのは `/data` とローカル接続だけ」という最小化主張は、この点だけ緩む。承認画面で見える形にし、§7ステップ2の承認事項に明記する |
| Tailscale Service名（`wss://varco-bridge.…ts.net`）経由 | 不適 | アドオンコンテナ内からts.net（MagicDNS）を解決できる見込みが薄い（HA Coreで解決できないことが既知）。解決できても同一ホストへのhairpinになる。アドオン内にTailscaleを入れるのは認証鍵管理が増え、割に合わない |
| bridgeの `listen_host` をSupervisorネットワーク側（172.30.32.1等）へ変更 | 可能だが波及大 | bridgeは単一アドレスlisten（`bridge/src/node.ts:281`、`bridge-addon/entrypoint.mjs:52-54`）。変更するとAuthorityの接続先（config entryのbridge URL、`custom_components/varco_jit/config_flow.py:13` で変更可能）とTailscale Serviceの転送先の両方を追随させる必要があり、既存consumer全体に影響する。影モードのためだけにやる変更ではない |
| bridgeを複数アドレスlistenに改修 | 将来案 | varco-jit側のコード変更＋再配備が要る。host_networkを避けたい場合の本命だが、影モード開始の前提にはしない |
| companion integration経由の購読中継（設計書§8の代替） | 不要 | consumer登録が想定内と分かったため、入力経路の再設計は要らない。integrationが `hass.bus` を直接購読する形は権限境界を弱めるので、むしろ避ける |

結論: **Tailscale Serviceは必須ではない。host_network＋127.0.0.1直接接続が現実解**で、bridge・Authority・既存consumerへの変更はゼロ。唯一の代償（host_networkによる到達範囲の拡大）は、アドオンのコードが自前で監査可能であること、grantのactionsが0であることと合わせて、承認時にMônへ提示する論点になる。

なお、アドオン→companion integrationの信念更新経路も同じ問題を持つ。integrationはHA Core内（host_network相当）で動くため、アドオンがhost_networkなら `127.0.0.1` 上の任意ポートで待ち受ける／接続する形が素直に成立する。host_networkを採らない場合、この経路の到達性（Supervisor DNSでアドオン名が引けるか等）は実機確認が要る未検証事項になる。

## 4. ペアリングに使える既存部品

- **アドオン↔Authority**: 既存のaccess_request＋pairing code＋パネル承認がそのまま使える（§1）。追加部品は不要。
- **事前承認grant／share link**: Authorityがconsumer鍵ペアを生成してgrantを先に作る `create_preapproved_grant`（`authority.py:203-210`）や、claim用share（同213行以降、`share_links.py`）もある。ただし秘密鍵をAuthority側で生成して受け渡す形は、設計書§1.1の「秘密鍵はアドオンの `/data` のみに置く」原則と相性が悪い。影モードでは通常のaccess_request経路を使うべきで、これらは不要。
- **アドオン↔companion integration**: 使える既存部品は無い。varco-jit内にfingerprint確認UIや鍵交換の部品は存在しない（検索0件）。設計書§1.1の「config flowでfingerprint確認」は新規実装になる。ただしhost_network＋127.0.0.1前提なら脅威モデルは「同一ホスト上の他プロセス」まで縮むため、署名検証は維持しつつ、ペアリングUIは最小（公開鍵fingerprint表示＋承認）で足りる。既存アドオンの前例はbearer token方式（muse-medication等）だが、共有秘密を配る形より公開鍵方式の方が設計書の原則に合う。
- **鍵ローテーション**: consumer鍵を変えると別consumerになり再申請・再承認が必要（grantは公開鍵束縛）。アドオンの `/data` バックアップに秘密鍵が含まれる点は、設計書§2.3のバックアップ方針に明記すべき事項（復元＝同一consumerとして継続できる、漏洩＝grant失効で止める）。

## 5. 実装言語と部品の置き方（設計書に無い論点）

- consumerクライアントはNode/TypeScript（`packages/client`、`packages/server`。Node 22+、`packages/server/README.md`）。npm公開は前提にできない（リポジトリのAGENTS.mdが公開主張を禁じている）ため、bridge-addonがやっているようにソースを同梱（vendor）する形になる（`bridge-addon/src/packages/client/` にコピーが実在）。
- Phase 1a推論はPython標準ライブラリのみ。アドオンの構成候補:
  - **A. Nodeシム＋Python推論（推奨）**: Nodeプロセスが `@varco/client` で購読・history・再接続を担い、観測をローカル（Unix socket／標準入出力／127.0.0.1）でPython推論へ渡す。推論コードはPhase 1a資産をそのまま使える。プロセスが2つになるが、境界は観測JSONの受け渡しだけに絞れる。
  - **B. 推論もNodeへ移植**: プロセスは1つになるが、backtest済みPython実装との同値性検証が要る。
  - **C. PythonでVarcoプロトコル再実装**: プロトコルはEd25519署名＋P-256 ECDH＋HKDF＋AES-GCM（`packages/client/src/transport-noble.ts`、`custom_components/varco_jit/crypto.py` が参照実装）。実装可能だが新規暗号コードの監査負担が増えるため非推奨。
- `@varco/server` のHTTP Routes/Handlersは影モードには不要。使うのは `ConnectionManager` 相当の常駐接続管理（再接続・Relay戦略固定）までで、HTTPサーバは立てない。

## 6. 結論と設計書への反映事項

推奨構成（アドオン専用consumer＋companion integration出力）は、既存コードの想定内でそのまま実装できる。§8の最重要未決事項は「想定内」で解消。反映すべき調整は次の通り。

1. §1.1/§7ステップ2: 信念アドオンは `host_network: true` を前提とし、到達範囲が広がる代償を承認事項として明記する。`homeassistant_api` なし・configマウントなしは維持できる。
2. §1.3/§2.1: 状態ペイロードは `last_changed` のみ。`last_updated` / `last_reported` / `context_id` 列はNULL許容とし、鮮度は受信時刻と購読死活で判定する。history backfillは10エンティティ上限のため分割する（Phase 3aは2回）。
3. §1.1: アドオン内構成はNode consumerシム＋Python推論（案A）を既定とし、`connectionStrategy: Relay` 固定、HTTPサーバなしを明記する。
4. §2.3: 拡張DBバックアップにconsumer秘密鍵が含まれること、鍵変更＝再申請であることを明記する。
5. §8: 「consumer登録が想定内か」「bridge接続経路」は解消済みに更新できる。残る未決はペアリングUI詳細（新規実装だが小さい）、シナリオ校正、命名、保持期間、TLA+、未証明分。

未検証事項（実機でしか分からないもの）: host_networkアドオンから `ws://127.0.0.1:8787` への実接続、アドオン↔integration間の127.0.0.1ポート運用、HA再起動時の購読復旧の実挙動。これらは影モード配管検証（設計書§5.1の最初の1週間）で確認する範囲であり、設計変更を要する見込みは低い。
