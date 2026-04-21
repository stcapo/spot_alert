"""
main.py — 入口: 启动所有协程

协程编排:
  1. 初始化 universe
  2. 定时任务: 每分钟价格采样 + 四层打分
  3. Universe 刷新: 每小时
  4. 回测检查: 每 30 秒
  5. 日志刷盘: 每小时
  6. WebSocket 主循环 (含自动重连)

层级逻辑:
  Layer1 → 控制台 Top10 + 更新 K 线订阅
  Layer2 → 控制台 TopM (仅日志, 不报警)
  Layer3 → 严格 8 项过滤: 全部通过 → 进入 Layer4; 任一未通过 → 仅日志说明原因
  Layer4 → 计算 TP/SL/支撑阻力 → 报警+报告+回测
"""

import asyncio
import logging
import time

from . import config
from .backtester import backtest_checker, register_alert
from .exchange import (
    fetch_spot_usdt_universe,
    get_ws_connection,
    update_kline_subscriptions,
    ws_connect_with_retry,
)
from .pushover import send_toast
from .reporter import generate_report
from .scorer import analyze_layer4, filter_layer3, score_layer1, score_layer2
from .state import init_states, refresh_states, states
from .utils import format_pct, format_price, format_vol_mult, log


# ─── 全局 universe ─────────────────────────────────────────
_universe: set[str] = set()


# ─── 定时任务 ──────────────────────────────────────────────


async def minutely_sampler() -> None:
    """每 60 秒: 将所有 symbol 的当前 last_price 追加到 price_ring."""
    while True:
        await asyncio.sleep(60)
        now_ts = time.time()
        sampled = 0
        for symbol, state in states.items():
            if state.last_price > 0:
                state.price_ring.append(state.last_price)
                state.price_ring_ts.append(now_ts)
                sampled += 1
        log.debug(f"价格采样完成: {sampled} 个 symbol")


async def minutely_scorer() -> None:
    """每 60 秒: L1 粗筛 → L2 精筛 → L3 过滤 → L4 分析 → 报警/日志."""
    await asyncio.sleep(90)  # 等 1.5 分钟让 price_ring 有几个点

    while True:
        try:
            await _run_scoring_cycle()
        except Exception as e:
            log.error(f"打分循环异常: {e}", exc_info=True)
        await asyncio.sleep(60)


async def _run_scoring_cycle() -> None:
    """单次完整打分循环 (L1 → L2 → L3 → L4)."""

    # ── Layer 1 ─────────────────────────────────────────
    top_n = score_layer1()
    if not top_n:
        log.debug("Layer1: 无合格 symbol")
        return

    log.info("─── Layer1 Top10 ───")
    for i, (symbol, score1, feat) in enumerate(top_n[:10], 1):
        log.info(
            f"  {i:2d}. {symbol:12s}  "
            f"ret15={format_pct(feat['ret15']):>8s}  "
            f"acc={format_pct(feat['acc']):>8s}  "
            f"score1={score1:+.4f}"
        )
    if len(top_n) > 10:
        log.info(f"  ... 及另 {len(top_n) - 10} 个")

    # 更新 K 线订阅
    top_n_symbols = {s for s, _, _ in top_n}
    ws = get_ws_connection()
    if ws is not None:
        try:
            await update_kline_subscriptions(ws, top_n_symbols)
        except Exception as e:
            log.warning(f"更新 K 线订阅失败: {e}")

    # ── Layer 2 ─────────────────────────────────────────
    top_m = score_layer2(top_n)
    if not top_m:
        return

    log.info("─── Layer2 TopM (仅监控, 不报警) ───")
    for i, (symbol, s1, s2, d) in enumerate(top_m, 1):
        log.info(
            f"  {i:2d}. {symbol:12s}  "
            f"ret15={format_pct(d['ret15']):>8s}  "
            f"vol={format_vol_mult(d['vol_mult']):>6s}  "
            f"struct={d['structure']:.2f}  "
            f"pb={d['raw_pullback']*100:.1f}%  "
            f"s2={s2:+.4f}"
        )

    # ── Layer 3 (8 项全部通过才放行) ─────────────────────
    passed, failed = filter_layer3(top_m)

    # 未通过 → 仅日志说明原因
    if failed:
        log.info(f"─── Layer3 过滤: {len(failed)} 个未通过 ───")
        for symbol, _s1, s2, d, reasons in failed:
            log.info(
                f"  ✗ {symbol:12s}  s2={s2:+.4f}  "
                f"原因: {' | '.join(reasons)}"
            )

    # 通过 → Layer4 分析 → 报警 + 报告 + 回测
    if passed:
        log.info(f"─── Layer3 精选: {len(passed)} 个全部通过 → 进入 Layer4 分析 ───")
        for symbol, s1, s2, details, _ in passed:
            state = states.get(symbol)
            if state is None:
                continue

            # 冷却检查：同币 20 分钟内不重复报警
            now_ts = time.time()
            if now_ts < state.cooldown_until:
                remaining = int((state.cooldown_until - now_ts) / 60)
                log.info(f"  ⏳ {symbol:12s}  冷却中 (还剩 {remaining} 分钟)")
                continue

            ret15 = details.get("ret15", 0)
            vol_mult = details.get("vol_mult", 0)
            price = state.last_price

            # 信号去重
            sig_hash = f"{symbol}:{ret15:.4f}:{vol_mult:.2f}"
            if sig_hash == state.last_alert_hash:
                log.debug(f"  重复信号跳过: {symbol}")
                continue

            # 更新冷却状态
            state.last_alert_hash = sig_hash
            state.cooldown_until = now_ts + config.COOLDOWN_MINUTES * 60

            # ── Layer 4 分析 ──
            l4 = analyze_layer4(details, state)
            sl_price = l4.get("stop_loss", {}).get("stop_loss", 0)
            tp1_price = l4.get("take_profit", {}).get("tp1", 0)

            log.info(
                f"  🚨 {symbol:12s}  "
                f"ret15={format_pct(ret15)}  "
                f"vol={format_vol_mult(vol_mult)}  "
                f"s2={s2:+.4f}  "
                f"SL={format_price(sl_price)}  "
                f"TP={format_price(tp1_price)}"
            )

            # 通知（Toast + Pushover）
            reason = (
                f"ret15={format_pct(ret15)} "
                f"vol={format_vol_mult(vol_mult)} "
                f"score2={s2:.2f} "
                f"SL={format_price(sl_price)}"
            )
            send_toast(
                symbol=symbol,
                ret15=ret15,
                vol_mult=vol_mult,
                price=price,
                reason=reason,
            )

            # 报告 (含 Layer4 交易参考)
            report_path = ""
            try:
                report_path = generate_report(
                    trigger_symbol=symbol,
                    trigger_details=details,
                    top_m=top_m,
                    l4_analysis=l4,
                )
            except Exception as e:
                log.error(f"报告生成失败: {e}", exc_info=True)

            # 回测注册
            register_alert(
                symbol=symbol,
                price=price,
                ret15=ret15,
                vol_mult=vol_mult,
                score2=s2,
                report_path=report_path,
            )
    else:
        log.info("─── Layer3: 本轮无信号通过 ───")


