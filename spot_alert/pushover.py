"""
pushover.py — 通知中枢 (替代 notifier.py)

双通道推送:
  ① winotify  → Windows 本机 Toast（本地即时弹窗）
  ② Pushover  → 手机 App 推送（跨网络，7×24h 监控）
"""

import requests

try:
    from winotify import Notification, audio
    HAS_WINOTIFY = True
except ImportError:
    HAS_WINOTIFY = False

from .utils import log


# ─── Pushover 凭证 ─────────────────────────────────────────
PUSHOVER_TOKEN = "ak79b5qgi23a2j2vkxjw2i7tf3dzsj"
PUSHOVER_USER  = "upjj6nggpzcn9dnzgu95q9rzcw2e2c"

APP_ID = "Spot 趋势预警"


# ─── 核心：交易报警通知 ────────────────────────────────────

def send_toast(
    symbol: str,
    ret15: float,
    vol_mult: float,
    price: float,
    reason: str,
) -> None:
    """
    交易信号触发时调用。
    双通道: Windows Toast + Pushover 手机推送。
    任一通道失败不影响另一通道。
    """
    title   = f"🚀 {symbol}  +{ret15 * 100:.2f}%  ×{vol_mult:.1f}量"
    message = (
        f"价格: {price:.6g}\n"
        f"15m涨幅: +{ret15 * 100:.2f}%  | 放量: {vol_mult:.1f}×\n"
        f"{reason}"
    )

    _send_winotify(title, message)
    _send_pushover(title, message, priority=1, sound="cashregister")
    log.info(f"📢 通知已发送: {symbol}")


# ─── 辅助：系统状态通知（启动/断线/错误）─────────────────

def notify_system(title: str, message: str) -> None:
    """
    用于系统级事件：启动成功、WS 断连重连、严重错误等。
    priority=0（正常优先级，不持续响铃）。
    """
    _send_winotify(title, message)
    _send_pushover(title, message, priority=0, sound="none")
    log.info(f"📢 系统通知: {title}")


# ─── 内部发送实现 ──────────────────────────────────────────

def _send_winotify(title: str, message: str) -> None:
    """Windows 本机 Toast 弹窗。"""
    if not HAS_WINOTIFY:
        return
    try:
        toast = Notification(
            app_id=APP_ID,
            title=title,
            msg=message,
            duration="short",       # "short"=7s / "long"=25s
        )
        toast.set_audio(audio.Default, loop=False)
        toast.show()
    except Exception as e:
        log.warning(f"winotify 发送失败: {e}")


def _send_pushover(
    title: str,
    message: str,
    priority: int = 0,
    sound: str = "none",
) -> None:
    """
    Pushover 手机推送。
    priority: -1=静默 | 0=正常 | 1=高优先级响铃 | 2=需确认
    """
    try:
        resp = requests.post(
            "https://api.pushover.net/1/messages.json",
            data={
                "token":    PUSHOVER_TOKEN,
                "user":     PUSHOVER_USER,
                "title":    title,
                "message":  message,
                "priority": priority,
                "sound":    sound,
            },
            timeout=8,
        )
        if resp.status_code != 200:
            log.warning(f"Pushover 响应异常: {resp.status_code} {resp.text[:80]}")
    except Exception as e:
        log.warning(f"Pushover 发送失败: {e}")