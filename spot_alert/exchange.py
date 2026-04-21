"""
exchange.py — Binance REST + WebSocket 接入层

REST:  获取 Spot USDT 交易对列表, 定期刷新
WS:    !miniTicker@arr 全市场雷达 + <symbol>@kline_1m 动态订阅
"""

import asyncio
import json
import time
from typing import Optional

import aiohttp
import websockets

from . import config
from .state import SymbolState, states
from .utils import chunks, is_blacklisted, log


# ─── REST ──────────────────────────────────────────────────


async def fetch_spot_usdt_universe(
    session: Optional[aiohttp.ClientSession] = None,
) -> set[str]:
    """
    GET /api/v3/exchangeInfo?permissions=SPOT
    过滤条件:
      1. status == TRADING
      2. quoteAsset == USDT
      3. 不在黑名单
    """
    url = f"{config.REST_BASE_URL}/api/v3/exchangeInfo?permissions=SPOT"
    close_session = session is None
    if session is None:
        session = aiohttp.ClientSession()
    try:
        async with session.get(url) as resp:
            data = await resp.json()
        universe: set[str] = set()
        for sym in data.get("symbols", []):
            symbol = sym["symbol"]
            if sym.get("status") != "TRADING":
                continue
            if sym.get("quoteAsset") != "USDT":
                continue
            if is_blacklisted(symbol):
                continue
            universe.add(symbol)
        log.info(f"Universe 已加载: {len(universe)} 个 USDT 交易对")
        return universe
    finally:
        if close_session:
            await session.close()


# ─── WebSocket 辅助 ────────────────────────────────────────


def subscribe_msg(streams: list[str], req_id: int = 1) -> str:
    """构造 SUBSCRIBE JSON 消息."""
    return json.dumps({"method": "SUBSCRIBE", "params": streams, "id": req_id})


def unsubscribe_msg(streams: list[str], req_id: int = 2) -> str:
    """构造 UNSUBSCRIBE JSON 消息."""
    return json.dumps({"method": "UNSUBSCRIBE", "params": streams, "id": req_id})


# ─── 全局 WS 状态 ──────────────────────────────────────────

_ws_connection: Optional[websockets.WebSocketClientProtocol] = None
_subscribed_kline_symbols: set[str] = set()     # 当前已订阅 K 线的 symbol 集合
_msg_id_counter: int = 10                        # 递增 ID


def _next_msg_id() -> int:
    global _msg_id_counter
    _msg_id_counter += 1
    return _msg_id_counter


# ─── K 线订阅管理 ──────────────────────────────────────────


async def update_kline_subscriptions(
    ws: websockets.WebSocketClientProtocol,
    new_top_symbols: set[str],
) -> None:
    """
    对精看 K 线 streams 做增量 subscribe/unsubscribe.
    每批最多 5 条, 批间 sleep 1.1s, 防限速.
    """
    global _subscribed_kline_symbols

    old_set = _subscribed_kline_symbols
    to_add = new_top_symbols - old_set
    to_remove = old_set - new_top_symbols

    # 先退订
    if to_remove:
        remove_streams = [f"{s.lower()}@kline_1m" for s in to_remove]
        for batch in chunks(remove_streams, 5):
            msg = unsubscribe_msg(batch, _next_msg_id())
            try:
                await ws.send(msg)
            except Exception as e:
                log.warning(f"unsubscribe 失败: {e}")
            await asyncio.sleep(1.1)
        log.info(f"退订 K 线: {len(to_remove)} 个")

    # 再订阅
    if to_add:
        add_streams = [f"{s.lower()}@kline_1m" for s in to_add]
        for batch in chunks(add_streams, 5):
            msg = subscribe_msg(batch, _next_msg_id())
            try:
                await ws.send(msg)
            except Exception as e:
                log.warning(f"subscribe 失败: {e}")
            await asyncio.sleep(1.1)
        log.info(f"新订阅 K 线: {len(to_add)} 个")

    _subscribed_kline_symbols = set(new_top_symbols)


