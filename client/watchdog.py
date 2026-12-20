#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""WatchDog 客户端（本机守护进程）。

功能：
* 默认每 10 秒向远程服务端 POST 一次心跳；
* 网络失败时记录日志，并在下一个周期继续重试；
* 支持 systemd 用户服务守护运行。

用法：
    python3 watchdog.py --config config.json
    python3 watchdog.py --config config.json --once
    python3 watchdog.py --server http://47.93.124.173:8000 --token xxx

说明：GPU 状态上报按当前需求暂时关闭（本机 nvidia-smi 已损坏），
协议中保留了可选字段，后续可单独扩展。
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import platform
import re
import signal
import socket
import sys
import threading
import time
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any, Optional
from urllib import error, request

VERSION = "1.0.0"
CLIENT_DIR = Path(__file__).resolve().parent
DEFAULT_INTERVAL = 10.0
DEFAULT_TIMEOUT = 5.0

DEFAULT_CONFIG: dict[str, Any] = {
    "server_url": "http://127.0.0.1:8000",
    "client_id": "",
    "token": "",
    "heartbeat_interval": DEFAULT_INTERVAL,
    "request_timeout": DEFAULT_TIMEOUT,
    "log_file": "logs/client.log",
}

logger = logging.getLogger("watchdog.client")


def setup_logging(verbose: bool, log_file: str) -> None:
    """同时输出到 stdout（systemd journal）与滚动日志文件。"""
    level = logging.DEBUG if verbose else logging.INFO
    formatter = logging.Formatter(
        "%(asctime)s %(levelname)s %(message)s", "%Y-%m-%d %H:%M:%S"
    )

    root = logging.getLogger()
    root.setLevel(level)
    root.handlers.clear()

    console = logging.StreamHandler(sys.stdout)
    console.setFormatter(formatter)
    root.addHandler(console)

    if not log_file:
        return
    try:
        path = Path(log_file)
        if not path.is_absolute():
            path = CLIENT_DIR / path
        path.parent.mkdir(parents=True, exist_ok=True)
        file_handler = RotatingFileHandler(
            path, maxBytes=2 * 1024 * 1024, backupCount=3, encoding="utf-8"
        )
        file_handler.setFormatter(formatter)
        root.addHandler(file_handler)
    except OSError as exc:
        logger.warning("日志文件不可用，仅输出到控制台：%s", exc)


def load_config(path: Path) -> dict[str, Any]:
    """读取 JSON 配置，并允许用 WATCHDOG_* 环境变量覆盖。"""
    config = dict(DEFAULT_CONFIG)

    if path.is_file():
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise SystemExit(f"配置文件读取失败 / cannot read config {path}: {exc}")
        if not isinstance(raw, dict):
            raise SystemExit(f"配置文件必须是 JSON 对象 / config must be an object: {path}")
        config.update({key: value for key, value in raw.items() if value is not None})
    elif path != CLIENT_DIR / "config.json":
        logger.warning("配置文件不存在，使用默认值：%s", path)

    env_map = {
        "server_url": "WATCHDOG_SERVER_URL",
        "client_id": "WATCHDOG_CLIENT_ID",
        "token": "WATCHDOG_TOKEN",
        "heartbeat_interval": "WATCHDOG_INTERVAL",
        "request_timeout": "WATCHDOG_TIMEOUT",
        "log_file": "WATCHDOG_LOG_FILE",
    }
    for key, env_name in env_map.items():
        value = os.environ.get(env_name)
        if value:
            config[key] = value

    # 规范化并校验
    server_url = str(config.get("server_url") or "").strip().rstrip("/")
    if not server_url.startswith(("http://", "https://")):
        raise SystemExit(
            f"server_url 必须以 http:// 或 https:// 开头 / invalid server_url: {server_url!r}"
        )
    config["server_url"] = server_url

    try:
        interval = float(config.get("heartbeat_interval") or DEFAULT_INTERVAL)
        timeout = float(config.get("request_timeout") or DEFAULT_TIMEOUT)
    except (TypeError, ValueError) as exc:
        raise SystemExit(f"心跳间隔或超时不是数字 / invalid interval/timeout: {exc}")
    if interval < 1:
        raise SystemExit("heartbeat_interval 必须大于等于 1 秒 / interval must be >= 1")
    if timeout <= 0 or timeout >= interval:
        raise SystemExit(
            "request_timeout 必须大于 0 且小于 heartbeat_interval / "
            "timeout must be > 0 and < interval"
        )
    config["heartbeat_interval"] = interval
    config["request_timeout"] = timeout

    raw_id = str(config.get("client_id") or socket.gethostname()).strip()
    client_id = re.sub(r"[^A-Za-z0-9._:-]", "-", raw_id).strip("-")[:128]
    config["client_id"] = client_id or "watchdog-client"
    config["token"] = str(config.get("token") or "")
    config["log_file"] = str(config.get("log_file") or "")
    return config


def get_uptime_seconds() -> Optional[float]:
    """读取 Linux 主机运行时长；失败时返回 None。"""
    try:
        with open("/proc/uptime", encoding="ascii") as file:
            return float(file.read().split()[0])
    except (OSError, ValueError, IndexError):
        return None


def build_payload(client_id: str) -> dict[str, Any]:
    """构造心跳请求体。"""
    return {
        "client_id": client_id,
        "hostname": socket.gethostname(),
        "platform": f"{platform.system()} {platform.release()} ({platform.machine()})",
        "version": VERSION,
        "uptime_seconds": get_uptime_seconds(),
    }


