"""
backtester.py — Layer3 信号简单回测

每次 Layer3 触发报警时, 记录入场价格.
之后在 5m / 15m / 30m / 60m 检查价格变化, 追加到 CSV 文件.

改进:
  - _pending 持久化到 JSON, 程序重启后自动恢复未完成的检查
  - 记录 alert 时的 BTC 价格, 方便事后归因
  - 记录期间最高价 (peak_price), 帮助评估信号内在质量
  - CSV pnl_pct 列改为纯数字, 方便 Excel/pandas 统计
"""

import asyncio
import csv
import json
import os
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime
from typing import Optional

from . import config
from .state import states
from .utils import log


# ─── 数据结构 ───────────────────────────────────────────────

@dataclass
class PendingCheck:
    """一条待回测的信号."""
    symbol: str
    alert_time: float            # Unix timestamp
    alert_price: float           # 报警时价格
    ret15_at_alert: float
    vol_mult_at_alert: float
    score2_at_alert: float
    btc_price_at_alert: float = 0.0   # 报警时 BTC 价格
    peak_price: float = 0.0           # 报警后观测到的最高价
    report_path: str = ""             # Markdown 报告的文件路径
    checked_minutes: list = field(default_factory=list)   # 已完成的检查点

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "PendingCheck":
        return cls(**d)


# ─── 持久化文件路径 ──────────────────────────────────────────
_PENDING_FILE = "backtest_pending.json"

# ─── 全局队列 ───────────────────────────────────────────────
_pending: list[PendingCheck] = []


# ─── 持久化 I/O ─────────────────────────────────────────────

def _save_pending() -> None:
    """将 _pending 队列序列化到 JSON 文件."""
    try:
        with open(_PENDING_FILE, "w", encoding="utf-8") as f:
            json.dump([pc.to_dict() for pc in _pending], f, ensure_ascii=False, indent=2)
    except Exception as e:
        log.warning(f"回测队列保存失败: {e}")


def _load_pending() -> None:
    """程序启动时从 JSON 文件恢复未完成的检查点."""
    global _pending
    if not os.path.exists(_PENDING_FILE):
        return
    try:
        with open(_PENDING_FILE, encoding="utf-8") as f:
            data = json.load(f)
        recovered = [PendingCheck.from_dict(d) for d in data]
        # 动态计算过期阈值，加上 1 小时的宽限期
        max_minutes = max(config.BACKTEST_CHECK_MINUTES)
        cutoff = time.time() - (max_minutes * 60 + 3600)
        recovered = [pc for pc in recovered if pc.alert_time > cutoff]
        _pending.extend(recovered)
        if recovered:
            log.info(f"回测: 恢复 {len(recovered)} 条未完成记录")
    except Exception as e:
        log.warning(f"回测队列恢复失败: {e}")


# ─── 公开接口 ───────────────────────────────────────────────

def register_alert(
    symbol: str,
    price: float,
    ret15: float,
    vol_mult: float,
    score2: float,
    report_path: str = "",
) -> None:
    """Layer3 报警触发时调用, 注册一条待回测记录."""
    btc_state = states.get("BTCUSDT")
    btc_price = btc_state.last_price if btc_state else 0.0

    _pending.append(PendingCheck(
        symbol=symbol,
        alert_time=time.time(),
        alert_price=price,
        ret15_at_alert=ret15,
        vol_mult_at_alert=vol_mult,
        score2_at_alert=score2,
        btc_price_at_alert=btc_price,
        peak_price=price,         # 初始峰值 = 入场价
        report_path=report_path,
    ))
    _save_pending()
    log.info(f"📋 回测注册: {symbol} @ {price:.8g}  BTC={btc_price:.2f}")


# ─── CSV 写入 ───────────────────────────────────────────────

def _ensure_csv_header() -> None:
    """首次写入时创建 CSV 并写表头."""
    filepath = config.BACKTEST_LOG_FILE
    if not os.path.exists(filepath):
        with open(filepath, "w", newline="", encoding="utf-8") as f:
            writer = csv.writer(f)
            writer.writerow([
                "alert_time", "symbol",
                "alert_price", "btc_price_at_alert",
                "ret15_at_alert_%", "vol_mult_at_alert", "score2_at_alert",
                "check_min", "check_price", "peak_price",
                "pnl_%",         # 纯数字, 方便统计
                "peak_gain_%",   # 期间最高浮盈
            ])


