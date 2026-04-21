"""
reporter.py — Markdown 趋势预警报告生成 (四层架构版)

生成路径: reports/YYYY-MM-DD/HHmm_SYMBOL.md

报告结构:
  1. TopM 列表 (全局横向对比)
  2. 触发币种详情表
  3. ✅ Layer3 过滤清单 (8 项全部打勾)
  4. 📊 Layer4 交易参考 (ATR 止损 / 止盈 / 支撑阻力 / BTC 趋势)
"""

import os
from datetime import datetime

from . import config
from .utils import format_pct, format_price, format_vol_mult, log


def generate_report(
    trigger_symbol: str,
    trigger_details: dict,
    top_m: list[tuple[str, float, float, dict]],
    l4_analysis: dict,
) -> str:
    """
    生成 Markdown 报告并写入文件.

    Args:
        trigger_symbol: 触发报警的 symbol
        trigger_details: 该 symbol 的完整 details (含 L1/L2/L3 数据)
        top_m: Layer2 TopM 列表 [(symbol, score1, score2, details), ...]
        l4_analysis: Layer4 分析结果 dict

    Returns:
        报告文件路径
    """
    now = datetime.now()

    # 构建报告目录
    date_dir = os.path.join(config.REPORT_DIR, now.strftime("%Y-%m-%d"))
    os.makedirs(date_dir, exist_ok=True)
    filename = f"{now.strftime('%H%M')}_{trigger_symbol}.md"
    filepath = os.path.join(date_dir, filename)

    # 构建报告内容
    report = _build_report(now, trigger_symbol, trigger_details, top_m, l4_analysis)

    with open(filepath, "w", encoding="utf-8") as f:
        f.write(report)

    log.info(f"报告已生成: {filepath}")
    return filepath


