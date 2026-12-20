# -*- coding: utf-8 -*-
"""163 SMTP 邮件通知。

只使用 Python 标准库 ``smtplib`` / ``email``，无需额外依赖。
支持 465 端口 SSL 直连，也兼容 587 端口的 STARTTLS。
"""

from __future__ import annotations

import logging
import smtplib
import ssl
import sys
from datetime import datetime
from email.message import EmailMessage
from email.utils import formataddr, formatdate
from typing import Any, Optional
from zoneinfo import ZoneInfo

from settings import Settings, get_settings

logger = logging.getLogger(__name__)


def _format_ts(timestamp: Optional[float], tz: ZoneInfo) -> str:
    """把 Unix 时间戳格式化为可读时间。"""
    if not timestamp:
        return "—"
    return datetime.fromtimestamp(timestamp, tz).strftime("%Y-%m-%d %H:%M:%S %Z")


def _format_duration(seconds: float) -> str:
    """把秒数格式化成 1d 02:03:04 形式。"""
    total = max(0, int(seconds))
    days, rest = divmod(total, 86400)
    hours, rest = divmod(rest, 3600)
    minutes, secs = divmod(rest, 60)
    if days:
        return f"{days}d {hours:02d}:{minutes:02d}:{secs:02d}"
    return f"{hours:02d}:{minutes:02d}:{secs:02d}"


def _dashboard_line(settings: Settings) -> str:
    """邮件底部的监控面板链接（未配置时为空）。"""
    if not settings.public_url:
        return ""
    return f"监控面板 / Dashboard: {settings.public_url}\n"


class EmailNotifier:
    """封装告警 / 恢复 / 测试邮件的发送。"""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.tz = ZoneInfo(settings.timezone)

    @property
    def enabled(self) -> bool:
        return self.settings.email_enabled

    @property
    def configured(self) -> bool:
        return self.settings.email_configured

    def send_offline(
        self, client: dict[str, Any], missed: int, now: float
    ) -> tuple[bool, str]:
        """发送掉线告警邮件。"""
        hostname = client.get("hostname") or client.get("client_id") or "unknown"
        subject = f"[WatchDog] 客户端掉线：{hostname} / OFFLINE"
        age = max(0.0, now - float(client.get("last_seen") or now))
        body = f"""WatchDog 掉线告警 / Offline Alert
============================================================

客户端 / Client          : {hostname} ({client.get('client_id', '')})
IP 地址 / IP             : {client.get('ip') or '—'}
平台 / Platform          : {client.get('platform') or '—'}
版本 / Version           : {client.get('version') or '—'}
最后心跳 / Last heartbeat: {_format_ts(client.get('last_seen'), self.tz)}
已失联 / Silent for      : {_format_duration(age)}
丢失心跳 / Missed beats  : {missed} 次（阈值 / threshold: {self.settings.offline_after_misses} 次）
离线起点 / Offline since : {_format_ts(client.get('offline_since'), self.tz)}
服务器时间 / Server time : {_format_ts(now, self.tz)}

该客户端已连续 {missed} 次未按时上报心跳，请检查客户端进程与网络。
This client has missed {missed} consecutive heartbeats. Please check the client process and network.

{_dashboard_line(self.settings)}本邮件由 WatchDog 自动发送 / Sent automatically by WatchDog.
"""
        return self._send(subject, body)

    def send_recovery(self, client: dict[str, Any], now: float) -> tuple[bool, str]:
        """发送恢复通知邮件。"""
        hostname = client.get("hostname") or client.get("client_id") or "unknown"
        subject = f"[WatchDog] 客户端恢复：{hostname} / RECOVERED"
        offline_since = client.get("offline_since")
        offline_for = max(0.0, now - float(offline_since)) if offline_since else 0.0
        body = f"""WatchDog 恢复通知 / Recovery Notification
============================================================

客户端 / Client          : {hostname} ({client.get('client_id', '')})
IP 地址 / IP             : {client.get('ip') or '—'}
平台 / Platform          : {client.get('platform') or '—'}
恢复时间 / Recovered at  : {_format_ts(now, self.tz)}
离线时长 / Offline for   : {_format_duration(offline_for)}
累计心跳 / Total beats   : {client.get('heartbeat_count', 0)}
历史告警 / Alerts sent   : {client.get('alert_count', 0)}

客户端已重新上报心跳，监控恢复正常。
The client is reporting heartbeats again. Monitoring is back to normal.

{_dashboard_line(self.settings)}本邮件由 WatchDog 自动发送 / Sent automatically by WatchDog.
"""
        return self._send(subject, body)

    def send_test(self) -> tuple[bool, str]:
        """发送测试邮件，便于部署后验证 SMTP。"""
        subject = "[WatchDog] 测试邮件 / Test email"
        body = f"""WatchDog 邮件配置测试 / Email configuration test
============================================================

服务器时间 / Server time : {_format_ts(datetime.now().timestamp(), self.tz)}
SMTP 服务器 / SMTP host  : {self.settings.smtp_host}:{self.settings.smtp_port}
发件人 / From            : {self.settings.alert_from}
收件人 / To              : {self.settings.alert_to}

如果你收到这封邮件，说明 WatchDog 的邮件告警配置正确。
If you received this email, WatchDog email alerts are configured correctly.
"""
        return self._send(subject, body)

    def _send(self, subject: str, body: str) -> tuple[bool, str]:
        """真正执行 SMTP 投递，返回 (是否成功, 错误信息)。"""
        if not self.enabled:
            return False, "邮件功能未启用 / email disabled (WD_EMAIL_ENABLED=false)"
        if not self.configured:
            return False, "SMTP 或收件人配置不完整 / SMTP config incomplete"

        message = EmailMessage()
        message["Subject"] = subject
        message["From"] = formataddr(
            (self.settings.site_name, self.settings.alert_from)
        )
        message["To"] = self.settings.alert_to
        message["Date"] = formatdate(localtime=True)
        message.set_content(body, charset="utf-8")

        context = ssl.create_default_context()
        try:
            if self.settings.smtp_port == 465:
                with smtplib.SMTP_SSL(
                    self.settings.smtp_host,
                    self.settings.smtp_port,
                    timeout=20,
                    context=context,
                ) as smtp:
                    smtp.login(self.settings.smtp_user, self.settings.smtp_password)
                    smtp.send_message(message)
            else:
                with smtplib.SMTP(
                    self.settings.smtp_host,
                    self.settings.smtp_port,
                    timeout=20,
                ) as smtp:
                    smtp.ehlo()
                    smtp.starttls(context=context)
                    smtp.ehlo()
                    smtp.login(self.settings.smtp_user, self.settings.smtp_password)
                    smtp.send_message(message)
        except Exception as exc:  # 网络 / 认证 / 被拒收都记录后返回，不中断监控
            detail = f"{type(exc).__name__}: {exc}"
            logger.error("邮件发送失败：%s", detail)
            return False, detail

        logger.info("邮件已发送：%s -> %s", subject, self.settings.alert_to)
        return True, ""


def main() -> int:
    """命令行发送测试邮件：python3 notifier.py"""
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    settings = get_settings()
    ok, error = EmailNotifier(settings).send_test()
    if ok:
        print("测试邮件已发送 / Test email sent")
        return 0
    print(f"测试邮件发送失败 / Test email failed: {error}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
