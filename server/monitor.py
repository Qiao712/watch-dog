# -*- coding: utf-8 -*-
"""后台心跳监控任务。

定期检查所有客户端：
1. 超过阈值未收到心跳 -> 标记离线并发送邮件；
2. 恢复心跳 -> 发送恢复邮件；
3. 邮件发送失败 -> 按重试间隔重试；
4. 长时间离线 -> 可按配置的间隔重复提醒。
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time

from notifier import EmailNotifier
from settings import Settings
from store import ClientStore

logger = logging.getLogger(__name__)


class Monitor:
    """异步监控循环。"""

    def __init__(
        self, settings: Settings, store: ClientStore, notifier: EmailNotifier
    ) -> None:
        self.settings = settings
        self.store = store
        self.notifier = notifier
        self._task: asyncio.Task[None] | None = None

    async def start(self) -> None:
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._run(), name="watchdog-monitor")
            logger.info(
                "监控任务已启动：心跳间隔=%ss，离线阈值=%s 次 / %ss，检查周期=%.1fs",
                self.settings.heartbeat_interval,
                self.settings.offline_after_misses,
                self.settings.offline_threshold_seconds,
                self.settings.check_interval,
            )

    async def stop(self) -> None:
        if self._task is None:
            return
        self._task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await self._task
        self._task = None
        logger.info("监控任务已停止")

    async def _run(self) -> None:
        # 服务刚启动时给客户端一个上报窗口，避免重启造成误报
        grace = max(2, self.settings.heartbeat_interval * 2)
        logger.info("监控任务启动宽限期：%s 秒", grace)
        await asyncio.sleep(grace)
        while True:
            try:
                await self._check_once()
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("监控检查出现异常，将在下个周期重试")
            await asyncio.sleep(self.settings.check_interval)

    async def _check_once(self) -> None:
        now = time.time()
        await self._process_recoveries(now)
        self._detect_offline(now)
        await self._process_alerts(now)

    async def _process_recoveries(self, now: float) -> None:
        """发送恢复邮件。"""
        for client in self.store.get_pending_recoveries():
            ok, error = await asyncio.to_thread(
                self.notifier.send_recovery, client, now
            )
            self.store.finish_recovery(client["client_id"], ok, error, now)
            if not ok:
                logger.warning(
                    "恢复邮件发送失败：%s (%s)", client.get("hostname"), error
                )

    def _detect_offline(self, now: float) -> None:
        """把超时未上报的客户端标记为离线。"""
        threshold = self.settings.offline_threshold_seconds
        for client in self.store.list_clients():
            if not client["online"]:
                continue
            if now - float(client["last_seen"]) <= threshold:
                continue
            changed = self.store.mark_offline_if_stale(
                client["client_id"], now, threshold
            )
            if changed:
                missed = max(
                    1,
                    int(
                        (now - float(client["last_seen"]))
                        // self.settings.heartbeat_interval
                    ),
                )
                logger.warning(
                    "客户端离线：%s (%s)，丢失心跳 %s 次",
                    client.get("hostname"),
                    client["client_id"],
                    missed,
                )

    async def _process_alerts(self, now: float) -> None:
        """为离线客户端发送告警，并处理重试与重复提醒。"""
        repeat_seconds = max(0, self.settings.alert_repeat_minutes) * 60
        for client in self.store.list_clients():
            if client["online"]:
                continue

            last_alert_at = client.get("last_alert_at")
            if client["alerted"]:
                if (
                    repeat_seconds > 0
                    and last_alert_at
                    and now - float(last_alert_at) >= repeat_seconds
                ):
                    await self._send_alert(client, now)
                continue

            # 发送失败后等待重试间隔，避免每个检查周期都连 SMTP
            if (
                last_alert_at
                and now - float(last_alert_at) < self.settings.alert_retry_seconds
            ):
                continue
            await self._send_alert(client, now)

    async def _send_alert(self, client: dict, now: float) -> None:
        # 发送前再次确认客户端仍处于离线状态，避免与刚到达的心跳竞争
        latest = self.store.get_client(client["client_id"])
        if latest is None or latest["online"]:
            return
        client = latest

        if not self.notifier.enabled:
            self.store.mark_alert_disabled(client["client_id"], now)
            logger.warning(
                "邮件告警未启用，跳过离线告警：%s", client.get("hostname")
            )
            return

        missed = max(
            1,
            int(
                (now - float(client["last_seen"]))
                // self.settings.heartbeat_interval
            ),
        )
        ok, error = await asyncio.to_thread(
            self.notifier.send_offline, client, missed, now
        )
        if ok:
            latest = self.store.get_client(client["client_id"])
            # 发送期间客户端可能已经恢复，此时不再把本次记为掉线告警
            if latest is not None and not latest["online"]:
                self.store.record_alert(client["client_id"], True, "", now)
        else:
            self.store.record_alert(client["client_id"], False, error, now)
            logger.error("掉线邮件发送失败：%s (%s)", client.get("hostname"), error)
