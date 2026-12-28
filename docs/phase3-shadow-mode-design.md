# Phase 3 影モード設計 — 信念推定アドオン（HAへ作用しない）

- 作成: 2026-12-28
- 状態: 設計のみ。HAへの書き込み、grant申請、オートメーション変更、Notion編集、FP2 grant外履歴の取得は行っていない。
- 前提: Mônは2026-12-28、次の段取りを「あなたがやりやすい方で」と委ねた。Museは承認なしで進められる影モード設計を先行し、Phase 1b入力（睡眠計測・Hub3 PIR・スマホ在宅、FP2 grant外）の利用は設計内の別承認地点として分離する。
- 参照: `design-philosophy-2026-12-27.md`（設計正本）、`phase1-offline-prototype.md`、`phase1a-backtest-2026-12-27.md`、`phase1a-abstain-analysis-2026-12-27.md`、`../lean/README.md`（Phase 2形式化）。
- 触って分かる形: `~/workspace/marimo-smart-home/phase3_shadow_mode_design.py`（marimoノートブック正本）。

## 0. 結論（推奨構成）

**入力と出力を分離する。**

```text
HA entities（カタログ登録済みのみ）
  │  読み取り・購読・履歴のみ、アクションなし
  ▼
Varco-JIT grant（アドオン専用consumer identity、Mônがパネルで承認）
  ▼
アドオン: 推論エンジン＋拡張DB（append-only）
  │  署名付き信念更新のみ（ローカル、単方向）
  ▼
companion integration: 信念エンティティの公開だけを行う最小コード
  ▼
sensor / binary_sensor（belief_lower / belief_upper / suspect 等、shadow属性付き）
  ✕ 既存オートメーションには接続しない（影モードの間）
```

- 入力は、アドオン自身をVarco-JITの新しいconsumerとして登録し、専用Ed25519 identityと専用grant（対象エンティティのread/subscribe/historyのみ、actions 0）で受ける。既存のgrant境界と承認画面をそのまま再利用でき、HAトークンも `/config` 権限もアドオンに渡らない。
- 出力は、信念エンティティを公開するだけの薄いcompanion integrationが担う。推論はCoreの外（アドオン）で行い、integrationはサービス登録もオートメーションロジックも持たない。
- 影モードの保証は「接続しない」だけでなく、**作用経路が存在しない**ことで担保する。アドオンのgrantにアクションが無く、integrationにサービスが無く、信念エンティティを参照するオートメーションが無いことを、配備前後に監査する。

## 1. 全体構成と代替案

### 1.1 推奨構成の境界

| 部品 | 置き場所 | できること | できないこと |
|---|---|---|---|
| Varco-JIT Authority | HA Core内（既存） | grant範囲の強制、承認画面 | — |
| アドオン（推論＋拡張DB） | Supervisor管理コンテナ | grant範囲の購読・履歴読み、推論、拡張DB書き込み、署名付き信念更新の送信 | HAサービス呼び出し（grantにactionsなし）、`/config` 読み取り、外部ネットワーク送信 |
| companion integration | HA Core内（custom_components） | 信念エンティティの作成・状態更新、鮮度切れでunavailable化 | サービス登録、他エンティティの操作、推論 |
| Muse | 外部 | 既存grantで信念エンティティを読む（カタログ登録後） | 影モード判断への直接介入 |

認証と購読範囲:

- アドオンは初回起動時に自身のEd25519鍵ペアを生成し、秘密鍵はアドオンのprivate領域（`/data`、0600）にのみ置く。公開鍵とmanifest（対象entity_id一覧、read/subscribe/historyのみ）をVarco-JITへ申請し、**Mônが承認パネルで対象一覧を見て承認**するまで何も読めない。
- 購読範囲はmanifestに列挙したエンティティだけ。エンティティ追加はmanifest変更＝再申請・再承認になる。カタログ未登録エンティティはmanifestに入れない。
- アドオン→integrationの信念更新は、ペアリング時に交換した公開鍵で署名検証する。ペアリングはHA側config flowでMônがfingerprintを確認して承認する形とし、共有秘密をチャットや設定ファイルに書かない。
- アドオンのSupervisor権限は最小化する。`homeassistant_api` は付けない（付けるとHA API全体へのトークンが渡る）。`homeassistant_config` マウントも付けない。必要なのは自前の `/data` と、Varco bridge／integrationへのローカル接続だけである。
- integration側は、コード量を小さく保ち、監査可能にする。Core内で動く以上、原理的には `hass` 全体へ触れる位置にあるため、「触れない」ではなく「触るコードが無い」ことをレビューとテストで担保する。サービス登録なし、イベント購読は自エンティティの鮮度監視のみ、外部通信なし。

