# Binance Spot USDT 趋势预警助手 — 开发指南

> 本文件是面向 LLM 的完整开发规格，覆盖架构决策、数据流、算法细节与实现顺序。
> 请严格按照 Phase 顺序推进，每个 Phase 独立可运行、可验证。

---

## 项目概述

**目标**：实时监控 Binance Spot 全市场 `*USDT` 交易对，用 15 分钟滑动窗口筛出"趋势启动信号最强"的 Top 3~5 个币，触发 Windows Toast 通知并在本地生成 Markdown 复盘报告。

**技术栈**：Python 3.11+，`websockets`，`aiohttp`，`asyncio`

**不做的事（MVP 范围外）**：
- 自动下单
- 期货/永续合约指标（OI、Funding Rate、清算数据）

---

## 目录结构

```
spot_alert/
├── CLAUDE.md                  # 本文件
├── main.py                    # 入口：启动所有协程
├── config.py                  # 全局常量与可调参数
├── exchange.py                # Binance REST + WebSocket 接入层
├── state.py                   # 内存状态：每个 symbol 的环形缓冲区
├── scorer.py                  # Layer1 粗筛 + Layer2 精筛算法
├── notifier.py                # Windows Toast（BurntToast）+ 冷却逻辑
├── reporter.py                # Markdown 报告生成
├── utils.py                   # 日志、黑名单、辅助函数
└── reports/
    └── YYYY-MM-DD/
        └── HHmm_SYMBOL.md
```

---

## config.py — 全局参数（所有魔法数字集中在此）

```python
# 交易对筛选
MIN_QUOTE_VOLUME_24H = 1_000_000   # USDT，24h 最低成交额门槛
UNIVERSE_REFRESH_INTERVAL = 3600   # 秒，每隔多久重新拉取交易对列表

# 粗筛
TOP_N = 30                         # Layer1 保留数量
SCORE1_W_RET15  = 1.0
SCORE1_W_ACC    = 1.0
SCORE1_W_RANGE  = -0.5

# 精筛
TOP_M = 5                          # Layer2 最终报警数量
SCORE2_W_SCORE1     = 0.6
SCORE2_W_VOL_MULT   = 0.7
SCORE2_W_STRUCTURE  = 0.5
SCORE2_W_PULLBACK   = -0.4
VOL_MULT_CAP        = 5.0          # clip 上限，防止极端值主导评分

# 触发阈值
ALERT_RET15_MIN     = 0.015        # 15min 涨幅 >= 1.5%
ALERT_VOL_MULT_MIN  = 2.0          # 放量倍数 >= 2x
ALERT_SCORE2_MIN    = 0.5          # score2 最低分（可回测后调整）

# 冷却
COOLDOWN_MINUTES    = 20           # 同币触发后多少分钟内不重复报警

# 环形缓冲区大小
PRICE_RING_SIZE     = 16           # 覆盖 15min（每分钟采样 1 次）
KLINE_RING_SIZE     = 200          # 覆盖约 3h 的 1m K 线

# 黑名单（稳定币对 + 杠杆代币后缀）
BLACKLIST_SUFFIXES  = ["UPUSDT", "DOWNUSDT", "3LUSDT", "3SUSDT",
                        "BULLUSDT", "BEARUSDT"]
BLACKLIST_SYMBOLS   = {"USDCUSDT", "BUSDUSDT", "TUSDUSDT", "USDPUSDT",
                        "FDUSDUSDT", "EURUSDT", "GBPUSDT"}
```

---

## exchange.py — 数据接入层

### REST：获取 Spot USDT 交易对列表

```
GET https://api.binance.com/api/v3/exchangeInfo?permissions=SPOT
```

过滤条件（缺一不可）：
1. `symbol["status"] == "TRADING"`
2. `symbol["quoteAsset"] == "USDT"`
3. `symbol["symbol"]` 不在黑名单（见 config.py）

返回值：`set[str]`，形如 `{"BTCUSDT", "ETHUSDT", ...}`

> 实现提示：用 `aiohttp.ClientSession` 异步请求；启动时调用一次，之后每 `UNIVERSE_REFRESH_INTERVAL` 秒刷新，增量更新内存状态（新币加入、退市币移除）。

---

### WebSocket：连接管理

**Binance WS 端点**：`wss://stream.binance.com:9443/ws`

#### 必须处理的协议细节