def _build_report(
    now: datetime,
    trigger_symbol: str,
    details: dict,
    top_m: list[tuple[str, float, float, dict]],
    l4: dict,
) -> str:
    """构建完整 Markdown 报告."""

    lines: list[str] = []
    price = l4.get("price", details.get("P_now", 0))

    # ─── 标题 ───
    lines.append("# 趋势预警报告\n")
    lines.append(f"**时间**：{now.strftime('%Y-%m-%d %H:%M')}  ")
    lines.append(f"**触发币种**：{trigger_symbol}  |  **当前价**：{format_price(price)}\n")
    lines.append("---\n")

    # ─── TopM 列表 ───
    lines.append("## TopM 列表\n")
    lines.append("| 排名 | Symbol | ret15 | vol_mult | struct | score2 |")
    lines.append("|------|--------|-------|----------|--------|--------|")
    for rank, (symbol, _s1, score2, d) in enumerate(top_m, 1):
        ret15_str = format_pct(d.get("ret15", 0))
        vol_str = format_vol_mult(d.get("vol_mult", 0))
        struct_str = f"{d.get('structure', 0):.2f}"
        marker = " ← 触发" if symbol == trigger_symbol else ""
        lines.append(
            f"| {rank} | {symbol} | {ret15_str} | {vol_str} | "
            f"{struct_str} | {score2:.2f} |{marker}"
        )
    lines.append("")
    lines.append("---\n")

    # ─── 触发币种详情 ───
    ret15 = details.get("ret15", 0)
    acc = details.get("acc", 0)
    range15 = details.get("range15", 0)
    vol_mult = details.get("vol_mult", 0)
    raw_pullback = details.get("raw_pullback", 0)
    structure = details.get("structure", 0)
    score1 = details.get("score1", 0)
    score2 = details.get("score2", 0)

    lines.append(f"## {trigger_symbol} 详情\n")
    lines.append("| 指标 | 值 |")
    lines.append("|------|-----|")
    lines.append(f"| 当前价 | {format_price(price)} |")
    lines.append(f"| ret15 | {format_pct(ret15)} |")
    lines.append(f"| acc（加速度）| {format_pct(acc)} |")
    lines.append(f"| range15 | {format_pct(range15)} |")
    lines.append(f"| vol_mult | {format_vol_mult(vol_mult)} |")
    lines.append(f"| 回撤深度 | {raw_pullback * 100:.1f}% |")
    lines.append(f"| 结构得分 | {structure:.2f}（HH/HL 比例）|")
    lines.append(f"| score1 | {score1:.4f} |")
    lines.append(f"| score2 | {score2:.4f} |")
    lines.append("")
    lines.append("---\n")

    # ─── Layer3 8 项过滤清单 ───
    btc_ret15_val = l4.get("btc_trend", {}).get("btc_price", 0)
    # 重新从 L3 config 计算 btc_ret15
    from .scorer import get_btc_ret15
    btc_ret15 = get_btc_ret15()

    lines.append("## ✅ Layer3 过滤清单（全部通过）\n")
    lines.append("| # | 检查项 | 当前值 | 阈值 | 状态 |")
    lines.append("|---|--------|--------|------|------|")

    # 1. ret15 范围
    ret15_ok = config.L3_RET15_MIN <= ret15 <= config.L3_RET15_MAX
    lines.append(
        f"| 1 | ret15 范围 | {ret15*100:.2f}% | "
        f"{config.L3_RET15_MIN*100:.1f}%~{config.L3_RET15_MAX*100:.1f}% | "
        f"{'✅' if ret15_ok else '❌'} |"
    )

    # 2. vol_mult 范围
    vol_ok = config.L3_VOL_MULT_MIN <= vol_mult <= config.L3_VOL_MULT_MAX
    lines.append(
        f"| 2 | vol_mult 范围 | {vol_mult:.1f}× | "
        f"{config.L3_VOL_MULT_MIN:.1f}×~{config.L3_VOL_MULT_MAX:.1f}× | "
        f"{'✅' if vol_ok else '❌'} |"
    )

    # 3. 加速度
    acc_ok = acc > config.L3_ACC_MIN
    lines.append(
        f"| 3 | 加速度 acc > 0 | {format_pct(acc)} | "
        f"> {config.L3_ACC_MIN*100:.0f}% | "
        f"{'✅' if acc_ok else '❌'} |"
    )

    # 4. 结构得分
    struct_ok = structure >= config.L3_STRUCTURE_MIN
    lines.append(
        f"| 4 | 结构得分 | {structure:.2f} | "
        f"≥ {config.L3_STRUCTURE_MIN} | "
        f"{'✅' if struct_ok else '❌'} |"
    )

    # 5. 回撤深度
    pb_ok = raw_pullback < config.L3_PULLBACK_MAX
    lines.append(
        f"| 5 | 回撤深度 | {raw_pullback*100:.1f}% | "
        f"< {config.L3_PULLBACK_MAX*100:.0f}% | "
        f"{'✅' if pb_ok else '❌'} |"
    )

    # 6. score2
    s2_ok = score2 >= config.L3_SCORE2_MIN
    lines.append(
        f"| 6 | score2 | {score2:.2f} | "
        f"≥ {config.L3_SCORE2_MIN} | "
        f"{'✅' if s2_ok else '❌'} |"
    )

    # 7. BTC 大盘
    btc_ok = btc_ret15 >= config.L3_BTC_RET15_MIN
    lines.append(
        f"| 7 | BTC 大盘 | {btc_ret15*100:.2f}% | "
        f"≥ {config.L3_BTC_RET15_MIN*100:.1f}% | "
        f"{'✅' if btc_ok else '❌'} |"
    )

    # 8. 板块联动 (计算 TopM 中满足条件的个数)
    alert_count = sum(
        1 for _, _, _s2, d in top_m
        if (d.get("ret15", 0) >= config.L3_RET15_MIN
            and d.get("vol_mult", 0) >= config.L3_VOL_MULT_MIN
            and _s2 >= config.L3_SCORE2_MIN)
    )
    linkage_ok = alert_count <= config.L3_MAX_ALERTS
    lines.append(
        f"| 8 | 板块联动 | {alert_count}个达标 | "
        f"≤ {config.L3_MAX_ALERTS}个 | "
        f"{'✅' if linkage_ok else '❌'} |"
    )

    lines.append("")
    lines.append("---\n")

    # ─── Layer4 交易参考 ───
    atr = l4.get("atr", 0)
    sl = l4.get("stop_loss", {})
    tp = l4.get("take_profit", {})
    swing = l4.get("swing", {})
    btc_trend = l4.get("btc_trend", {})
    vol_confirm = l4.get("vol_price_confirm", {})
    wave = l4.get("wave_position", {})

    lines.append("## 📊 Layer4 交易参考\n")
    lines.append("| 指标 | 价格 / 值 | 说明 |")
    lines.append("|------|-----------|------|")
    lines.append(f"| 当前价 | {format_price(price)} | — |")
    lines.append(
        f"| 🛑 止损价 | {format_price(sl.get('stop_loss', 0))} | "
        f"{sl.get('method', '')} (ATR×{config.L4_ATR_SL_MULT}) |"
    )
    lines.append(
        f"| 🎯 止盈目标1 | {format_price(tp.get('tp1', 0))} | "
        f"R:R = {config.L4_RR_RATIO}:1 ({tp.get('tp1_pct', 0):+.2f}%) |"
    )
    lines.append(
        f"| 🎯 止盈目标2 | {format_price(tp.get('tp2', 0))} | "
        f"近期阻力位 ({tp.get('tp2_pct', 0):+.2f}%) |"
    )
    lines.append(
        f"| 📍 关键支撑 | {format_price(swing.get('support', 0))} | "
        f"近{config.L4_SWING_LOOKBACK}根K线摆动低点 |"
    )
    lines.append(
        f"| 📍 近期阻力 | {format_price(swing.get('resistance', 0))} | "
        f"近{config.L4_SWING_LOOKBACK}根K线摆动高点 |"
    )
    lines.append(
        f"| ATR({config.L4_ATR_PERIOD}) | {format_price(atr)} | "
        f"波动率参考, 止损距离 {sl.get('stop_loss_pct', 0):.2f}% |"
    )
    lines.append(
        f"| BTC 趋势 | {btc_trend.get('emoji', '⚪')} {btc_trend.get('trend', '未知')} | "
        f"BTC={format_price(btc_trend.get('btc_price', 0))} "
        f"SMA{config.L4_BTC_EMA_PERIOD}={format_price(btc_trend.get('btc_ema', 0))} |"
    )
    lines.append(
        f"| 量价确认 | {vol_confirm.get('emoji', '⚪')} | "
        f"{vol_confirm.get('desc', '')} |"
    )
    lines.append(
        f"| 波浪位置 | {wave.get('position', '未知')} | "
        f"{wave.get('desc', '')} |"
    )

    lines.append("")
    lines.append("---\n")

    # ─── 分析总结 ───
    lines.append("**为什么入选**：")
    reasons = []
    if vol_mult >= 2.0:
        reasons.append(f"量能放大 {vol_mult:.1f}x")
    if acc > 0:
        reasons.append("价格加速上涨")
    if structure >= 0.5:
        reasons.append(f"近 15m 结构完整 (HH/HL = {structure:.2f})")
    if raw_pullback < 0.2:
        reasons.append(f"回撤仅 {raw_pullback*100:.1f}%, 趋势耐力强")
    if vol_confirm.get("confirmed"):
        reasons.append("量价配合")
    lines.append("、".join(reasons) if reasons else "综合得分达标")
    lines.append("")

    # ─── 操作建议 ───
    lines.append("**操作建议**：")
    lines.append(
        f"- **限价买入**：在支撑位 {format_price(swing.get('support', 0))} "
        f"附近挂限价单，不追涨"
    )
    lines.append(
        f"- **止损**：跌破 {format_price(sl.get('stop_loss', 0))} 立即止损 "
        f"(亏损约 {sl.get('stop_loss_pct', 0):.2f}%)"
    )
    lines.append(
        f"- **止盈**：第一目标 {format_price(tp.get('tp1', 0))} "
        f"({tp.get('tp1_pct', 0):+.2f}%)，"
        f"第二目标 {format_price(tp.get('tp2', 0))} "
        f"({tp.get('tp2_pct', 0):+.2f}%)"
    )
    if not vol_confirm.get("confirmed"):
        lines.append(f"- ⚠️ **注意**：{vol_confirm.get('desc', '量价不一致')}，需谨慎")
    lines.append("")

    return "\n".join(lines)