### 1.2 代替案との比較

| 案 | 入力 | 出力 | 長所 | 短所 | 判断 |
|---|---|---|---|---|---|
| A. 推奨: Varco consumer＋companion出力 | 専用grant購読 | integrationのエンティティ | grant境界を再利用、承認画面で範囲が見える、作用経路なし | Varco consumerがMuse以外の主体になる点は新規（要確認、§8） | **採用** |
| B. アドオン単体＋HA WebSocket API | 長期トークン購読 | RESTで状態投稿 | 部品が少ない | トークンの権限がエンティティ単位で絞れず、サービス呼び出しも可能な鍵を渡すことになる。grant境界の迂回 | 不採用 |
| C. MQTT入出力 | HA→MQTT転送オートメーション等 | MQTT discovery | integration不要 | 入力側に転送用オートメーションが要り、それ自体が作用経路になる。discoveryエンティティは通常エンティティと区別が付きにくい | 出力のみの代替として保留 |
| D. companion integration単体（推論もCore内） | `hass.bus` 直接購読 | 同左 | 部品最小、遅延最小 | 推論コードとDBがCore内に入り、障害がHA本体に波及。権限境界も消える | 不採用 |
| E. recorder DBポーリング | DB読み取り専用 | — | 購読不要 | スキーマ依存、保持期間、WALへの配慮、遅延。設計正本でbackfill・監査専用と決定済み | ライブ入力には不採用 |

案Cの出力（MQTT discovery）は、companion integrationの導入が重い場合の代替として残す。ただし影モードの「接続されていないこと」の監査は、専用deviceとして登録されるintegration方式の方が明確である。

### 1.3 データフローと時刻

- 購読イベントは受信即時に拡張DBへ生観測として追記し、推論は1分刻みのティックで回す（Phase 1aと同じ粒度）。イベント駆動で即時判断はしない。影モードでは遅延は問題にならず、再現性が優先する。
- 欠測・再接続時は、grantのhistoryで欠けた区間をbackfillし、欠測区間そのものも記録する。backfillで埋まらなかった区間は `unknown` として残し、offに変換しない。
- 時刻はUTCで保存し、表示・集計でAsia/Tokyoへ変換する。受信時刻とエンティティ側時刻（last_changed／last_updated／last_reported）を分けて持つ。

## 2. 拡張DBスキーマ

SQLite（WAL）をアドオンの `/data` に置く。原則はappend-onlyで、訂正は新しい行の追加で行い、過去行を書き換えない。

### 2.1 テーブル案

| テーブル | 主な列 | 備考 |
|---|---|---|
| `observations` | id、entity_id、state、attributes_json（必要な分のみ）、last_changed_utc、last_updated_utc、last_reported_utc、received_utc、source（subscribe/history/backfill）、context_id、row_hash、prev_hash | 生観測のコピー。recorderへの外部キーは持たない |
| `gaps` | id、entity_id（または全体）、start_utc、end_utc、reason（disconnect/unavailable/restart/backfill_failed）、recovered（0/1） | 欠測を第一級の記録にする |
| `model_versions` | version、config_json、config_hash、code_version、created_utc、note | パラメータ・シナリオ集合・閾値の版管理 |
| `beliefs` | id、tick_utc、target（zone等）、room_L、room_U、target_L、target_U、ghost_L、ghost_U、misattribution_L、misattribution_U、fault_probs_json、decision、reason、model_version、input_watermark（使った観測の最大id） | 1分刻み。区間はシナリオ包絡であり真のcredal境界ではない旨を列名・文書で明示 |
| `decisions` | id、tick_utc、use_case（notify/light_hold/vacuum_gate/ai_context）、recommendation、thresholds_json、belief_id | 用途別判断を分けて記録。影モードでは実行されない |
| `interventions` | id、tick_utc、actor（automation/user/claude/none）、action、target、belief_id（nullable）、result | 実際に起きたHA側の動作。影モードでは既存オートメーションの動作を観測として記録する |
| `labels` | id、start_utc、end_utc、target、label（ghost/present/absent/misattribution/unknown）、source（mon/weak_corroboration/posthoc）、confidence、note、created_utc | 弱ラベルと確定ラベルを区別。後からの訂正は新規行 |
| `episodes` | id、kind（suspect/abstain_long/unavailable）、target、start_utc、end_utc、peak_ghost_L、label_id（nullable） | 評価とラベル付けの単位 |
| `health` | id、tick_utc、subscription_state、last_event_utc、db_size、model_version、addon_version | 鮮度・死活の監査 |

