"""
scorer.py — 四层打分: Layer1 粗筛 + Layer2 精筛 + Layer3 严格过滤 + Layer4 交易分析

Layer1: 每分钟对全 universe 按 ret15/加速度/波动范围 打分, 取 TopN
Layer2: 对 TopN 用 vol_mult/回撤/结构确认进一步精筛, 取 TopM
Layer3: 对 TopM 做严格多维度过滤, 8 项全部通过才触发报警+报告
Layer4: 对 Layer3 通过的标的, 计算 ATR 止损/止盈/支撑/阻力等交易参考
"""

import time
from statistics import mean

from . import config
from .state import SymbolState, states
from .utils import log


# ─── Layer 1 粗筛 ──────────────────────────────────────────


def score_layer1() -> list[tuple[str, float, dict]]:
    """
    全 universe 粗筛.

    Returns:
        按 score1 降序排列的 Top N, 每项为 (symbol, score1, features)
        features 包含 ret15, acc, range15 等中间值供 Layer2 和报告使用
    """
    scored: list[tuple[str, float, dict]] = []

    for symbol, state in states.items():
        # 过滤: 24h 成交额不足
        if state.quote_volume_24h < config.MIN_QUOTE_VOLUME_24H:
            continue
        # 过滤: 数据不足 16 个点
        if len(state.price_ring) < config.PRICE_RING_SIZE:
            continue

        prices = list(state.price_ring)

        P_now = prices[-1]
        P_5m = prices[-6]      # 5 分钟前
        P_10m = prices[-11]    # 10 分钟前
        P_15m = prices[0]      # 15 分钟前（最旧）

        # 安全检查: 价格不为 0
        if P_15m <= 0 or P_5m <= 0 or P_10m <= 0 or P_now <= 0:
            continue

        ret15 = P_now / P_15m - 1
        ret5 = P_now / P_5m - 1
        ret5_prev = P_5m / P_10m - 1
        acc = ret5 - ret5_prev                       # 加速度
        range15 = max(prices) / min(prices) - 1      # 波动范围

        score1 = (
            config.SCORE1_W_RET15 * ret15
            + config.SCORE1_W_ACC * acc
            + config.SCORE1_W_RANGE * range15
        )

        features = {
            "ret15": ret15,
            "ret5": ret5,
            "ret5_prev": ret5_prev,
            "acc": acc,
            "range15": range15,
            "P_now": P_now,
            "P_5m": P_5m,
            "P_10m": P_10m,
            "P_15m": P_15m,
        }

        scored.append((symbol, score1, features))

    # 降序排列, 取 TopN
    scored.sort(key=lambda x: x[1], reverse=True)
    return scored[: config.TOP_N]


# ─── Layer 2 精筛 ──────────────────────────────────────────


def _calc_vol_mult(state: SymbolState) -> float:
    """计算放量倍数: 近15根K线成交量 / 3h平均15根窗口成交量."""
    klines = list(state.kline_ring)
    if len(klines) < 15:
        return 1.0

    vol15 = sum(k["v"] for k in klines[-15:])

    # 3h 内每个 15 根窗口的 vol15 滚动平均
    windows = [
        sum(k["v"] for k in klines[i : i + 15])
        for i in range(len(klines) - 15)
    ]
    avg_vol15_3h = mean(windows) if windows else vol15
    vol_mult = vol15 / avg_vol15_3h if avg_vol15_3h > 0 else 1.0
    return vol_mult


def _calc_pullback(state: SymbolState) -> tuple[float, float]:
    """
    计算回撤深度.

    Returns:
        (deep_pullback, raw_pullback):
          raw_pullback ∈ [0, 1]: 峰值到峰后最低点的回撤比例 (用于 L3 过滤 + 报告显示)
          deep_pullback: max(0, raw_pullback - 0.3), 超过 30% 才计惩罚 (用于 score2)
    """
    klines = list(state.kline_ring)
    if len(klines) < 15:
        return 0.0, 0.0

    recent = klines[-15:]
    peak = max(k["h"] for k in recent)

    # 找到 peak 所在的 index
    peak_idx = next(i for i, k in enumerate(recent) if k["h"] == peak)
    # peak 之后的最低点
    after_peak = recent[peak_idx:]
    trough_after_peak = min(k["l"] for k in after_peak) if after_peak else peak

    move = peak - recent[0]["o"]    # 本段涨幅
    raw_pullback = (peak - trough_after_peak) / move if move > 0 else 0.0
    raw_pullback = max(0.0, raw_pullback)
    deep_pullback = max(0.0, raw_pullback - 0.3)  # 超过 30% 才计惩罚
    return deep_pullback, raw_pullback


