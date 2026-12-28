# /// script
# requires-python = ">=3.11"
# dependencies = [
#     "marimo>=0.26",
#     "altair>=6",
# ]
# ///

import marimo

__generated_with = "0.26.1"
app = marimo.App(width="medium")


@app.cell
def _():
    import altair as alt
    import marimo as mo

    return alt, mo


@app.cell
def _(mo):
    mo.md(
        r"""
        # Phase 3 影モード設計 — 触って分かる要点

        **問い**: 信念推定をHAに載せるとき、どうすれば「生活に一切作用せず、
        それでも判断の質を測れる」形になるのか。入力を段階的に足すと、
        保留（abstain）はどれくらい解消する見通しか。

        **つまるところ**: 入力と出力を分離する。入力はアドオン専用の
        Varco-JIT grant（読み取り・購読・履歴のみ、アクションなし）、
        推論と拡張DBはアドオン、出力は信念エンティティを公開するだけの
        薄いcompanion integration。影モードの保証は「接続しない」ではなく
        **作用経路が存在しない**こと。

        数値はPhase 1a abstain内訳分析（通常日2026-12-20〜26）から埋め込んだ。
        HAへの接続・書き込みは一切しない。設計書正本は
        `workspace/goals/phantom-probability/files/phase3-shadow-mode-design.md`。
        """
    )
    return


@app.cell
def _(mo):
    mo.md(
        """
        ## データフローと承認ゲート

        | 段 | 部品 | できること | できないこと | 承認 |
        |---|---|---|---|---|
        | 入力 | Varco-JIT grant（アドオン専用identity） | カタログ登録済みエンティティの読み取り・購読・履歴 | サービス呼び出し（actions 0） | パネルで対象一覧を見て承認 |
        | 推論 | アドオン（推論＋拡張DB） | 信念区間・故障モード・判断の記録 | `/config` 読み取り、HA API、外部送信 | インストール時に権限を確認 |
        | 出力 | companion integration | 信念エンティティの公開、鮮度切れでunavailable | サービス登録、他エンティティ操作 | 配置・有効化とペアリング確認 |
        | 接続 | 既存オートメーション | （影モードでは参照しない） | — | Phase 4で用途ごとに別承認 |

        停止手段は3重: アドオン停止／integration無効化／grant失効。
        どれでも影モードだけが止まり、既存オートメーションには影響しない。
        信念更新が2分途絶えたら、最後の値を保持せずunavailableにする。
        """
    )
    return


@app.cell
def _(mo):
    mo.md(
        """
        ## abstain約11%の正体（通常日、Balcony）

        保留の主成分はゴースト判定ではなく、**部屋在室の遷移帯**
        （裏付けが止まってから不在と確定するまで、中央値28分）。
        入力を足して解消できるのは、この帯の一部である。
        """
    )
    return


@app.cell
def _(alt, mo):
    # Phase 1a abstain内訳分析 §1.2 の排他分類（Balcony、7日間）
    _classes = [
        {"class": "E: 対象OFF・裏付けなし", "minutes": 876, "note": "退室か、他所で静止か"},
        {"class": "D: 対象OFF・裏付けあり", "minutes": 233, "note": "在室の立ち上がり／裏付けの谷"},
        {"class": "C: 対象ON・裏付けあり等", "minutes": 5, "note": "—"},
        {"class": "B: 対象ON・裏付けなし10分以上", "minutes": 0, "note": "Balconyでは0分（Windowは58分）"},
    ]
    _chart = (
        alt.Chart(alt.Data(values=_classes))
        .mark_bar()
        .encode(
            x=alt.X("minutes:Q", title="abstain分数（7日間、合計1114分）"),
            y=alt.Y("class:N", title=None, sort="-x"),
            color=alt.Color("class:N", legend=None),
            tooltip=[
                alt.Tooltip("class:N"),
                alt.Tooltip("minutes:Q"),
                alt.Tooltip("note:N"),
            ],
        )
        .properties(height=170, title="abstainの内訳クラス（Balcony、通常日2026-12-20〜26）")
    )
    mo.ui.altair_chart(_chart)
    return