| 要点 | 说明 |
|------|------|
| 连接时效 | 单连接最长存活约 24 小时，需主动重连 |
| Ping/Pong | 服务器每 ~20s 发 Ping；客户端必须在 **1 分钟内** 回 Pong（payload 原样返回），否则断连 |
| 订阅限速 | Client → Server 控制消息（subscribe/unsubscribe）**≤ 5 条/秒**，超限会断连甚至触发 IP 封禁 |
| 单连接上限 | 最多同时订阅 **1024 streams** |

#### Stream 1：全市场雷达（必须订阅）

```json
{ "method": "SUBSCRIBE", "params": ["!miniTicker@arr"], "id": 1 }
```

推送频率约 1000ms，每帧包含所有**发生变化**的交易对快照。

每条记录关键字段：

```
s  → symbol（如 "BTCUSDT"）
c  → 最新价（close）
v  → 24h 成交量（base asset）
q  → 24h 成交额（quote = USDT）
```

只处理 `s` 在当前 universe 中的记录，其余忽略。

#### Stream 2：精看 K 线（对 TopN 动态订阅）

```
<symbol>@kline_1m   （例如 "btcusdt@kline_1m"，注意小写）
```

K 线帧关键字段（位于 `data["k"]`）：

```
t  → K 线开盘时间（ms）
o  → open
h  → high
l  → low
c  → close
v  → volume（base asset）
x  → is_closed（true = 该分钟 K 线已完结）
```

**只在 `x == true` 时将该 K 线写入 `kline_1m_ring`**，避免重复计算未完成的 K 线。

#### WebSocket 订阅变更流程（防限速）

TopN 每分钟更新一次，需要对精看 streams 做增量 subscribe/unsubscribe。

```python
async def update_kline_subscriptions(old_set, new_set):
    to_add    = new_set - old_set
    to_remove = old_set - new_set
    # 每批最多 5 条，批间 sleep 1.1s
    for batch in chunks(list(to_remove), 5):
        await ws.send(unsubscribe_msg(batch))
        await asyncio.sleep(1.1)
    for batch in chunks(list(to_add), 5):
        await ws.send(subscribe_msg(batch))
        await asyncio.sleep(1.1)
```

#### 重连逻辑

```python
async def ws_connect_with_retry():
    while True:
        try:
            async with websockets.connect(WS_URL) as ws:
                await subscribe_mini_ticker(ws)
                await resubscribe_topn_klines(ws)  # 重连后恢复
                await handle_messages(ws)
        except Exception as e:
            log.warning(f"WS断连: {e}，3s后重连")
            await asyncio.sleep(3)
```

---

## state.py — 内存状态

每个 symbol 对应一个 `SymbolState` 对象：

```python
@dataclass
class SymbolState:
    symbol: str
    last_price: float = 0.0
    quote_volume_24h: float = 0.0       # 来自 miniTicker.q

    # 价格采样环（每分钟写一次，覆盖 15min）
    price_ring: deque = field(default_factory=lambda: deque(maxlen=PRICE_RING_SIZE))
    price_ring_ts: deque = field(default_factory=lambda: deque(maxlen=PRICE_RING_SIZE))

    # 1m K 线环（只存已完结 K 线，覆盖 ~3h）
    kline_ring: deque = field(default_factory=lambda: deque(maxlen=KLINE_RING_SIZE))

    # 报警控制
    cooldown_until: float = 0.0         # Unix timestamp
    last_alert_hash: str = ""           # 防重复触发
```

**价格采样**：由 `scheduler.py` 中的定时协程每 60 秒触发，将当前 `last_price` 追加到 `price_ring`。

**全局状态容器**：

```python
states: dict[str, SymbolState] = {}    # 由 exchange.py 在 universe 变更时维护
```

---

## scorer.py — 两层打分

### Layer 1：粗筛（每分钟，全 universe）

**输入**：`states` 中所有 symbol 的 `price_ring` 和 `quote_volume_24h`

**过滤**（先过滤再算分，节省算力）：
```python
if state.quote_volume_24h < MIN_QUOTE_VOLUME_24H:
    continue
if len(state.price_ring) < 16:
    continue  # 数据不足 15min，跳过
```

**特征计算**：
```python
prices = list(state.price_ring)  # index 0 = 最旧，index -1 = 最新

P_now   = prices[-1]
P_5m    = prices[-6]   # 5分钟前（环中倒数第6个点）
P_10m   = prices[-11]  # 10分钟前
P_15m   = prices[0]    # 15分钟前（环中最旧的点）

ret15 = P_now / P_15m - 1
ret5  = P_now / P_5m - 1
ret5_prev = P_5m / P_10m - 1
acc   = ret5 - ret5_prev          # 加速度：近5min涨速 vs 前5min涨速
range15 = max(prices) / min(prices) - 1   # 波动范围

score1 = (SCORE1_W_RET15  * ret15
        + SCORE1_W_ACC    * acc
        + SCORE1_W_RANGE  * range15)
```

