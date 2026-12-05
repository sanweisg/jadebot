"""Chinese report rendered only from a backtest result dict."""

from __future__ import annotations

import json
from pathlib import Path


PRIOR_NOTE = """
下面这张表来自 2026-12-05 的一份独立回测附件，不是本程序这次跑出来的。
规则细节（尤其 ma_trend、momentum_regime）当时没有随附件公开，所以数字不必与本次相同。
附件的结论是三条规则都没有通过样本外门槛，全样本里 ma_trend 虽然是正的，样本外平均仍是负的。
这里原样记下四舍五入后的标题数字，避免以后只引用全样本 +14.22%。

| 策略 | 全样本收益 | 全样本最大回撤 | 全样本交易 | 胜率 | 折段 | 样本外平均 | 正收益折段 | 样本外交易 | 最差折段回撤 | 通过 |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|
| simple_stable_rsi | -13.33% | 15.15% | 40 | 45.00% | 10 | -0.81% | 4/10 | 40 | 7.51% | 否 |
| ma_trend | 14.22% | 15.06% | 178 | 30.90% | 10 | -1.96% | 5/10 | 404 | 15.18% | 否 |
| momentum_regime | -8.75% | 15.43% | 225 | 19.11% | 10 | -9.66% | 0/10 | 1349 | 16.40% | 否 |

对照：BTC/USDT 裸价格 +28.08%，ETH/USDT 裸价格 -27.31%，等权买入持有扣成本后约 +0.08%（终值约 1000.82 USDT）。
三条策略在那次全样本里都触发了 15% 回撤停机。
""".strip()


def pct(value: float) -> str:
    return f"{float(value) * 100:.2f}%"


def num(value: float) -> str:
    return f"{float(value):.2f}"


def _yn(flag: bool) -> str:
    return "是" if flag else "否"