def _calc_structure(state: SymbolState) -> float:
    """
    结构确认: HH/HL (高点抬高 + 低点抬高) 归一化到 [0, 1].
    """
    klines = list(state.kline_ring)
    if len(klines) < 15:
        return 0.0

    recent = klines[-15:]
    highs = [k["h"] for k in recent]
    lows = [k["l"] for k in recent]

    hh = sum(1 for i in range(1, len(highs)) if highs[i] > highs[i - 1])
    hl = sum(1 for i in range(1, len(lows)) if lows[i] > lows[i - 1])
    structure = (hh + hl) / (2 * (len(recent) - 1))
    return structure


def score_layer2(
    top_n: list[tuple[str, float, dict]],
) -> list[tuple[str, float, float, dict]]:
    """
    对 Layer1 TopN 进行精筛.

    Args:
        top_n: Layer1 输出, 每项为 (symbol, score1, features)

    Returns:
        按 score2 降序排列的 Top M, 每项为 (symbol, score1, score2, details)
        details 包含 Layer1 features + Layer2 计算的 vol_mult, pullback, structure 等
    """
    scored: list[tuple[str, float, float, dict]] = []

    for symbol, score1, features in top_n:
        state = states.get(symbol)
        if state is None:
            continue
        # 要求至少 30 根已完结 K 线
        if len(state.kline_ring) < 30:
            continue

        vol_mult = _calc_vol_mult(state)
        vol_mult_clipped = min(vol_mult, config.VOL_MULT_CAP)
        deep_pullback, raw_pullback = _calc_pullback(state)
        structure = _calc_structure(state)

        score2 = (
            config.SCORE2_W_SCORE1 * score1
            + config.SCORE2_W_VOL_MULT * vol_mult_clipped
            + config.SCORE2_W_STRUCTURE * structure
            + config.SCORE2_W_PULLBACK * deep_pullback
        )

        details = {
            **features,
            "vol_mult": vol_mult,
            "vol_mult_clipped": vol_mult_clipped,
            "deep_pullback": deep_pullback,
            "raw_pullback": raw_pullback,
            "structure": structure,
            "score1": score1,
            "score2": score2,
        }

        scored.append((symbol, score1, score2, details))

    scored.sort(key=lambda x: x[2], reverse=True)
    return scored[: config.TOP_M]


# ─── 触发判断 ──────────────────────────────────────────────


def should_alert(
    symbol: str,
    state: SymbolState,
    score1: float,
    score2: float,
    ret15: float,
    vol_mult: float,
) -> bool:
    """
    判断是否应该触发报警.
    检查: 冷却时间、ret15 阈值、vol_mult 阈值、score2 阈值、信号去重
    """
    now = time.time()

    # 冷却中
    if now < state.cooldown_until:
        return False

    # 阈值检查
    if ret15 < config.ALERT_RET15_MIN:
        return False
    if vol_mult < config.ALERT_VOL_MULT_MIN:
        return False
    if score2 < config.ALERT_SCORE2_MIN:
        return False

    # 信号去重
    sig_hash = f"{symbol}:{ret15:.4f}:{vol_mult:.2f}"
    if sig_hash == state.last_alert_hash:
        return False

    # 更新状态
    state.last_alert_hash = sig_hash
    state.cooldown_until = now + config.COOLDOWN_MINUTES * 60
    return True


# ─── Layer 3 精选过滤 ──────────────────────────────────────


def get_btc_ret15() -> float:
    """获取 BTCUSDT 的 15 分钟涨跌幅, 用于判断大盘环境."""
    btc_state = states.get("BTCUSDT")
    if btc_state is None or len(btc_state.price_ring) < config.PRICE_RING_SIZE:
        return 0.0  # 数据不足时假设中性
    prices = list(btc_state.price_ring)
    if prices[0] <= 0:
        return 0.0
    return prices[-1] / prices[0] - 1