@app.cell
def _(mo):
    sleep_ui = mo.ui.slider(
        start=0, stop=100, step=5, value=50,
        label="Phase 3b-1 睡眠計測: 夜間abstain（272分）のうち解消・ラベル付けできる割合 %（推定）",
        show_value=True,
    )
    pir_ui = mo.ui.slider(
        start=0, stop=100, step=5, value=30,
        label="Phase 3b-2 Hub3 PIR: Eクラス（876分）のうち移動在室として解消できる割合 %（推定）",
        show_value=True,
    )
    phone_ui = mo.ui.slider(
        start=0, stop=100, step=5, value=50,
        label="Phase 3b-3 スマホ在宅: PIR後も残るEクラスのうち外出／在宅静止を分けられる割合 %（推定）",
        show_value=True,
    )
    mo.vstack([sleep_ui, pir_ui, phone_ui])
    return phone_ui, pir_ui, sleep_ui


@app.cell
def _(alt, mo, phone_ui, pir_ui, sleep_ui):
    # Balcony通常日: 全10080分、abstain 1114分 (11.1%)、Eクラス876分、夜間abstain 272分
    # 段階を順に適用する粗い見通し。クラスと夜間は重なるため、これは上限寄りの推定であり実測ではない。
    _total = 10080
    _base = 1114
    _after_sleep = _base - 272 * sleep_ui.value / 100
    _e_after_pir = 876 * (1 - pir_ui.value / 100)
    _after_pir = _after_sleep - 876 * pir_ui.value / 100
    _after_phone = _after_pir - _e_after_pir * phone_ui.value / 100
    _stages = [
        {"stage": "3a: FP2のみ", "abstain_min": _base},
        {"stage": "3b-1: +睡眠計測", "abstain_min": max(_after_sleep, 0)},
        {"stage": "3b-2: +Hub3 PIR", "abstain_min": max(_after_pir, 0)},
        {"stage": "3b-3: +スマホ在宅", "abstain_min": max(_after_phone, 0)},
    ]
    for _s in _stages:
        _s["abstain_pct"] = round(100 * _s["abstain_min"] / _total, 1)
    _chart = (
        alt.Chart(alt.Data(values=_stages))
        .mark_bar(color="#4c78a8")
        .encode(
            x=alt.X("stage:N", title=None, sort=None),
            y=alt.Y("abstain_pct:Q", title="abstain率 %（通常日）"),
            tooltip=[
                alt.Tooltip("stage:N"),
                alt.Tooltip("abstain_min:Q", title="分数/7日"),
                alt.Tooltip("abstain_pct:Q", title="%"),
            ],
        )
        .properties(height=240, title="入力段階ごとのabstain率の見通し（推定、スライダーで変わる）")
    )
    mo.vstack(
        [
            mo.ui.altair_chart(_chart),
            mo.callout(
                mo.md(
                    f"""
                    既定の推定（睡眠50%・PIR30%・スマホ50%）では、abstain率は
                    **11.1% → {_stages[-1]['abstain_pct']}%** 程度まで下がる見通し。

                    ※ これは**推定**である。夜間abstainとEクラスは重なっており、
                    段階ごとの解消割合も実測ではない。静止在室はPIRでも解消できず、
                    スマホ在宅は寝室在室を意味しない。実際の解消割合は影モードで
                    入力を1段ずつ足して測る（同時追加すると効果の帰属が分からない）。
                    """
                ),
                kind="warn",
            ),
        ]
    )
    return


@app.cell
def _(mo):
    combo_ui = mo.ui.dropdown(
        options=[
            "現行（present下限0.8／absent上限0.2）",
            "部屋present下限のみ0.6",
            "absent上限0.3",
            "absent上限0.4",
            "present0.6＋absent0.4",
            "absent上限0.1（厳格化）",
        ],
        value="現行（present下限0.8／absent上限0.2）",
        label="閾値の組み合わせ（abstain分析 §3 の再計算値）",
    )
    combo_ui
    return (combo_ui,)


