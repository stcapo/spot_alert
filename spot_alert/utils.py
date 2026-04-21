"""
utils.py — 日志、黑名单、辅助函数
"""

import logging
import os
from datetime import datetime
from typing import Iterable, Iterator

from . import config


def setup_logging() -> logging.Logger:
    """初始化项目级日志, 同时输出到控制台和日期归档文件."""
    logger = logging.getLogger("spot_alert")
    logger.setLevel(getattr(logging, config.LOG_LEVEL, logging.INFO))

    # 控制台
    console_handler = logging.StreamHandler()
    console_handler.setFormatter(
        logging.Formatter("[%(asctime)s] %(levelname)-7s %(message)s", datefmt="%H:%M:%S")
    )
    logger.addHandler(console_handler)

    # 文件
    os.makedirs(config.LOG_DIR, exist_ok=True)
    log_filename = os.path.join(
        config.LOG_DIR, f"{datetime.now():%Y-%m-%d}.log"
    )
    file_handler = logging.FileHandler(log_filename, encoding="utf-8")
    file_handler.setFormatter(
        logging.Formatter("[%(asctime)s] %(levelname)-7s %(name)s | %(message)s")
    )
    logger.addHandler(file_handler)

    return logger


log = setup_logging()


def is_blacklisted(symbol: str) -> bool:
    """判断 symbol 是否在黑名单（稳定币对 / 杠杆代币）."""
    if symbol in config.BLACKLIST_SYMBOLS:
        return True
    for suffix in config.BLACKLIST_SUFFIXES:
        if symbol.endswith(suffix):
            return True
    return False


def chunks(lst: list, n: int) -> Iterator[list]:
    """将列表按 n 个一组切片, 用于批量订阅限速."""
    for i in range(0, len(lst), n):
        yield lst[i : i + n]


def format_pct(value: float) -> str:
    """格式化百分比, 如 0.0234 → '+2.34%'."""
    sign = "+" if value >= 0 else ""
    return f"{sign}{value * 100:.2f}%"


def format_vol_mult(value: float) -> str:
    """格式化放量倍数, 如 3.14 → '3.1×'."""
    return f"{value:.1f}×"


def format_price(value: float) -> str:
    """格式化价格, 8 位小数精度."""
    return f"{value:.8f}"