### 2.2 append-onlyと再現性

- アプリケーション層でUPDATE／DELETEを使わず、SQLiteトリガで `observations`／`beliefs`／`labels` への更新・削除を拒否する（保持期間切れの削除ジョブだけが例外で、その実行も記録する）。
- `observations` は行ハッシュのチェーン（prev_hash）を持ち、欠落・改変を検出できるようにする。家庭内データの完全性というより、再推論時の入力同一性確認が目的である。
- 再推論は、`model_versions` の新版＋同じ観測範囲で `beliefs` を新規追加する。過去の判断は当時のモデル版とinput_watermarkで再現できる。同じ入力・同じ設定で同じ出力になることをテストで担保する（Phase 1aで実績あり）。
- スキーマ移行は追加のみ（列追加・テーブル追加）とし、移行前スナップショットを取る。

### 2.3 保持期間・削除・バックアップ（案）

- 容量見積もり: 信念は2ゾーン×1440行/日で年約105万行、生観測は遷移ベースで年数十万行程度。SQLiteで数百MB以内に収まる見込み。
- 保持: 生観測と1分刻み信念は2年、エピソード・ラベル・日次集計は無期限。保持切れ削除は月次ジョブで、削除範囲を記録する。
- バックアップ: アドオンの `/data` をHAバックアップ対象に含める。加えて週次でSQLite backup APIによるスナップショットを取り、世代を4つ残す。復元手順を影モード開始前に一度試す。
- 削除: Mônの指示で対象期間・対象エンティティを削除できるコマンドを用意し、削除した事実（範囲・時刻）だけをtombstoneとして残す。家庭内の在室履歴であるため、外部送信は一切しない。

## 3. 信念エンティティ公開と影モードの保証

公開するエンティティ（対象ゾーンごと、専用device「Belief Shadow (phantom)」配下）:

| エンティティ | 型 | 内容 |
|---|---|---|
| `sensor.belief_<zone>_room_lower` / `_upper` | sensor（0–1） | 部屋在室の信念区間 |
| `sensor.belief_<zone>_ghost_lower` / `_upper` | sensor（0–1） | ghost故障モードの区間 |
| `binary_sensor.belief_<zone>_suspect` | binary_sensor | suspect判断（影モードでは通知に接続しない） |
| `sensor.belief_<zone>_decision` | sensor（enum） | present/absent/suspect/abstain |
| `sensor.belief_shadow_health` | sensor | 購読状態、最終更新、モデル版 |

属性として `shadow: true`、`model_version`、`interval_kind: scenario_envelope`、`updated_utc` を付ける。区間がシナリオ包絡であり真のcredal境界ではないことを、エンティティ属性でも明示する。

影モードの保証:

1. **作用経路の不在**: アドオングラントのactionsは0、integrationはサービスを登録しない。信念がどう出ても、HA側で何も起きない。
2. **接続監査**: 配備前と影モード期間中週次で、オートメーション・スクリプト定義を検索し、信念エンティティへの参照が0件であることを確認して記録する。参照が見つかれば影モード違反として報告する。
3. **鮮度切れはunavailable**: 信念更新が2分途絶えたら、最後の値を保持せずエンティティをunavailableにする。古い信念が「現在の判断」に見える事故を防ぐ。
4. **停止手段の多重化**: アドオン停止、integration無効化、grant失効のどれでも影モードは止まる。止まっても既存オートメーションには影響しない。
5. **命名の分離**: エンティティ名とdevice名にshadowを含め、通常のセンサーと取り違えない。

## 4. 入力の段階（Phase 3a → 1b/3b）

abstain内訳分析（通常日2026-12-20〜26、abstain約11%、両ゾーン重なりJaccard 0.87）に基づく段階設計。各段階の入力追加は別承認である。

### Phase 3a: FP2 grant範囲内のみ

- 入力: FP2 Presence Sensors 1–11（対象Balcony/Window、裏付け7ゾーン、Mechanicsは記録のみ、部屋全体は証拠に使わない）。
- 解消されるもの: なし（Phase 1aの再現をライブで回す段階）。期待されるabstainは通常日で約11%、suspectはBalcony 0分／Window 10分（7日）程度。
- 目的: 配管（購読→拡張DB→信念エンティティ）の検証、欠測・再接続・HA再起動への耐性、ラベル蓄積の開始。

### Phase 3b-1: 睡眠計測スイッチ追加（承認地点）

