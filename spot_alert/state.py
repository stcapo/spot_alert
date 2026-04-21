"""
state.py — 内存状态：每个 symbol 的环形缓冲区
"""

from collections import deque
from dataclasses import dataclass, field

from . import config


@dataclass
class SymbolState:
    """单个交易对的运行时状态."""

    symbol: str
    last_price: float = 0.0
    quote_volume_24h: float = 0.0       # 来自 miniTicker.q

    # 价格采样环（每分钟写一次, 覆盖 15min）
    price_ring: deque = field(
        default_factory=lambda: deque(maxlen=config.PRICE_RING_SIZE)
    )
    price_ring_ts: deque = field(
        default_factory=lambda: deque(maxlen=config.PRICE_RING_SIZE)
    )

    # 1m K 线环（只存已完结 K 线, 覆盖 ~3h）
    kline_ring: deque = field(
        default_factory=lambda: deque(maxlen=config.KLINE_RING_SIZE)
    )

    # 报警控制
    cooldown_until: float = 0.0         # Unix timestamp
    last_alert_hash: str = ""           # 防重复触发


# ─── 全局状态容器 ───────────────────────────────────────────
states: dict[str, SymbolState] = {}


def init_states(universe: set[str]) -> None:
    """根据 universe 初始化 states 字典."""
    for symbol in universe:
        if symbol not in states:
            states[symbol] = SymbolState(symbol=symbol)


def refresh_states(new_universe: set[str]) -> None:
    """
    Universe 刷新时增量更新 states:
    - 新币加入
    - 退市币移除
    """
    current_symbols = set(states.keys())

    # 新增
    for symbol in new_universe - current_symbols:
        states[symbol] = SymbolState(symbol=symbol)

    # 退市移除
    for symbol in current_symbols - new_universe:
        del states[symbol]