**输出**：按 `score1` 降序取 Top N，返回 `list[str]`（symbol 列表）

---

### Layer 2：精筛（每分钟，TopN）

**前提**：该 symbol 的 `kline_ring` 有足够数据（建议至少 30 根已完结 K 线）

#### 放量倍数

```python
klines = list(state.kline_ring)  # 每个元素是 dict with keys: t,o,h,l,c,v

# 近 15 根 K 线的成交量之和
vol15 = sum(k["v"] for k in klines[-15:])

# 最近 3h 内，每个 15 根窗口的平均 vol15（滚动平均）
windows = [sum(k["v"] for k in klines[i:i+15]) for i in range(len(klines)-15)]
avg_vol15_3h = mean(windows) if windows else vol15

vol_mult = vol15 / avg_vol15_3h if avg_vol15_3h > 0 else 1.0
vol_mult_clipped = min(vol_mult, VOL_MULT_CAP)
```

#### 回撤深度

```python
recent = klines[-15:]
peak   = max(k["h"] for k in recent)
trough_after_peak = min(k["l"] for k in recent[
    next(i for i, k in enumerate(recent) if k["h"] == peak):
])
move   = peak - recent[0]["o"]                          # 本段涨幅
pullback = (peak - trough_after_peak) / move if move > 0 else 0
# pullback ∈ [0, 1]；0 = 没有回撤（最好），1 = 完全回吐
deep_pullback = max(0, pullback - 0.3)                  # 超过 30% 才计惩罚
```

#### 结构确认（HH/HL 或连续阳线）

```python
highs = [k["h"] for k in recent]
lows  = [k["l"] for k in recent]

# 方法1：HH/HL 计数（高点抬高 + 低点抬高）
hh = sum(1 for i in range(1, len(highs)) if highs[i] > highs[i-1])
hl = sum(1 for i in range(1, len(lows))  if lows[i]  > lows[i-1])
structure = (hh + hl) / (2 * (len(recent) - 1))        # 归一化到 [0, 1]

# 方法2（可替代）：连续阳线占比
# bull_candles = sum(1 for k in recent if k["c"] > k["o"])
# structure = bull_candles / len(recent)
```

#### 综合得分

```python
score2 = (SCORE2_W_SCORE1   * score1
        + SCORE2_W_VOL_MULT * vol_mult_clipped
        + SCORE2_W_STRUCTURE * structure
        + SCORE2_W_PULLBACK  * deep_pullback)
```

#### 触发判断

```python
def should_alert(symbol, state, score1, score2, ret15, vol_mult) -> bool:
    if time.time() < state.cooldown_until:
        return False                   # 冷却中
    if ret15 < ALERT_RET15_MIN:
        return False
    if vol_mult < ALERT_VOL_MULT_MIN:
        return False
    if score2 < ALERT_SCORE2_MIN:
        return False
    # 信号去重（防止同一信号在多个 tick 重复触发）
    sig_hash = f"{symbol}:{ret15:.4f}:{vol_mult:.2f}"
    if sig_hash == state.last_alert_hash:
        return False
    state.last_alert_hash = sig_hash
    state.cooldown_until = time.time() + COOLDOWN_MINUTES * 60
    return True
```

---

## notifier.py — Windows Toast 通知

使用 PowerShell 模块 **BurntToast**（需预先安装：`Install-Module BurntToast`）。

```python
import subprocess

TOAST_TEMPLATE = """
Import-Module BurntToast
New-BurntToastNotification `
  -Text '{title}', '{body}' `
  -AppLogo ''
"""

def send_toast(symbol: str, ret15: float, vol_mult: float, price: float, reason: str):
    title = f"🚀 {symbol}  +{ret15*100:.2f}%  ×{vol_mult:.1f}量"
    body  = (f"价格: {price:.4f}  |  触发: {reason}\n"
             f"⚠️ High volatility. Not financial advice.")
    script = TOAST_TEMPLATE.format(title=title, body=body)
    subprocess.run(
        ["powershell", "-NonInteractive", "-Command", script],
        capture_output=True, timeout=10
    )
```

> **备选**：若 BurntToast 不可用，可改用 `win10toast` Python 包或 `plyer`，行为等价。

---

## reporter.py — Markdown 报告