def render_markdown(result: dict) -> str:
    costs = result["costs"]
    risk = result["risk"]
    lines = [
        "# JadeBot 回测报告",
        "",
        f"- 生成时间（UTC）：{result['generated_at']}",
        "- 数据：Binance 现货公开 K 线，不需要 API key",
        f"- 标的：{', '.join(result['symbols'])}",
        f"- 周期：{result['timeframe']}",
        f"- 区间：{result['start']} → {result['end']}（不含终点）",
        f"- K 线：对齐后 {result['bars']} 根，{result['first_bar']} → {result['last_bar']}",
        f"- 数据指纹：`{result['data_fingerprint']}`",
        f"- 成本：手续费 {costs['fee_rate']}（单边）+ 滑点 {costs['slippage_rate']}（单边）。{costs['note']}",
        (
            f"- 资金与风控：起始 {num(risk['start_balance'])} USDT；"
            f"单标的仓位不超过权益的 {pct(risk['position_cap'])}；"
            f"最多 {risk['max_open_positions']} 个持仓；"
            f"止损 {pct(risk['stop_loss'])}；"
            f"权益回撤达到 {pct(risk['max_drawdown'])} 停机并平仓。"
        ),
        (
            f"- 样本外：先空出 {result['warmup_days']} 天，之后每 {result['fold_days']} 天一段。"
            "每段从起始资金重开，不把上一段的持仓和盈亏带过去。规则参数不在折段里重估。"
        ),
        "- 窗口最后一根 K 线不再产生新信号；仍持有的仓位按该根收盘价扣成本平仓。",
        "- 样本外交易次数可以多于全样本：全样本触发停机后就不再开仓，折段会把停机状态清掉。",
        "",
        "## 结论",
        "",
        result["selection"]["reason"],
        "",
        "这些数字只描述这一次回测。它们不是未来收益，也不能外推成实盘优势。",
        "",
        "## 本次运行",
        "",
        "| 策略 | 全样本收益 | 全样本最大回撤 | 全样本交易 | 胜率 | 全样本是否停机 | 折段数 | 样本外平均收益 | 正收益折段 | 样本外交易 | 最差折段回撤 | 通过门槛 |",
        "|---|---:|---:|---:|---:|---|---:|---:|---:|---:|---:|---|",
    ]
    for name, item in result["strategies"].items():
        full = item["full_period"]
        walk = item["walk_forward"]
        lines.append(
            "| {name} | {ret} | {dd} | {trades} | {win} | {halt} | {folds} | {mean} | {pos} | {oos} | {worst} | {ok} |".format(
                name=name,
                ret=pct(full["return_pct"]),
                dd=pct(full["max_drawdown_pct"]),
                trades=full["trades"],
                win=pct(full["win_rate"]),
                halt=_yn(full["halted"]),
                folds=walk["folds"],
                mean=pct(walk["mean_fold_return_pct"]),
                pos=f"{walk['folds_positive']}/{walk['folds']}",
                oos=walk["total_oos_trades"],
                worst=pct(walk["worst_fold_max_dd_pct"]),
                ok=_yn(item["passed_gates"]),
            )
        )
    lines.extend(["", "完整精度在 `reports/backtest_summary.json`。全样本逐笔在 `reports/trades_*_full.json`。", ""])
    lines.append("## 规则")
    lines.append("")
    for name, text in result["rules"].items():
        lines.append(f"- **{name}**：{text}")
    lines.append("")
    lines.append("引擎对每条规则另加：下一根开盘成交、上表的手续费和滑点、止损、仓位上限、持仓数上限、回撤停机。")
    lines.append("")
    hold = result["buy_hold"]
    lines.extend([
        "## 买入持有对照",
        "",
        hold["note"],
        f"- 区间：{hold['first_bar']} → {hold['last_bar']}",
        f"- 扣成本后的等权终值：{num(hold['end_balance'])} USDT，收益 {pct(hold['return_pct'])}",
    ])
    for symbol, value in hold["raw_close_to_close"].items():
        lines.append(f"- {symbol} 第一根收盘到最后一根收盘的裸价格：{pct(value)}")
    lines.extend([
        "",
        "对照不是推荐策略，也没有拿去参加样本外门槛。它只说明这段行情里，主动规则有没有打出稳定超额。",
        "裸价格是区间里第一根 K 线的收盘价到最后一根 K 线的收盘价。扣成本的等权结果是第一根开盘买入、最后一根收盘卖出。附件里的买入持有数字是另一次测量，不要和本表合成一个结果。",
        "",
        "## 为什么不能拿全样本盈利去实盘",
        "",
        "一段样本里的盈利可以被手续费、滑点、停机时点和参数选择改写。",
        "样本外折段各自重置，用来看规则在没见过的区段里是否还为正。",
        "平均为负、或者只有一半以下折段为正，就不够格说有可依赖的优势。",
        "",
        "## 先前的独立回测（附件，非本次输出）",
        "",
        PRIOR_NOTE,
        "",
        "## 实盘",
        "",
        "这次运行没有打开实盘，也没有发送订单。",
        "在样本外门槛真正通过、并且操作者另行完成书面同意、交易所、资金上限和仅存于环境变量的 API key 之前，不要把 `live.enabled` 改成 true。",
        "即便那些都齐了，当前代码里的 `TRANSMISSION_ENABLED` 仍是 false，程序会拒绝向交易所发单。",
        "",
    ])
    for name, item in result["strategies"].items():
        lines.append(f"### {name} 的折段")
        lines.append("")
        if item["gate_reasons"]:
            for reason in item["gate_reasons"]:
                lines.append(f"- 未通过：{reason}")
        else:
            lines.append("- 门槛：通过。")
        lines.append("")
        lines.append("| 折段 | 开始 | 结束 | 收益 | 最大回撤 | 交易 | 停机 |")
        lines.append("|---:|---|---|---:|---:|---:|---|")
        for fold in item["folds"]:
            lines.append(
                f"| {fold['fold']} | {fold['test_start']} | {fold['test_end']} | "
                f"{pct(fold['return_pct'])} | {pct(fold['max_drawdown_pct'])} | "
                f"{fold['trades']} | {_yn(fold['halted'])} |"
            )
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def write_reports(root: Path, cfg: dict, result: dict) -> tuple[Path, Path]:
    directory = Path(root) / cfg["paths"]["report_dir"]
    directory.mkdir(parents=True, exist_ok=True)
    json_path = directory / "backtest_summary.json"
    md_path = directory / "backtest_report_zh.md"
    json_path.write_text(
        json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False) + "\n",
        encoding="utf-8",
    )
    md_path.write_text(render_markdown(result), encoding="utf-8")
    return md_path, json_path