def send_heartbeat(
    config: dict[str, Any], payload: dict[str, Any]
) -> tuple[dict[str, Any], float]:
    """发送一次心跳，返回 (响应 JSON, 耗时秒)。"""
    url = f"{config['server_url']}/api/heartbeat"
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    headers = {
        "Content-Type": "application/json; charset=utf-8",
        "Accept": "application/json",
        "User-Agent": f"watch-dog-client/{VERSION}",
    }
    if config.get("token"):
        headers["X-Watchdog-Token"] = str(config["token"])

    req = request.Request(url, data=body, headers=headers, method="POST")
    started = time.monotonic()
    try:
        with request.urlopen(req, timeout=config["request_timeout"]) as response:
            raw = response.read(64 * 1024)
            status = response.status
    except error.HTTPError as exc:
        detail = exc.read(2048).decode("utf-8", "replace")
        raise RuntimeError(f"HTTP {exc.code}: {detail}") from exc
    except error.URLError as exc:
        raise RuntimeError(f"网络错误 / network error: {exc.reason}") from exc
    except TimeoutError as exc:
        raise RuntimeError("请求超时 / request timeout") from exc

    elapsed = time.monotonic() - started
    if status != 200:
        raise RuntimeError(f"HTTP {status}: {raw[:300]!r}")
    try:
        data = json.loads(raw.decode("utf-8"))
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"服务端返回非 JSON / bad response: {exc}") from exc
    return data, elapsed


def run_forever(config: dict[str, Any]) -> int:
    """持续发送心跳，直到收到 SIGINT / SIGTERM。"""
    interval = float(config["heartbeat_interval"])
    stop = threading.Event()

    def handle_signal(signum: int, _frame: Any) -> None:
        logger.info("收到信号 %s，准备退出 / signal received, exiting", signum)
        stop.set()

    signal.signal(signal.SIGTERM, handle_signal)
    signal.signal(signal.SIGINT, handle_signal)

    logger.info(
        "WatchDog 客户端启动 / client started: id=%s server=%s interval=%ss timeout=%ss",
        config["client_id"],
        config["server_url"],
        int(interval) if interval.is_integer() else interval,
        config["request_timeout"],
    )

    next_at = time.monotonic()
    successes = 0
    failures = 0

    while not stop.is_set():
        payload = build_payload(config["client_id"])
        try:
            result, elapsed = send_heartbeat(config, payload)
            failures = 0
            successes += 1
            if successes == 1 or successes % 30 == 0:
                logger.info(
                    "心跳成功 / heartbeat ok #%s (%.0f ms, server=%s)",
                    successes,
                    elapsed * 1000,
                    result.get("server_time_iso", "?"),
                )
            else:
                logger.debug("心跳成功 / heartbeat ok #%s", successes)
        except Exception as exc:  # 网络错误不应终止客户端
            failures += 1
            logger.warning(
                "心跳失败 / heartbeat failed（连续 %s 次 / consecutive）: %s",
                failures,
                exc,
            )

        now = time.monotonic()
        next_at += interval
        if next_at <= now:
            # 请求耗时过长时跳过错过的周期，避免补发风暴
            next_at = now + interval
        stop.wait(max(0.0, next_at - now))

    logger.info("客户端已停止 / client stopped")
    return 0


def run_once(config: dict[str, Any]) -> int:
    """只发送一次心跳，便于部署自检。"""
    payload = build_payload(config["client_id"])
    try:
        result, elapsed = send_heartbeat(config, payload)
    except Exception as exc:
        logger.error("心跳失败 / heartbeat failed: %s", exc)
        return 1
    logger.info("心跳成功 / heartbeat ok (%.0f ms)", elapsed * 1000)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


def parse_args(argv: Optional[list[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="WatchDog 客户端：定时向远程服务端上报心跳 / heartbeat client"
    )
    parser.add_argument(
        "--config",
        default=str(CLIENT_DIR / "config.json"),
        help="JSON 配置文件路径（默认 client/config.json）",
    )
    parser.add_argument("--server", dest="server_url", help="覆盖服务端地址")
    parser.add_argument("--client-id", help="覆盖客户端 ID")
    parser.add_argument("--token", help="覆盖心跳令牌")
    parser.add_argument("--interval", type=float, help="覆盖心跳间隔（秒）")
    parser.add_argument("--timeout", type=float, help="覆盖请求超时（秒）")
    parser.add_argument("--once", action="store_true", help="只发送一次后退出")
    parser.add_argument("--verbose", action="store_true", help="输出调试日志")
    return parser.parse_args(argv)


def main(argv: Optional[list[str]] = None) -> int:
    args = parse_args(argv)
    config = load_config(Path(args.config).expanduser().resolve())
    if args.server_url:
        config["server_url"] = args.server_url.rstrip("/")
    if args.client_id:
        config["client_id"] = re.sub(
            r"[^A-Za-z0-9._:-]", "-", args.client_id
        ).strip("-")[:128]
        if not config["client_id"]:
            config["client_id"] = "watchdog-client"
    if args.token is not None:
        config["token"] = args.token
    if args.interval is not None:
        if args.interval < 1:
            raise SystemExit("--interval 必须大于等于 1 秒")
        config["heartbeat_interval"] = args.interval
    if args.timeout is not None:
        if args.timeout <= 0:
            raise SystemExit("--timeout 必须大于 0")
        config["request_timeout"] = args.timeout
    if config["request_timeout"] >= config["heartbeat_interval"]:
        raise SystemExit(
            "request_timeout 必须小于 heartbeat_interval / "
            "timeout must be smaller than the heartbeat interval"
        )

    setup_logging(args.verbose, config["log_file"])
    if args.once:
        return run_once(config)
    return run_forever(config)


if __name__ == "__main__":
    raise SystemExit(main())