路径：`reports/YYYY-MM-DD/HHmm_SYMBOL.md`

```markdown
# 趋势预警报告

**时间**：2024-01-15 14:32  
**触发币种**：SOLUSDT

---

## TopM 列表

| 排名 | Symbol | ret15 | vol_mult | score2 |
|------|--------|-------|----------|--------|
| 1    | SOLUSDT | +2.3% | 3.1×    | 0.82   |
| 2    | AVAXUSDT | +1.8% | 2.4× | 0.71   |

---

## SOLUSDT 详情

| 指标 | 值 |
|------|----|
| ret15 | +2.34% |
| acc（加速度）| +0.41% |
| range15 | 2.89% |
| vol_mult | 3.1× |
| 回撤深度 | 8.2%（本段涨幅的 22%）|
| 结构得分 | 0.73（HH/HL 比例）|
| score1 | 0.61 |
| score2 | 0.82 |

**触发条件命中**：
- [x] ret15 >= 1.5%
- [x] vol_mult >= 2.0
- [x] score2 >= 0.5

**为什么入选**：量能放大 3x 配合价格加速上涨，近 15m 结构完整（高点持续抬升），回撤控制在涨幅 22% 以内。

**下一步观察位**：
- 延续信号：不跌破近 5m 结构低点 {P_5m_low}
- 止损参考：跌破 15m 内最低成交价
```

---

## main.py — 入口与协程编排

```python
async def main():
    # 1. 初始化 universe
    universe = await fetch_spot_usdt_universe()
    init_states(universe)

    # 2. 启动定时任务（每分钟）
    asyncio.create_task(minutely_sampler())   # 价格采样 → price_ring
    asyncio.create_task(minutely_scorer())    # 两层打分 → 报警 + 报告

    # 3. Universe 刷新（每小时）
    asyncio.create_task(universe_refresher())

    # 4. WebSocket 主循环（含自动重连）
    await ws_connect_with_retry()

asyncio.run(main())
```

---

## 实现路线图

### Phase 1 — 当天可运行：全市场雷达 + 粗筛

**目标**：能在控制台看到每分钟更新的 Top30 列表。

- [ ] 实现 `config.py`（填入所有默认参数）
- [ ] 实现 `exchange.py`：
  - `fetch_spot_usdt_universe()` → REST 拉取并过滤
  - `ws_mini_ticker_loop()` → 订阅 `!miniTicker@arr`，更新 `last_price` 和 `quote_volume_24h`
- [ ] 实现 `state.py`：`SymbolState` dataclass + `states` 全局字典
- [ ] 实现 `scorer.py`：`score_layer1()`
- [ ] 实现 `main.py`：启动 WS，每分钟采样 + 打分，`print(top30)` 到控制台
- [ ] 验证：肉眼确认 Top30 中的币确实在涨，价格采样无空洞

---

### Phase 2 — 第二天：精筛 + 报告

**目标**：输出包含 vol_mult 和结构分析的 Markdown 报告。

- [ ] 在 `exchange.py` 中实现动态 K 线订阅（限速批量 subscribe/unsubscribe）
- [ ] 实现 `scorer.py`：`score_layer2()`（vol_mult、pullback、structure、score2）
- [ ] 实现 `reporter.py`：生成并落盘 Markdown 报告
- [ ] 联调：Layer2 打分 → 触发条件检查 → 写报告（先不弹窗）
- [ ] 验证：翻看生成的报告，手动核对 vol_mult 数值是否合理

---

### Phase 3 — 上线自用：Toast + 稳定性

**目标**：完整闭环，能无人值守运行 24h+。

- [ ] 实现 `notifier.py`：BurntToast 弹窗
- [ ] 加入冷却逻辑（`cooldown_until`）和信号去重（`last_alert_hash`）
- [ ] WS 保活：
  - Ping/Pong 处理（`websockets` 库默认处理，但需确认 payload 原样返回）
  - 24h 预期断连的主动重连
  - 订阅限速保护
- [ ] 测试：模拟断网重连后，TopN K 线订阅是否正确恢复
- [ ] 可选：添加运行日志（`logging` 模块，输出到 `logs/YYYY-MM-DD.log`）

---

## 常见陷阱与注意事项

