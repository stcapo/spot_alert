"""
config.py — 全局常量与可调参数
所有魔法数字集中在此，方便后续回测调参。
"""

# ─── 交易对筛选 ─────────────────────────────────────────────
MIN_QUOTE_VOLUME_24H = 1_000_000   # USDT, 24h 最低成交额门槛
UNIVERSE_REFRESH_INTERVAL = 3600   # 秒, 每隔多久重新拉取交易对列表

# ─── Layer1 粗筛 ────────────────────────────────────────────
TOP_N = 30                         # Layer1 保留数量
SCORE1_W_RET15  = 1.0
SCORE1_W_ACC    = 1.5              # 提高加速度权重
SCORE1_W_RANGE  = -0.5

# ─── Layer2 精筛 ────────────────────────────────────────────
TOP_M = 10                          # Layer2 最终报警数量
SCORE2_W_SCORE1     = 0.6
SCORE2_W_VOL_MULT   = 1.0          # 提高放量权重
SCORE2_W_STRUCTURE  = 0.5
SCORE2_W_PULLBACK   = -0.4
VOL_MULT_CAP        = 5.0          # clip 上限, 防止极端值主导评分

# ─── 触发阈值 ───────────────────────────────────────────────
ALERT_RET15_MIN     = 0.015        # 15min 涨幅 >= 1.5%
ALERT_VOL_MULT_MIN  = 2.5          # 放量倍数 >= 2x
ALERT_SCORE2_MIN    = 0.5          # score2 最低分（可回测后调整）

# ─── Layer3 精选过滤 ────────────────────────────────────────
L3_RET15_MIN        = 0.015        # 15min 涨幅 >= 1.5%
L3_RET15_MAX        = 0.04         # 15min 涨幅 <= 4%（超过则追高风险大）
L3_VOL_MULT_MIN     = 2.0          # 放量倍数 >= 2×
L3_VOL_MULT_MAX     = 5.0          # 放量倍数 <= 5×（超过可能是尖顶）
L3_ACC_MIN          = 0.0          # 加速度 > 0
L3_STRUCTURE_MIN    = 0.5          # 结构得分 >= 0.5
L3_PULLBACK_MAX     = 0.3          # 回撤深度 < 30%（原始 pullback，非 deep_pullback）
L3_SCORE2_MIN       = 0.6          # score2 >= 0.6
L3_BTC_RET15_MIN    = -0.015       # BTC 15min 跌幅不超过 -1.5%
L3_MAX_ALERTS       = 2            # TopM 中最多 2 个同时报警才算个币 Alpha

# ─── Layer4 交易分析 ─────────────────────────────────────────
L4_ATR_PERIOD       = 14           # ATR 计算周期
L4_ATR_SL_MULT      = 1.5          # 止损 = 入场价 - ATR × 此倍数
L4_RR_RATIO         = 2.0          # 风报比, 止盈 = 入场价 + 风险 × 此倍数
L4_SWING_LOOKBACK   = 30           # 摆动高低点回看根数
L4_BTC_EMA_PERIOD   = 20           # BTC 趋势判断 EMA/SMA 周期

# ─── 冷却 ───────────────────────────────────────────────────
COOLDOWN_MINUTES    = 20           # 同币触发后多少分钟内不重复报警

# ─── 环形缓冲区大小 ─────────────────────────────────────────
PRICE_RING_SIZE     = 16           # 覆盖 15min（每分钟采样 1 次）
KLINE_RING_SIZE     = 200          # 覆盖约 3h 的 1m K 线

# ─── 黑名单（稳定币对 + 杠杆代币后缀）─────────────────────
BLACKLIST_SUFFIXES = [
    "UPUSDT", "DOWNUSDT", "3LUSDT", "3SUSDT",
    "BULLUSDT", "BEARUSDT",
]
BLACKLIST_SYMBOLS = {
    "USDCUSDT", "BUSDUSDT", "TUSDUSDT", "USDPUSDT",
    "FDUSDUSDT", "EURUSDT", "GBPUSDT",
}

# ─── Binance 端点 ──────────────────────────────────────────
REST_BASE_URL = "https://api.binance.com"
WS_URL = "wss://stream.binance.com:9443/ws"

# ─── 日志 ───────────────────────────────────────────────────
LOG_LEVEL = "INFO"
LOG_DIR = "logs"
REPORT_DIR = "reports"

# ─── 回测 ───────────────────────────────────────────────────
BACKTEST_CHECK_MINUTES = [1, 2, 3, 5, 10, 15, 20, 25, 30, 45, 60, 240, 480]  # 报警后在各分钟节点自动检查价格 (240=4h, 480=8h)
BACKTEST_LOG_FILE = "backtest_results.csv"
