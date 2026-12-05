"""Checks for the paper path, fill timing, costs, and the live-order latch."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from jadebot.backtest import evaluate_gates, iter_folds  # noqa: E402
from jadebot.cli import main  # noqa: E402
from jadebot.data import write_klines  # noqa: E402
from jadebot.engine import CostRisk, run_window  # noqa: E402
from jadebot.live_guard import (  # noqa: E402
    REQUIRED_CONSENT_TEXT,
    TRANSMISSION_ENABLED,
    LiveTradingRefused,
    send_exchange_order,
)
from jadebot.paper import run_once  # noqa: E402
from jadebot.strategies import STRATEGIES  # noqa: E402


def _params(**overrides) -> CostRisk:
    base = dict(
        fee_rate=0.001,
        slippage_rate=0.0005,
        position_cap=0.25,
        max_open_positions=2,
        stop_loss=0.05,
        max_drawdown=0.15,
        start_balance=1000.0,
        symbols=("BTC/USDT",),
        min_notional=5.0,
    )
    base.update(overrides)
    return CostRisk(**base)


def _frame(opens, highs, lows, closes, desired) -> pd.DataFrame:
    index = pd.date_range("2024-01-01", periods=len(closes), freq="h", tz="UTC")
    return pd.DataFrame(
        {
            "open": opens,
            "high": highs,
            "low": lows,
            "close": closes,
            "volume": [1.0] * len(closes),
            "desired": desired,
        },
        index=index,
    )


class EngineTests(unittest.TestCase):
    def test_fill_uses_next_open_not_signal_close(self):
        frame = _frame(
            opens=[100, 100, 120, 120, 100],
            highs=[101, 111, 121, 131, 101],
            lows=[99, 99, 119, 119, 99],
            closes=[100, 110, 120, 130, 100],
            desired=[False, True, True, False, False],
        )
        params = _params(stop_loss=0.9, max_drawdown=0.99)
        result = run_window(
            {"BTC/USDT": frame},
            params,
            frame.index[0],
            frame.index[-1] + pd.Timedelta(hours=1),
        )
        trade = result["trade_list"][0]
        slip = params.slippage_rate
        fee = params.fee_rate
        entry = 120 * (1 + slip)
        budget = params.position_cap * params.start_balance
        notional = budget / (1 + fee)
        qty = notional / entry
        exit_price = 100 * (1 - slip)
        proceeds = qty * exit_price * (1 - fee)
        pnl = proceeds - budget
        self.assertEqual(result["trades"], 1)
        self.assertEqual(trade["reason"], "signal")
        self.assertAlmostEqual(trade["entry_price"], entry, places=8)
        self.assertAlmostEqual(trade["exit_price"], exit_price, places=8)
        self.assertEqual(trade["entry_time"], frame.index[2].isoformat())
        self.assertNotEqual(trade["entry_time"], frame.index[1].isoformat())
        self.assertAlmostEqual(result["end_balance"], params.start_balance + pnl, places=6)
        self.assertLess(trade["entry_price"], 120 * 1.01)
        self.assertNotAlmostEqual(trade["entry_price"], 110, places=2)

    def test_round_trip_at_same_price_loses_to_costs(self):
        flat = [100, 100, 100, 100]
        frame = _frame(flat, flat, flat, flat, [True, True, False, False])
        params = _params(stop_loss=0.9, max_drawdown=0.99)
        result = run_window(
            {"BTC/USDT": frame},
            params,
            frame.index[0],
            frame.index[-1] + pd.Timedelta(hours=1),
        )
        self.assertEqual(result["trades"], 1)
        self.assertLess(result["end_balance"], params.start_balance)
        self.assertGreater(result["total_fees"], 0)

    def test_gap_through_stop_halts_and_blocks_reentry(self):
        frame = _frame(
            opens=[100, 100, 10, 10],
            highs=[101, 101, 10, 10],
            lows=[99, 99, 9, 9],
            closes=[100, 100, 10, 10],
            desired=[True, True, True, True],
        )
        result = run_window(
            {"BTC/USDT": frame},
            _params(),
            frame.index[0],
            frame.index[-1] + pd.Timedelta(hours=1),
        )
        self.assertTrue(result["halted"])
        self.assertEqual(result["trades"], 1)
        self.assertEqual(result["trade_list"][0]["reason"], "stop")
        self.assertLess(result["end_balance"], 860)
        self.assertGreaterEqual(result["max_drawdown_pct"], 0.15)

    def test_position_cap_and_max_open(self):
        flat = [100.0] * 4
        frame = _frame(flat, [101] * 4, [99] * 4, flat, [True, True, True, True])
        frames = {"BTC/USDT": frame, "ETH/USDT": frame.copy()}
        params = _params(max_open_positions=1, symbols=("BTC/USDT", "ETH/USDT"))
        result = run_window(
            frames,
            params,
            frame.index[0],
            frame.index[-1] + pd.Timedelta(hours=1),
        )
        symbols = {trade["symbol"] for trade in result["trade_list"]}
        self.assertEqual(symbols, {"BTC/USDT"})
        trade = result["trade_list"][0]
        spent = trade["qty"] * trade["entry_price"] + (
            trade["fees"] - trade["qty"] * trade["exit_price"] * params.fee_rate
        )
        # Entry notional is about 25% of 1000 before the entry fee is separated.
        self.assertLess(trade["qty"] * trade["entry_price"], 260)
        self.assertGreater(trade["qty"] * trade["entry_price"], 240)
        self.assertGreater(spent, 0)


class GateTests(unittest.TestCase):
    def setUp(self):
        self.gates = json.loads((ROOT / "config" / "paper.json").read_text(encoding="utf-8"))["gates"]

    def test_fold_calendar_matches_prior_window(self):
        folds = iter_folds("2024-01-01", "2026-12-01", 180, 90)
        self.assertEqual(len(folds), 10)
        self.assertEqual(str(folds[0][1].date()), "2024-06-29")
        self.assertEqual(str(folds[0][2].date()), "2024-09-27")
        self.assertEqual(str(folds[1][1].date()), "2024-09-27")
        self.assertEqual(str(folds[-1][1].date()), "2026-09-17")
        self.assertEqual(str(folds[-1][2].date()), "2026-12-01")

    def test_zero_mean_fails_and_balanced_pass_requires_every_gate(self):
        base = {
            "folds": 10,
            "mean_fold_return_pct": 0.0,
            "folds_positive": 10,
            "total_oos_trades": 100,
            "worst_fold_max_dd_pct": 0.1,
        }
        passed, _reasons = evaluate_gates(base, self.gates)
        self.assertFalse(passed)

        good = dict(base, mean_fold_return_pct=0.01, folds_positive=5, total_oos_trades=30, worst_fold_max_dd_pct=0.35)
        passed, reasons = evaluate_gates(good, self.gates)
        self.assertTrue(passed, reasons)

        self.assertFalse(evaluate_gates(dict(good, folds_positive=4), self.gates)[0])
        self.assertFalse(evaluate_gates(dict(good, total_oos_trades=29), self.gates)[0])
        self.assertFalse(evaluate_gates(dict(good, worst_fold_max_dd_pct=0.3500001), self.gates)[0])


class StrategyTests(unittest.TestCase):
    def test_rules_do_not_use_the_future_close(self):
        count = 400
        step = np.arange(count)
        close = 100 + 8 * np.sin(step / 12) + 0.01 * step
        open_ = np.r_[close[0], close[:-1]]
        frame = pd.DataFrame(
            {
                "open": open_,
                "high": np.maximum(open_, close) + 0.2,
                "low": np.minimum(open_, close) - 0.2,
                "close": close,
                "volume": 1.0,
            },
            index=pd.date_range("2024-01-01", periods=count, freq="h", tz="UTC"),
        )
        for name, fn in STRATEGIES.items():
            original = fn(frame)
            changed = frame.copy()
            changed.iloc[-1, changed.columns.get_loc("close")] = float(changed.iloc[-1]["close"]) * 3
            changed.iloc[-1, changed.columns.get_loc("high")] = max(
                float(changed.iloc[-1]["high"]), float(changed.iloc[-1]["close"])
            )
            updated = fn(changed)
            self.assertTrue(
                original.iloc[:-1].reset_index(drop=True).equals(updated.iloc[:-1].reset_index(drop=True)),
                name,
            )


class LiveAndPaperTests(unittest.TestCase):
    def test_repo_defaults_and_sources(self):
        cfg = json.loads((ROOT / "config" / "paper.json").read_text(encoding="utf-8"))
        self.assertEqual(cfg["mode"], "paper")
        self.assertFalse(cfg["live"]["enabled"])
        self.assertFalse(cfg["live"]["oos_gate_passed"])
        self.assertFalse(cfg["live"]["transmission_enabled"])
        self.assertEqual(cfg["costs"]["fee_rate"], 0.001)
        self.assertEqual(cfg["costs"]["slippage_rate"], 0.0005)
        self.assertEqual(cfg["risk"]["position_cap"], 0.25)
        self.assertEqual(cfg["risk"]["max_open_positions"], 2)
        self.assertEqual(cfg["risk"]["stop_loss"], 0.05)
        self.assertEqual(cfg["risk"]["max_drawdown"], 0.15)
        self.assertFalse(TRANSMISSION_ENABLED)
        for path in (ROOT / "jadebot").glob("*.py"):
            text = path.read_text(encoding="utf-8")
            self.assertNotIn("np.random", text, path.name)
            self.assertNotIn("random.uniform", text, path.name)
        legacy = (ROOT / "jadebot_v2.py").read_text(encoding="utf-8")
        self.assertNotIn("np.random", legacy)
        self.assertNotIn("uniform(-0.03", legacy)
        paper = (ROOT / "jadebot" / "paper.py").read_text(encoding="utf-8")
        self.assertNotIn("send_exchange_order", paper)
        self.assertNotIn("/api/v3/order", paper)

    def test_live_send_is_off_by_default_and_stays_off(self):
        cfg = json.loads((ROOT / "config" / "paper.json").read_text(encoding="utf-8"))

        def bomb():
            bomb.called = True
            raise AssertionError("order transmitted")

        bomb.called = False
        with self.assertRaises(LiveTradingRefused) as caught:
            send_exchange_order(cfg, ROOT, env={}, transmitter=bomb)
        self.assertIn("live.enabled", str(caught.exception))
        self.assertFalse(bomb.called)

        opened = json.loads(json.dumps(cfg))
        opened["live"]["enabled"] = True
        opened["live"]["oos_gate_passed"] = True
        opened["live"]["transmission_enabled"] = True
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            consent = root / "state" / "LIVE_CONSENT"
            consent.parent.mkdir(parents=True)
            consent.write_text("同意但句子不对\n", encoding="utf-8")
            with self.assertRaises(LiveTradingRefused) as caught:
                send_exchange_order(opened, root, env={}, transmitter=bomb)
            self.assertIn("同意文件", str(caught.exception))

            consent.write_text(REQUIRED_CONSENT_TEXT + "\n", encoding="utf-8")
            secret = "super-secret-value"
            env = {"JADEBOT_API_KEY": secret, "JADEBOT_API_SECRET": secret}
            with self.assertRaises(LiveTradingRefused) as caught:
                send_exchange_order(opened, root, env=env, transmitter=bomb)
            self.assertIn("TRANSMISSION_ENABLED", str(caught.exception))
            self.assertNotIn(secret, str(caught.exception))
            self.assertFalse(bomb.called)

    def _paper_config(self, symbols):
        return {
            "mode": "paper",
            "symbols": symbols,
            "timeframe": "1h",
            "start_balance": 1000,
            "costs": {"fee_rate": 0.001, "slippage_rate": 0.0005},
            "risk": {
                "position_cap": 0.25,
                "max_open_positions": 2,
                "stop_loss": 0.05,
                "max_drawdown": 0.15,
                "min_notional": 5,
            },
            "strategy": "simple_stable_rsi",
            "live": {
                "enabled": False,
                "oos_gate_passed": False,
                "transmission_enabled": False,
                "consent_file": "state/LIVE_CONSENT",
            },
            "paths": {
                "klines_dir": "data/klines",
                "state_file": "state/paper_state.json",
                "trade_log": "logs/trades.jsonl",
                "agent_log": "logs/agent.log",
                "report_dir": "reports",
            },
            "paper": {"poll_seconds": 300},
            "backtest": {
                "start": "2024-01-01",
                "end": "2024-02-01",
                "warmup_days": 180,
                "fold_days": 90,
            },
        }

    def test_paper_once_is_idempotent_and_fills_next_open(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = self._paper_config(["BTC/USDT"])
            index = pd.date_range("2024-06-01", periods=8, freq="h", tz="UTC")
            close = [100.0] * 7 + [200.0]
            frame = pd.DataFrame(
                {
                    "open": [100.0] * 7 + [200.0],
                    "high": [101.0] * 7 + [201.0],
                    "low": [99.0] * 7 + [199.0],
                    "close": close,
                    "volume": 1.0,
                },
                index=index,
            )
            path = root / "data" / "klines" / "BTCUSDT_1h.csv"
            write_klines(path, frame)

            def want_long(df):
                return df["close"] > 150

            first = run_once(root, cfg, strategy_fn=want_long)
            self.assertTrue(first["state"]["initialized"])
            self.assertFalse(first["state"]["live_orders_sent"])
            self.assertEqual(first["state"]["positions"], {})
            self.assertEqual(len(first["state"]["pending"]), 1)
            self.assertAlmostEqual(first["state"]["cash"], 1000)

            again = run_once(root, cfg, strategy_fn=want_long)
            self.assertEqual(again["state"]["positions"], {})
            self.assertEqual(len(again["state"]["pending"]), 1)
            self.assertEqual(again["new_trades"], [])

            extra = pd.DataFrame(
                {"open": [180.0], "high": [181.0], "low": [179.0], "close": [180.0], "volume": [1.0]},
                index=[index[-1] + pd.Timedelta(hours=1)],
            )
            write_klines(path, pd.concat([frame, extra]))
            filled = run_once(root, cfg, strategy_fn=want_long)
            self.assertIn("BTC/USDT", filled["state"]["positions"])
            position = filled["state"]["positions"]["BTC/USDT"]
            self.assertAlmostEqual(position["entry_price"], 180 * 1.0005, places=8)
            self.assertAlmostEqual(filled["state"]["cash"], 750, places=4)
            self.assertEqual(filled["new_trades"], [])

            held = run_once(root, cfg, strategy_fn=want_long)
            self.assertAlmostEqual(
                held["state"]["positions"]["BTC/USDT"]["qty"],
                position["qty"],
                places=8,
            )

            stop_bar = pd.DataFrame(
                {"open": [100.0], "high": [100.0], "low": [90.0], "close": [100.0], "volume": [1.0]},
                index=[extra.index[0] + pd.Timedelta(hours=1)],
            )
            write_klines(path, pd.concat([frame, extra, stop_bar]))
            stopped = run_once(root, cfg, strategy_fn=want_long)
            self.assertEqual(stopped["state"]["positions"], {})
            self.assertEqual(len(stopped["new_trades"]), 1)
            self.assertEqual(stopped["new_trades"][0]["reason"], "stop")
            self.assertLess(stopped["state"]["cash"], 1000)
            self.assertFalse(stopped["state"]["live_orders_sent"])
            log = (root / "logs" / "agent.log").read_text(encoding="utf-8")
            self.assertIn("模拟盘开始", log)
            self.assertIn("纸面平仓", log)

    def test_cli_paper_once_on_fixture(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = self._paper_config(["BTC/USDT", "ETH/USDT"])
            (root / "config").mkdir()
            (root / "config" / "paper.json").write_text(
                json.dumps(cfg), encoding="utf-8"
            )
            index = pd.date_range("2024-06-01", periods=30, freq="h", tz="UTC")
            for symbol in ("BTCUSDT", "ETHUSDT"):
                price = 100.0 if symbol.startswith("BTC") else 50.0
                frame = pd.DataFrame(
                    {
                        "open": price,
                        "high": price + 1,
                        "low": price - 1,
                        "close": price,
                        "volume": 1.0,
                    },
                    index=index,
                )
                write_klines(root / "data" / "klines" / f"{symbol}_1h.csv", frame)
            code = main(["paper", "--once", "--offline", "--root", str(root), "--config", "config/paper.json"])
            self.assertEqual(code, 0)
            state = json.loads((root / "state" / "paper_state.json").read_text(encoding="utf-8"))
            self.assertTrue(state["initialized"])
            self.assertFalse(state["live_orders_sent"])
            self.assertEqual(state["positions"], {})
            self.assertIn("模拟盘开始", (root / "logs" / "agent.log").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