def filter_layer3(
    top_m: list[tuple[str, float, float, dict]],
) -> tuple[list[tuple[str, float, float, dict, list[str]]], list[tuple[str, float, float, dict, list[str]]]]:
    """
    对 Layer2 TopM 做 Layer3 严格过滤.

    8 项检查全部通过才能进入 passed 列表, 触发报警+报告.
    任意一项未通过即进入 failed 列表, 仅输出到 log.

    Returns:
        (passed, failed):
          passed = 全部检查通过的币 → 触发报警+报告
          failed = 至少一项未通过的币 → 仅输出到 log
        每项格式: (symbol, score1, score2, details, fail_reasons)
        passed 的 fail_reasons 为空列表
    """
    btc_ret15 = get_btc_ret15()
    btc_ok = btc_ret15 >= config.L3_BTC_RET15_MIN

    # 先统计有多少个币满足基本报警条件（判断板块联动）
    potential_alerts = 0
    for _sym, _s1, _s2, d in top_m:
        ret15 = d.get("ret15", 0)
        vol_mult = d.get("vol_mult", 0)
        if (ret15 >= config.L3_RET15_MIN
                and vol_mult >= config.L3_VOL_MULT_MIN
                and _s2 >= config.L3_SCORE2_MIN):
            potential_alerts += 1

    sector_linkage = potential_alerts > config.L3_MAX_ALERTS

    passed: list[tuple[str, float, float, dict, list[str]]] = []
    failed: list[tuple[str, float, float, dict, list[str]]] = []

    for symbol, s1, s2, details in top_m:
        fails: list[str] = []

        ret15 = details.get("ret15", 0)
        vol_mult = details.get("vol_mult", 0)
        acc = details.get("acc", 0)
        structure = details.get("structure", 0)
        raw_pullback = details.get("raw_pullback", 0)

        # ─── 8 项检查 (全部通过才放行) ───
        if ret15 < config.L3_RET15_MIN:
            fails.append(f"ret15={ret15*100:.2f}% < {config.L3_RET15_MIN*100:.1f}%")
        if ret15 > config.L3_RET15_MAX:
            fails.append(f"ret15={ret15*100:.2f}% > {config.L3_RET15_MAX*100:.1f}% (追高)")

        if vol_mult < config.L3_VOL_MULT_MIN:
            fails.append(f"vol={vol_mult:.1f}× < {config.L3_VOL_MULT_MIN:.1f}×")
        if vol_mult > config.L3_VOL_MULT_MAX:
            fails.append(f"vol={vol_mult:.1f}× > {config.L3_VOL_MULT_MAX:.1f}× (尖顶)")

        if acc <= config.L3_ACC_MIN:
            fails.append(f"acc={acc*100:.2f}% ≤ 0 (减速)")

        if structure < config.L3_STRUCTURE_MIN:
            fails.append(f"struct={structure:.2f} < {config.L3_STRUCTURE_MIN}")

        if raw_pullback >= config.L3_PULLBACK_MAX:
            fails.append(f"pullback={raw_pullback*100:.1f}% ≥ {config.L3_PULLBACK_MAX*100:.0f}%")

        if s2 < config.L3_SCORE2_MIN:
            fails.append(f"score2={s2:.2f} < {config.L3_SCORE2_MIN}")

        if not btc_ok:
            fails.append(f"BTC暴跌 ret15={btc_ret15*100:.2f}%")

        if sector_linkage:
            fails.append(f"板块联动({potential_alerts}个同时达标)")

        # ▸▸▸ 全部通过才放行 ◂◂◂
        if not fails:
            passed.append((symbol, s1, s2, details, []))
        else:
            failed.append((symbol, s1, s2, details, fails))

    return passed, failed


# ─── Layer 4 交易分析 ──────────────────────────────────────


def _calc_atr(state: SymbolState, period: int = 14) -> float:
    """计算 ATR (Average True Range)."""
    klines = list(state.kline_ring)
    if len(klines) < period + 1:
        return 0.0

    trs: list[float] = []
    for i in range(-period, 0):
        h = klines[i]["h"]
        l = klines[i]["l"]
        prev_c = klines[i - 1]["c"]
        tr = max(h - l, abs(h - prev_c), abs(l - prev_c))
        trs.append(tr)

    return sum(trs) / len(trs) if trs else 0.0