def _write_result(
    pc: PendingCheck,
    check_min: int,
    check_price: float,
) -> None:
    """将一条回测结果追加到 CSV."""
    _ensure_csv_header()
    pnl = (check_price / pc.alert_price - 1) * 100 if pc.alert_price > 0 else 0.0
    peak_gain = (pc.peak_price / pc.alert_price - 1) * 100 if pc.alert_price > 0 else 0.0
    alert_dt = datetime.fromtimestamp(pc.alert_time).strftime("%Y-%m-%d %H:%M:%S")

    with open(config.BACKTEST_LOG_FILE, "a", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow([
            alert_dt,
            pc.symbol,
            f"{pc.alert_price:.8g}",
            f"{pc.btc_price_at_alert:.2f}",
            f"{pc.ret15_at_alert * 100:.2f}",
            f"{pc.vol_mult_at_alert:.1f}",
            f"{pc.score2_at_alert:.2f}",
            f"{check_min}",
            f"{check_price:.8g}",
            f"{pc.peak_price:.8g}",
            f"{pnl:.2f}",
            f"{peak_gain:.2f}",
        ])

    emoji = "📈" if pnl > 0 else "📉"
    log.info(
        f"{emoji} 回测 {pc.symbol} +{check_min}m: "
        f"{pc.alert_price:.6g} → {check_price:.6g} ({pnl:+.2f}%)  "
        f"期间最高: {pc.peak_price:.6g} ({peak_gain:+.2f}%)"
    )

    # 追加到 Markdown 报告
    if pc.report_path and os.path.exists(pc.report_path):
        try:
            with open(pc.report_path, "a", encoding="utf-8") as rf:
                # 第一次检查时添加表头
                if len(pc.checked_minutes) == 0:
                    rf.write("\n---\n\n## ⏳ 自动回测追踪\n\n")
                    rf.write("| 检查点 | 较入场涨跌 | 期间最高涨幅 | 检查时价格 |\n")
                    rf.write("|---|---|---|---|\n")
                
                md_emoji = "📈" if pnl > 0 else ("📉" if pnl < 0 else "➖")
                rf.write(f"| +{check_min}m | {md_emoji} {pnl:+.2f}% | {peak_gain:+.2f}% | {check_price:.8g} |\n")
        except Exception as e:
            log.warning(f"附加回测结果到报告失败: {e}")


# ─── 后台协程 ────────────────────────────────────────────────

async def backtest_checker() -> None:
    """
    后台协程: 每 30 秒扫描一次 _pending 队列.
    - 更新期间最高价 (peak_price)
    - 在各检查点 (5m/15m/30m/60m) 记录价格和 PnL
    - 全部检查完成后从队列移除并更新持久化文件
    """
    _load_pending()   # 启动时恢复

    while True:
        await asyncio.sleep(30)
        now = time.time()
        still_pending: list[PendingCheck] = []
        changed = False

        for pc in _pending:
            elapsed_min = (now - pc.alert_time) / 60

            # 更新期间最高价
            state = states.get(pc.symbol)
            if state and state.last_price > pc.peak_price:
                pc.peak_price = state.last_price
                changed = True

            # 检查各时间点
            for check_min in config.BACKTEST_CHECK_MINUTES:
                if check_min in pc.checked_minutes:
                    continue
                if elapsed_min >= check_min:
                    if state and state.last_price > 0:
                        _write_result(pc, check_min, state.last_price)
                    pc.checked_minutes.append(check_min)
                    changed = True

            # 判断是否还需要留在队列
            all_done = len(pc.checked_minutes) >= len(config.BACKTEST_CHECK_MINUTES)
            max_check = max(config.BACKTEST_CHECK_MINUTES)
            timed_out = elapsed_min > max_check + 10  # 超时保护

            if not all_done and not timed_out:
                still_pending.append(pc)

        # 更新队列并持久化
        if changed or len(still_pending) != len(_pending):
            _pending.clear()
            _pending.extend(still_pending)
            _save_pending()