- 解消・ラベル付けの対象: 夜間22〜05時のabstain約24%（Balcony 272分／7日）と、Window早朝の裏付けなしON前段58分。睡眠中は静止在室を前提にでき、present→present型の谷を保留から外せる可能性がある。
- 既存ゴースト監視の条件（睡眠計測中でないこと）の完全再現にも必要。
- 注意: 24%は「ラベル付け可能になる上限」で、全て消えるわけではない。解消割合は影モード実測で決める。

### Phase 3b-2: Hub3 PIR追加（承認地点）

- 解消対象: 対象OFF・裏付けなし（Eクラス、abstainの74〜79%）のうち、移動を伴う在室。FP2と独立な移動証拠になる。
- 限界: 静止在室ではPIRもOFFになり得る。Eクラス全体が解消対象というのは上限であり、実際に解消できる割合は未知。

### Phase 3b-3: スマホ在宅追加（承認地点）

- 解消対象: Eクラスの中で「外出」と「在宅静止」の分離。不在消灯・掃除機ゲートの保留コスト評価に最も効く。
- 限界: 在宅＝寝室在室ではない。部屋在室の代替にはせず、事前確率の調整材料として使う。

各段階で、入力追加前後のabstain率・suspectエピソード・区間幅を同じ指標で比較し、「追加した入力が何を解消したか」を数値で残す。入力追加と閾値変更を同時に行わない（効果の帰属が分からなくなるため）。

## 5. 評価計画

### 5.1 期間と接続

- 影モード期間は最低4週間。うち最初の1週間は配管検証（欠測・再起動・鮮度）として評価から分けてもよい。
- 週次快適信頼性測定に、影モード指標を別枠で併記する。既存指標の定義は変えない（比較可能性のため）。
- 影モード判断と既存ゴースト監視の通知を突き合わせ、suspect到達時刻の差、通知に相当するエピソード数、abstain開始時刻を記録する。

### 5.2 指標

- カバレッジ: 判断が出ていた分の割合、欠測・unavailableの割合と原因別内訳。欠測を正常として数えない。
- abstain率と内訳（E／D／Bクラス相当）、エピソード数・中央値・最大。Phase 1a通常日（約11%、1日約10エピソード、中央値10〜13分）との比較。
- suspectエピソード数と、各エピソードへのラベル（確定／弱／未ラベル）。
- 区間幅の分布と、ラベル付き区間での被覆（真値が区間に入るか）。
- unavailable中にabsentと判断した回数（目標0、不変条件）。
- 用途別判断の記録: 通知相当、不在消灯保留相当、掃除機ゲート相当で、それぞれ「影モードが止めていた／通していた」回数と、その後の弱ラベルとの整合。

### 5.3 ラベル付け（Môn負担を増やさない形）

- 既定では通知しない。suspectエピソードと長時間abstainエピソードを週次ダイジェストに最大3件までまとめ、Mônが気が向いたときに「ゴーストだった／人がいた／分からない」を選べる形にする。回答が無ければ未ラベルのまま残す。
- 弱ラベルは自動で付ける（裏付け再開、他ゾーン活動、睡眠計測との整合など）。弱ラベルと確定ラベルはDB上で区別し、評価では混ぜない。
- ラベル付け通知を有効化すること自体を承認地点に置く（通知負担が発生するため）。

### 5.4 Phase 4限定接続へ進む判定基準（案）

用途ごとに個別判定し、一括では進めない。最初の候補は「不在消灯の保留」（fail-safe側で、失敗しても消灯が遅れるだけ）とする。

共通ゲート:

- 影モード4週間以上、カバレッジ95%以上、unavailable中のabsent誤判定0回。
- 接続監査で影モード違反（信念エンティティ参照）0件、停止手段の実地確認済み。
- 再推論の再現性テスト合格、DBバックアップ復元を一度実施済み。

用途別ゲート（例: 不在消灯の保留）:

- 影モードで「保留していたら消灯が遅れた」時間の中央値と上限が、裏付け停止後30分の保留上限内に収まる。
- 保留中に裏付けが再開した割合（＝保留が正しかった弱ラベル）が、保留しなかった場合の誤消灯相当を上回る。
- suspectエピソードに未ラベルのまま残る割合が半数未満（判断材料が揃っていること）。

通知の置き換えや掃除機ゲートへの接続は、確定ゴースト事例が増え、suspect精度を事例単位で語れるようになってから別途判定する。標本が小さい間は統計的主張をしない。

## 6. 故障時の振る舞い

