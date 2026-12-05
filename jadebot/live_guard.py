"""Refuse exchange order transmission.

This build never sends orders. Consent, environment keys, and config flags
are still checked so a later change cannot skip them. Keys are only read
from the environment to test that they exist. They are not stored, logged,
or sent anywhere.
"""

from __future__ import annotations

import os
from pathlib import Path

# Hard latch. Config cannot turn transmission on.
TRANSMISSION_ENABLED = False

REQUIRED_CONSENT_TEXT = "我同意使用 JadeBot 进行实盘交易，并接受可能损失全部本金。"

API_KEY_ENV = "JADEBOT_API_KEY"
API_SECRET_ENV = "JADEBOT_API_SECRET"


class LiveTradingRefused(RuntimeError):
    pass


def consent_path(root: Path, cfg: dict) -> Path:
    relative = cfg.get("live", {}).get("consent_file", "state/LIVE_CONSENT")
    return Path(root) / relative


def refusal_reasons(cfg: dict, root: Path, env: dict | None = None) -> list[str]:
    env = os.environ if env is None else env
    live = cfg.get("live", {})
    reasons: list[str] = []
    if not live.get("enabled", False):
        reasons.append("live.enabled 为 false")
    path = consent_path(root, cfg)
    text = ""
    if path.is_file():
        text = path.read_text(encoding="utf-8").strip()
    if text != REQUIRED_CONSENT_TEXT:
        reasons.append(
            f"缺少有效本地同意文件 {path}（必须与规定句子完全一致，且不得提交到 git）"
        )
    key = str(env.get(API_KEY_ENV, "")).strip()
    secret = str(env.get(API_SECRET_ENV, "")).strip()
    if not key or not secret:
        reasons.append(
            f"缺少环境变量 {API_KEY_ENV} 或 {API_SECRET_ENV}（只能来自环境变量，不能写入仓库）"
        )
    if not live.get("oos_gate_passed", False):
        reasons.append("live.oos_gate_passed 为 false（没有已接受的样本外通过记录）")
    if live.get("transmission_enabled", False) is not True or not TRANSMISSION_ENABLED:
        reasons.append("本版本不向交易所发送订单（TRANSMISSION_ENABLED 为 False）")
    return reasons


def send_exchange_order(cfg: dict, root: Path, env: dict | None = None, transmitter=None):
    """Reject the order.

    `transmitter` would be the only function allowed to contact an exchange.
    It is not called unless every gate is clear and TRANSMISSION_ENABLED is
    true. This build keeps that constant false.
    """
    reasons = refusal_reasons(cfg, root, env)
    if not reasons and TRANSMISSION_ENABLED and transmitter is not None:
        return transmitter()
    detail = "；".join(reasons) if reasons else "没有允许的传输实现"
    raise LiveTradingRefused("拒绝发送实盘订单：" + detail)