def _find_swing_levels(state: SymbolState, lookback: int = 30) -> dict:
    """
    从近 N 根 K 线中识别摆动高低点, 得出支撑位和阻力位.

    Returns:
        dict with keys: support, resistance, all_supports, all_resistances
    """
    klines = list(state.kline_ring)
    actual_lookback = min(lookback, len(klines))
    if actual_lookback < 5:
        p = state.last_price or 0.0
        return {
            "support": p, "resistance": p,
            "all_supports": [], "all_resistances": [],
        }

    recent = klines[-actual_lookback:]
    current_price = recent[-1]["c"]

    # 找摆动高点和低点 (3-bar pivot)
    swing_highs: list[float] = []
    swing_lows: list[float] = []
    for i in range(1, len(recent) - 1):
        if recent[i]["h"] > recent[i - 1]["h"] and recent[i]["h"] > recent[i + 1]["h"]:
            swing_highs.append(recent[i]["h"])
        if recent[i]["l"] < recent[i - 1]["l"] and recent[i]["l"] < recent[i + 1]["l"]:
            swing_lows.append(recent[i]["l"])

    # 支撑 = 当前价下方最近的摆动低点
    supports = sorted([s for s in swing_lows if s < current_price], reverse=True)
    # 阻力 = 当前价上方最近的摆动高点
    resistances = sorted([r for r in swing_highs if r > current_price])

    # 兜底
    fallback_low = min(k["l"] for k in recent)
    fallback_high = max(k["h"] for k in recent)

    return {
        "support": supports[0] if supports else fallback_low,
        "resistance": resistances[0] if resistances else fallback_high,
        "all_supports": supports[:3],
        "all_resistances": resistances[:3],
    }


def _calc_stop_loss(
    price: float, atr: float, support: float, atr_mult: float = 1.5,
) -> dict:
    """
    综合 ATR + 支撑位计算止损价.
    取两者中较高的 (更保守的止损, 即亏损更小的那个).
    """
    if atr <= 0 or price <= 0:
        return {"stop_loss": 0.0, "stop_loss_pct": 0.0, "method": "无数据"}

    atr_sl = price - atr * atr_mult
    support_sl = support - atr * 0.2   # 支撑位再往下留一点安全边际

    sl = max(atr_sl, support_sl)
    sl = max(sl, 0.0)  # 防止负价格
    sl_pct = (price - sl) / price * 100 if price > 0 else 0.0

    method = "ATR动态止损" if atr_sl >= support_sl else "关键支撑位下方"
    return {
        "stop_loss": sl,
        "stop_loss_pct": sl_pct,
        "atr_stop": atr_sl,
        "support_stop": support_sl,
        "method": method,
    }


def _calc_take_profit(
    price: float, stop_loss: float,
    resistance: float, rr_ratio: float = 2.0,
) -> dict:
    """
    基于 R:R 风报比 + 阻力位计算止盈目标.

    tp1 = 保守目标 (R:R 和阻力位中较近的)
    tp2 = 激进目标 (R:R 和阻力位中较远的)
    """
    risk = price - stop_loss if stop_loss > 0 else 0.0
    rr_tp = price + risk * rr_ratio if risk > 0 else price

    if resistance > price:
        tp1 = min(rr_tp, resistance)
        tp2 = max(rr_tp, resistance)
    else:
        tp1 = rr_tp
        tp2 = rr_tp

    return {
        "tp1": tp1,
        "tp1_pct": (tp1 - price) / price * 100 if price > 0 else 0.0,
        "tp2": tp2,
        "tp2_pct": (tp2 - price) / price * 100 if price > 0 else 0.0,
        "rr_target": rr_tp,
        "resistance_target": resistance,
    }


def _calc_btc_trend(period: int = 20) -> dict:
    """判断 BTC 大盘趋势 (基于 SMA + 短期动量)."""
    btc_state = states.get("BTCUSDT")
    if btc_state is None or len(btc_state.kline_ring) < period:
        return {"trend": "未知", "emoji": "⚪", "above_ema": False,
                "btc_price": 0.0, "btc_ema": 0.0}

    klines = list(btc_state.kline_ring)
    closes = [k["c"] for k in klines[-period:]]
    sma = sum(closes) / len(closes)
    current = closes[-1]

    above = current > sma
    ret5 = (current / closes[-6] - 1) if len(closes) >= 6 else 0.0

    if above and ret5 > 0:
        trend, emoji = "多头", "🟢"
    elif above:
        trend, emoji = "中性偏多", "🟡"
    elif ret5 < -0.01:
        trend, emoji = "空头", "🔴"
    else:
        trend, emoji = "中性偏空", "🟡"

    return {
        "trend": trend, "emoji": emoji, "above_ema": above,
        "btc_price": current, "btc_ema": sma,
    }