@app.cell
def _(combo_ui, mo):
    # abstain分析 §3: 通常日のabstain分数（Balcony / Window、各10080分）
    _table = {
        "現行（present下限0.8／absent上限0.2）": (1114, 1053, "基準。通知・不在消灯・掃除機すべて現行提案の土台"),
        "部屋present下限のみ0.6": (961, 911, "在室側の低リスク動作のみ許容。新規present分の97%で直前15分に裏付けあり"),
        "absent上限0.3": (976, 922, "緩和分の33%で15分以内に裏付け再開。不在系用途では緩めない"),
        "absent上限0.4": (851, 803, "緩和分の38%で裏付け再開。誤不在の混入が大きい"),
        "present0.6＋absent0.4": (698, 662, "abstainは減るが、不在側の緩和リスクを抱える組み合わせ"),
        "absent上限0.1（厳格化）": (1335, 1263, "掃除機ゲートでも他ゲートと重なるため、ここまで厳しくする理由は薄い"),
    }
    _b, _w, _note = _table[combo_ui.value]
    mo.md(
        f"""
        **{combo_ui.value}**: abstainは Balcony {_b}分（{_b / 100.8:.1f}%）、
        Window {_w}分（{_w / 100.8:.1f}%）。

        {_note}。

        用途別の扱い（設計書 §5・abstain分析 §3）:
        通知はsuspect条件（裏付けなし30分）維持でabstain単独では通知しない。
        不在消灯はabstain中保留＋裏付け停止後30分の上限。
        掃除機はabstainで起動しない。AIへは二値化せず区間と理由を渡す。
        """
    )
    return


@app.cell
def _(mo):
    mo.md(
        """
        ## Phase 4限定接続へ進む判定基準（案）

        用途ごとに個別判定し、一括では進めない。最初の候補は
        「不在消灯の保留」（失敗しても消灯が遅れるだけのfail-safe側）。

        - 共通: 影モード4週間以上、カバレッジ95%以上、
          unavailable中のabsent誤判定0回、接続監査で違反0件、
          再推論の再現性とDB復元を実地確認済み。
        - 不在消灯の保留: 保留による消灯遅延が裏付け停止後30分の上限内に収まり、
          保留中に裏付けが再開した割合が、保留しなかった場合の誤消灯相当を上回る。
        - 通知の置き換え・掃除機ゲート: 確定ゴースト事例が増えてから別途判定。
          標本が小さい間は統計的主張をしない。

        ラベル付けは既定で通知せず、週次ダイジェスト最大3件を
        Mônが気が向いたときに選ぶ形。弱ラベルと確定ラベルは分けて数える。
        """
    )
    return


@app.cell
def _(mo):
    mo.md(
        """
        ## 主張しないこと・参照

        - 信念区間は**シナリオ包絡**であり、真のcredal下限・上限ではない
          （Lean証明済みなのは「列挙したシナリオを囲む」ことまで。
          `workspace/goals/phantom-probability/lean/README.md`）。
        - abstain解消の見通しは推定であり、入力追加の効果は影モード実測で決める。
        - 確定ゴースト実履歴は実質1件。検出率・誤判定率の統計的主張はしない。
        - 設計書正本: `workspace/goals/phantom-probability/files/phase3-shadow-mode-design.md`
        - 設計思想: `workspace/goals/phantom-probability/files/design-philosophy-2026-12-27.md`
        - 数値の出典: `phase1a-backtest-2026-12-27.md`、`phase1a-abstain-analysis-2026-12-27.md`
          （いずれも `workspace/goals/phantom-probability/files/`）

        実行: `~/workspace/tools/marimo-venv/bin/marimo edit phase3_shadow_mode_design.py`
        （スクリプト検証は同venvの `python phase3_shadow_mode_design.py`）。
        HTML書き出しはプレビューで真っ白になるため成果物として渡さない。
        """
    )
    return


if __name__ == "__main__":
    app.run()