async def universe_refresher() -> None:
    """每小时刷新 universe, 增量更新 states."""
    global _universe
    while True:
        await asyncio.sleep(config.UNIVERSE_REFRESH_INTERVAL)
        try:
            new_universe = await fetch_spot_usdt_universe()
            added = new_universe - _universe
            removed = _universe - new_universe
            if added:
                log.info(f"Universe 新增: {len(added)} 个 ({', '.join(list(added)[:5])}...)")
            if removed:
                log.info(f"Universe 移除: {len(removed)} 个")
            refresh_states(new_universe)
            _universe = new_universe
        except Exception as e:
            log.error(f"Universe 刷新失败: {e}")


async def log_flusher() -> None:
    """
    每小时强制刷新所有日志 handler 的缓冲区到文件.
    防止 terminal 输出截断时日志文件也丢数据.
    """
    while True:
        await asyncio.sleep(3600)
        for handler in logging.getLogger("spot_alert").handlers:
            try:
                handler.flush()
            except Exception:
                pass
        log.info("── 日志已刷盘 ──")


# ─── 主入口 ────────────────────────────────────────────────


async def async_main() -> None:
    """异步主函数."""
    global _universe

    log.info("=" * 60)
    log.info("Binance Spot USDT 趋势预警助手 启动 (四层分析)")
    log.info("  L1 粗筛 → L2 精筛 → L3 严格过滤(8项) → L4 止盈止损分析")
    log.info("=" * 60)

    # 1. 初始化 universe
    _universe = await fetch_spot_usdt_universe()
    init_states(_universe)
    log.info(f"初始化完成: 跟踪 {len(_universe)} 个交易对")

    # 2. 启动定时任务
    asyncio.create_task(minutely_sampler())
    asyncio.create_task(minutely_scorer())

    # 3. Universe 刷新（每小时）
    asyncio.create_task(universe_refresher())

    # 4. 回测后台检查（每 30 秒）
    asyncio.create_task(backtest_checker())

    # 5. 日志刷盘（每小时）
    asyncio.create_task(log_flusher())

    # 6. WebSocket 主循环（含自动重连）
    log.info("启动 WebSocket 连接...")
    await ws_connect_with_retry(_universe)


def main() -> None:
    """同步入口 (供 python -m spot_alert 调用)."""
    try:
        asyncio.run(async_main())
    except KeyboardInterrupt:
        log.info("用户中断, 程序退出")


if __name__ == "__main__":
    main()