# ─── 消息处理 ──────────────────────────────────────────────


def _handle_mini_ticker_arr(data: list[dict], universe: set[str]) -> None:
    """处理 !miniTicker@arr 推送, 更新 last_price 和 quote_volume_24h."""
    for item in data:
        symbol = item.get("s", "")
        if symbol not in universe:
            continue
        state = states.get(symbol)
        if state is None:
            continue
        try:
            state.last_price = float(item.get("c", 0))
            state.quote_volume_24h = float(item.get("q", 0))
        except (ValueError, TypeError):
            pass


def _handle_kline(data: dict) -> None:
    """处理 <symbol>@kline_1m 推送, 仅在 K 线完结时写入 kline_ring."""
    k = data.get("k", {})
    if not k:
        return

    symbol = data.get("s", "")
    state = states.get(symbol)
    if state is None:
        return

    # 只在 K 线完结时写入
    if not k.get("x", False):
        return

    kline = {
        "t": k.get("t", 0),           # 开盘时间 ms
        "o": float(k.get("o", 0)),     # open
        "h": float(k.get("h", 0)),     # high
        "l": float(k.get("l", 0)),     # low
        "c": float(k.get("c", 0)),     # close
        "v": float(k.get("v", 0)),     # volume (base)
    }
    state.kline_ring.append(kline)


# ─── 主 WS 循环 ───────────────────────────────────────────


async def ws_connect_with_retry(universe: set[str]) -> None:
    """
    WebSocket 主循环, 含自动重连逻辑.
    - 连接后订阅 !miniTicker@arr
    - 恢复 TopN K 线订阅
    - 处理所有入站消息
    """
    global _ws_connection

    while True:
        try:
            async with websockets.connect(
                config.WS_URL,
                ping_interval=20,
                ping_timeout=60,
                max_size=10 * 1024 * 1024,  # 10MB, miniTicker@arr 帧较大
            ) as ws:
                _ws_connection = ws
                log.info("WebSocket 已连接")

                # 订阅全市场 miniTicker
                await ws.send(subscribe_msg(["!miniTicker@arr"], _next_msg_id()))
                log.info("已订阅 !miniTicker@arr")

                # 重连后恢复 K 线订阅
                if _subscribed_kline_symbols:
                    log.info(f"恢复 K 线订阅: {len(_subscribed_kline_symbols)} 个")
                    streams = [f"{s.lower()}@kline_1m" for s in _subscribed_kline_symbols]
                    for batch in chunks(streams, 5):
                        await ws.send(subscribe_msg(batch, _next_msg_id()))
                        await asyncio.sleep(1.1)

                # 消息处理循环
                async for raw_msg in ws:
                    try:
                        msg = json.loads(raw_msg)
                    except json.JSONDecodeError:
                        continue

                    # 忽略订阅确认消息（有 result 字段）
                    if "result" in msg:
                        continue

                    # !miniTicker@arr → list of dicts
                    if isinstance(msg, list):
                        _handle_mini_ticker_arr(msg, universe)
                        continue

                    # kline 推送 → dict with "e": "kline"
                    event_type = msg.get("e", "")
                    if event_type == "kline":
                        _handle_kline(msg)
                        continue

        except (
            websockets.ConnectionClosed,
            websockets.ConnectionClosedError,
            ConnectionResetError,
            OSError,
        ) as e:
            log.warning(f"WS 断连: {e}, 3s 后重连")
            await asyncio.sleep(3)
        except Exception as e:
            log.error(f"WS 意外错误: {e}, 3s 后重连")
            await asyncio.sleep(3)
        finally:
            _ws_connection = None


def get_ws_connection() -> Optional[websockets.WebSocketClientProtocol]:
    """获取当前 WS 连接引用（供 scorer 调用 update_kline_subscriptions）."""
    return _ws_connection