def _check_vol_price_confirm(state: SymbolState) -> dict:
    """量价配合验证: 上涨是否伴随放量."""
    klines = list(state.kline_ring)
    if len(klines) < 10:
        return {"confirmed": True, "desc": "数据不足", "emoji": "⚪"}

    recent = klines[-10:]
    price_up = recent[-1]["c"] > recent[0]["c"]
    vol_recent = sum(k["v"] for k in recent[-5:])
    vol_earlier = sum(k["v"] for k in recent[:5])
    vol_up = vol_recent > vol_earlier

    if price_up and vol_up:
        return {"confirmed": True, "desc": "放量上涨, 量价配合", "emoji": "✅"}
    elif price_up and not vol_up:
        return {"confirmed": False, "desc": "价升量缩, 量价背离", "emoji": "⚠️"}
    elif not price_up and vol_up:
        return {"confirmed": False, "desc": "放量下跌, 空方主导", "emoji": "🔴"}
    else:
        return {"confirmed": True, "desc": "缩量横盘", "emoji": "⚪"}


def _estimate_wave_position(state: SymbolState) -> dict:
    """
    简化版波浪位置估计: 通过摆动点判断当前处于推动浪还是调整浪.
    """
    klines = list(state.kline_ring)
    if len(klines) < 30:
        return {"position": "未知", "desc": "数据不足"}

    recent = klines[-30:]

    # 分为 5 段, 检查推动浪特征 (1↑ 2↓ 3↑ 4↓ 5↑)
    seg_len = len(recent) // 5
    if seg_len < 1:
        return {"position": "未知", "desc": "数据不足"}

    segments = []
    for i in range(5):
        start = i * seg_len
        end = start + seg_len if i < 4 else len(recent)
        seg = recent[start:end]
        if seg:
            segments.append({
                "high": max(k["h"] for k in seg),
                "low": min(k["l"] for k in seg),
                "close": seg[-1]["c"],
                "open": seg[0]["o"],
            })

    if len(segments) < 5:
        return {"position": "未知", "desc": "数据不足"}

    # 判断: 最近段创新高 + close 上升 → 推动浪
    if (segments[-1]["high"] > segments[-3]["high"]
            and segments[-1]["close"] > segments[-2]["close"]):
        return {"position": "推动浪 (3浪或5浪)", "desc": "价格创新高, 趋势延续中"}
    elif segments[-1]["close"] < segments[-2]["close"]:
        return {"position": "调整浪", "desc": "价格回落, 可能进入调整"}
    else:
        return {"position": "推动浪初期", "desc": "可能处于1浪或3浪起点"}


def analyze_layer4(details: dict, state: SymbolState) -> dict:
    """
    Layer4 综合分析: 止盈止损 + 技术面参考.
    此层不做淘汰过滤, 仅为通过 Layer3 的标的提供交易决策信息.

    Returns:
        dict 包含 atr, swing, stop_loss, take_profit, btc_trend 等
    """
    price = state.last_price

    atr = _calc_atr(state, config.L4_ATR_PERIOD)
    swing = _find_swing_levels(state, config.L4_SWING_LOOKBACK)
    sl_info = _calc_stop_loss(price, atr, swing["support"], config.L4_ATR_SL_MULT)
    tp_info = _calc_take_profit(price, sl_info["stop_loss"],
                                swing["resistance"], config.L4_RR_RATIO)
    btc_trend = _calc_btc_trend(config.L4_BTC_EMA_PERIOD)
    vol_confirm = _check_vol_price_confirm(state)
    wave = _estimate_wave_position(state)

    return {
        "price": price,
        "atr": atr,
        "swing": swing,
        "stop_loss": sl_info,
        "take_profit": tp_info,
        "btc_trend": btc_trend,
        "vol_price_confirm": vol_confirm,
        "wave_position": wave,
    }
