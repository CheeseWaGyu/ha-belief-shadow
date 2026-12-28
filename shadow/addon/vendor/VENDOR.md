# Vendored @varco/client

このディレクトリは、Varco consumerクライアントのソース同梱（vendor）である。
npmレジストリからの取得を前提にしない（公開有無を主張しない）。bridge-addonが
`bridge-addon/src/packages/client/` にソースを同梱している既存慣行に倣う。

## 由来

- リポジトリ（ローカル）: `~/workspace/varco-jit-work/varco-jit/`
- コピー元: `packages/client/src/*.ts` と `packages/client/package.json`
  （`test/` は除く）
- コピー先: `vendor/packages/client/src/` と `vendor/packages/client/package.json`
- version: `0.6.4`（`packages/client/package.json` の `version`）
- git短縮hash: `a5d40ea`（コピー時点のHEAD。作業ツリーに未コミット変更が
  あったため、厳密には「a5d40ea時点の作業ツリー」からのコピーである。
  `packages/client/` 配下自体に未コミット変更は無かった）
- コピー日: 2026-12-28

## 方針

- **改変しない。** vendoredソースへの手編集は禁止。修正が必要な場合は
  コピー元リポジトリ側で直し、下記手順で再同期する。
- シム（`app/consumer/shim.mjs`）はこのライブラリのうち
  `createVarcoClient` / `consumerIdentityFromPrivateKey` /
  `VarcoConnectionStrategy` だけを使う。
- vendoredライブラリ内には、actions用のコード（サービス呼び出し、
  カメラスナップショット、share claim等）が含まれる。これはライブラリ
  全体を無改変で同梱するためであり、**シムはそれらを一切呼ばない**。
  加えて、申請するgrantのmanifestでも `actions: []` /
  `camera_snapshots: []` としており、Authority側でも全サービス呼び出しが
  拒否される。影モードの「作用経路が存在しない」保証は、シム一次コードの
  静的テスト（`../../tests/test_shim_static.py`）とgrantのactions 0の
  両方で担保する。バンドル済み `dist/shim.mjs` にはvendoredコードが
  含まれるため、文字列検索の対象はシム一次コードに限ること。

## 同期手順

1. コピー元で `packages/client` の変更を確認し、versionとgit短縮hashを控える。
2. `packages/client/src/*.ts` と `packages/client/package.json` を
   `vendor/packages/client/` へ上書きコピーする（`test/` はコピーしない）。
3. このファイルのversion・hash・コピー日を更新する。
4. `app/consumer/package.json` の `@noble/*` pinが、コピーした
   `package.json` のdependenciesと一致するか確認する（ずれたら合わせる）。
5. ローカルでバンドル（`app/consumer` で `node build.mjs`）と
   `node --check dist/shim.mjs`、静的テストを通す。