| 场景 | 风险 | 对策 |
|------|------|------|
| price_ring 不足 16 个点 | `prices[0]` / `prices[-6]` 越界 | 跳过不足 16 点的 symbol |
| kline_ring 数据不足 | vol_mult、回撤计算结果无意义 | 要求至少 30 根 K 线才参与 Layer2 |
| 极端小流动性币种 | 一笔大单触发虚假信号 | 严格执行 MIN_QUOTE_VOLUME_24H 过滤 |
| Universe 中币种退市 | KeyError / 僵尸 state | 刷新 universe 时清理已退市 symbol 的 state |
| WS 订阅超 1024 streams | 静默丢失数据 | TopN=30，精看 streams ≤ 30，总量远低于上限 |
| 控制消息超速 | 断连/IP 封禁 | 批量操作 + 批间强制 sleep 1.1s |
| price_ring 采样时钟漂移 | "15 分钟前" 实际是 14 或 16 分钟前 | 同时记录采样时间戳 `price_ring_ts`，校验时用时间差而非索引 |
| BurntToast 不可用 | 通知静默失败 | try/except 降级到 `print` 日志，不影响主流程 |

---

## 依赖清单

```txt
# requirements.txt
aiohttp>=3.9
websockets>=12.0
```

PowerShell（Windows 自带）+ BurntToast（`Install-Module BurntToast -Scope CurrentUser`）

---

## 关键 API 参考

| API | 用途 |
|-----|------|
| `GET /api/v3/exchangeInfo?permissions=SPOT` | 获取 Spot 交易对列表及状态 |
| `wss://stream.binance.com:9443/ws` | WebSocket 主端点 |
| `!miniTicker@arr` | 全市场 mini-ticker，1s 更新 |
| `<symbol>@kline_1m` | 单币 1 分钟 K 线（小写 symbol）|

Binance 官方文档：https://binance-docs.github.io/apidocs/spot/en/

new need:
terminal输出会被截断，每一小时将terminal输出保存追加到log文件，以保存全部输出

编写layer 3过滤方案
□ ret15 在 1.5% ~ 4% 之间？                      
□ vol_mult 在 2.0× ~ 5.0× 之间？                  
□ acc > 0（还在加速）？                             
□ structure ≥ 0.5（结构完整）？                      
□ 回撤深度 < 30%？                                  
□ score2 ≥ 0.6（强信号）？                           
□ BTC 没在暴跌？                                    
□ 不是板块联动（TopM 只有 1~2 个报警）？              
                                                     
✅ 全部通过 → 进入layer 3 输出报告并触发报警                   
⚠️ 否则 → 回退到layer 2 输出到log和控制台

修改权重：
# 让加速度更重要
SCORE1_W_ACC = 1.5    # 默认 1.0 → 提高加速度权重

# 让放量更重要
SCORE2_W_VOL_MULT = 1.0   # 默认 0.7 → vol_mult 权重提高

对layer3的币种进行简单的回测

new update will be done：
将币种的价格精度改为.8小数 总之尽可能精度高

结合：
大盘整体趋势
个币基本面
止盈确定
阻力位识别
量价配合验证
波浪理论测算
止损确定
关键支撑位下方

突破点下方的前期平台/缺口
若价格跌回突破点以下，信号失效
ATR动态止损法
加入到我们的layer4 filter ！
并在报告中写明计算后的止盈止损参考

修改layer3 filter的：编写layer 3过滤方案
□ ret15 在 1.5% ~ 4% 之间？                      
□ vol_mult 在 2.0× ~ 5.0× 之间？                  
□ acc > 0（还在加速）？                             
□ structure ≥ 0.5（结构完整）？                      
□ 回撤深度 < 30%？                                  
□ score2 ≥ 0.6（强信号）？                           
□ BTC 没在暴跌？                                    
□ 不是板块联动（TopM 只有 1~2 个报警）？              
                                                     
✅ 全部通过 → 进入layer 3 输出报告并触发报警                   
⚠️ 否则 → 回退到layer 2 输出到log和控制台

全部通过才进入layer3！！！ 而不是报告中like:
## DEGOUSDT 详情

| 指标 | 值 |
|------|-----|
| ret15 | +2.67% |
| acc（加速度）| +1.32% |
| range15 | +4.76% |
| vol_mult | 2.8× |
| 回撤深度 | 37.5% |
| 结构得分 | 0.50（HH/HL 比例）|
| score1 | 0.02 |
| score2 | 3.08 |

**触发条件命中**：
- [x] ret15 >= 1.5%
- [x] vol_mult >= 2.5
- [x] score2 >= 0.5

**为什么入选**：
量能放大 2.8x、价格加速上涨、近 15m 结构完整（HH/HL = 0.50）、回撤控制良好
记住 全部触发条件才能过！

如果数据需要可以重写数据结构， 因为要保证能够完成这些精确的分析，最后报告和guide都要更新