| 故障 | 検知 | 振る舞い | 生活への影響 |
|---|---|---|---|
| アドオン停止・クラッシュ | 信念更新の途絶、health鮮度 | 信念エンティティは2分でunavailable。拡張DBは最後の追記まで保持 | なし（影モード） |
| 購読断（bridge／ネットワーク） | 購読状態、最終イベント時刻 | 再接続＋history backfill。埋まらない区間はgapとして記録しunknown扱い | なし |
| HA再起動 | 購読再確立、エンティティunavailable区間 | 再起動区間をgapとして記録。信念は事前側へ戻し区間を広げる | なし |
| 拡張DB破損 | 起動時integrity check、ハッシュチェーン検証 | 書き込みを止めて読み取り専用で保全し、スナップショットから復元。復元できない区間は欠測として明示 | なし |
| 時計ずれ | 受信時刻とエンティティ時刻の差の監視 | ずれが閾値（例: 60秒）を超えたら、その区間の信念をabstain固定にし記録 | なし |
| grant失効・拒否 | 認証エラー | 購読を止め、再申請は自動で行わない。Mônへの報告のみ | なし |
| integration側の例外 | HAログ、エンティティunavailable | 信念公開だけが止まる。アドオン側の記録は継続 | なし |

共通原則: 影モードの故障は「判断が出ない」方向に倒し、「間違った判断が出る」方向に倒さない。鮮度が悪い信念はunavailable／abstainとして見せる。

## 7. 実装ステップと承認地点

| # | ステップ | Mônの承認 | 承認画面で見えるべきもの |
|---|---|---|---|
| 1 | アドオン＋integrationのコード作成（ローカル、未配備） | 不要（設計の範囲） | — |
| 2 | アドオンをHAへインストール | **要** | アドオンの権限（`/data` のみ、`homeassistant_api` なし、configマウントなし）、ネットワーク接続先 |
| 3 | companion integrationをcustom_componentsへ配置し有効化 | **要** | 作成されるエンティティ一覧、サービス登録なし、ペアリングfingerprint |
| 4 | アドオン専用Varco consumerのgrant申請 | **要**（パネル承認） | 対象entity_id一覧、read/subscribe/historyのみ、actions 0、制限なし |
| 5 | 信念エンティティのカタログ登録（Museが読む場合） | **要**（カタログ登録はMôn判断） | エンティティと説明文（shadow、シナリオ包絡である旨） |
| 6 | Phase 3b入力追加（睡眠→PIR→スマホ、各々） | **各々要**（grant再申請） | 追加entity_idと目的、その段階で解消が見込まれるabstainの範囲 |
| 7 | ラベル付けダイジェスト通知の有効化 | **要** | 通知頻度（週次最大3件）、送り先 |
| 8 | Phase 4限定接続（用途ごと） | **用途ごとに要** | 接続先オートメーション、保留上限、失敗時の戻し方 |

ステップ2〜4は影モード開始の最小セットである。どれか1つでも承認されなければ影モードは始まらず、既存システムはそのまま動く。

## 8. 未決事項

- ~~Varco-JITのconsumerとして、Muse以外の主体（アドオン）を登録する形が既存設計の想定内か。~~ 解決済み（2026-12-28、`phase3-varco-consumer-check.md`）: consumerは元々汎用で想定内、再設計不要。actions 0のread/subscribe/history grantも表現可能で実績あり。
- ~~アドオンからVarco bridgeへの接続経路~~ 解決済み（同上）: bridgeは127.0.0.1のみlistenのため、信念アドオンに `host_network: true` を付けて直接接続するのが現実解（bdzbridgeに前例）。到達範囲が広がる代償は承認事項として明記する。状態ペイロードは `last_changed` のみで、鮮度は受信時刻と購読死活で代替する。アドオン内構成はNode consumerシム＋Python推論を既定とする。
- companion integrationとアドオンのペアリング方式の詳細（鍵交換、fingerprint確認UI、鍵ローテーション）。
- シナリオ集合とパラメータ幅の校正方法。影モードのラベル蓄積でどう更新し、版管理するか。
- 信念エンティティの命名とカタログ説明文の最終形。
- 拡張DBの保持期間（2年案）とバックアップ先の最終決定。
- TLA+による影モード相互作用（購読断・再起動・鮮度切れ）のモデル化を、配備前に行うか並行するか。
- 区間HMM前向き計算の包含性とcredal極値の頂点達成（Phase 2未証明分）を、どの段階で証明しに行くか。

## 9. 参照

- 設計正本: `design-philosophy-2026-12-27.md`
- Phase 1設計・backtest・abstain分析: `phase1-offline-prototype.md`、`phase1a-backtest-2026-12-27.md`、`phase1a-abstain-analysis-2026-12-27.md`
- Lean形式化: `../lean/README.md`（48定理、sorryなし。包絡は列挙シナリオのみを囲む）
- 触って分かる形: `~/workspace/marimo-smart-home/phase3_shadow_mode_design.py`
