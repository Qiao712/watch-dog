# -*- coding: utf-8 -*-
"""SQLite 持久化层。

客户端注册信息、心跳时间、离线状态与最近事件都保存在 SQLite 中，
这样服务重启后仍能恢复客户端列表，并继续判断离线与发送告警。
"""

from __future__ import annotations

import logging
import sqlite3
import threading
from pathlib import Path
from typing import Any, Optional

logger = logging.getLogger(__name__)

SCHEMA = """
CREATE TABLE IF NOT EXISTS clients (
    client_id        TEXT PRIMARY KEY,
    hostname         TEXT NOT NULL DEFAULT '',
    ip               TEXT NOT NULL DEFAULT '',
    platform         TEXT NOT NULL DEFAULT '',
    version          TEXT NOT NULL DEFAULT '',
    uptime_seconds   REAL,
    first_seen       REAL NOT NULL,
    last_seen        REAL NOT NULL,
    heartbeat_count  INTEGER NOT NULL DEFAULT 0,
    online           INTEGER NOT NULL DEFAULT 1,
    offline_since    REAL,
    alerted          INTEGER NOT NULL DEFAULT 0,
    last_alert_at    REAL,
    alert_count      INTEGER NOT NULL DEFAULT 0,
    recovery_pending INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS events (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    client_id  TEXT NOT NULL,
    hostname   TEXT NOT NULL DEFAULT '',
    event_type TEXT NOT NULL,
    message    TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_events_created_at ON events (created_at DESC);
"""


class ClientStore:
    """线程安全的客户端状态存储。"""

    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock, self._conn:
            self._conn.executescript(SCHEMA)
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA synchronous=NORMAL")
            # 只保留最近 2000 条事件，避免数据库无限增长
            self._conn.execute(
                "DELETE FROM events WHERE id <= (SELECT MAX(id) - 2000 FROM events)"
            )
        logger.info("SQLite 存储已就绪：%s", self.db_path)

    # ------------------------------------------------------------------
    # 内部工具
    # ------------------------------------------------------------------
    def _add_event(
        self,
        client_id: str,
        hostname: str,
        event_type: str,
        message: str,
        created_at: float,
    ) -> None:
        """写入一条事件记录（调用方需已持有锁与事务）。"""
        self._conn.execute(
            """
            INSERT INTO events (client_id, hostname, event_type, message, created_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (client_id, hostname or "", event_type, message or "", created_at),
        )

    def _get_row(self, client_id: str) -> Optional[sqlite3.Row]:
        return self._conn.execute(
            "SELECT * FROM clients WHERE client_id = ?", (client_id,)
        ).fetchone()

    # ------------------------------------------------------------------
    # 心跳与状态
    # ------------------------------------------------------------------
    def record_heartbeat(
        self,
        client_id: str,
        hostname: str,
        ip: str,
        platform_name: str,
        version: str,
        uptime_seconds: Optional[float],
        now: float,
    ) -> dict[str, Any]:
        """记录一次心跳，返回是否首次注册、是否从离线恢复。"""
        with self._lock, self._conn:
            row = self._get_row(client_id)
            is_new = row is None
            was_offline = bool(row is not None and row["online"] == 0)
            display_name = hostname or (row["hostname"] if row else "") or client_id

            if is_new:
                self._conn.execute(
                    """
                    INSERT INTO clients (
                        client_id, hostname, ip, platform, version, uptime_seconds,
                        first_seen, last_seen, heartbeat_count, online,
                        offline_since, alerted, last_alert_at, alert_count,
                        recovery_pending
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1, 1, NULL, 0, NULL, 0, 0)
                    """,
                    (
                        client_id,
                        display_name,
                        ip,
                        platform_name,
                        version,
                        uptime_seconds,
                        now,
                        now,
                    ),
                )
                self._add_event(
                    client_id,
                    display_name,
                    "registered",
                    "客户端首次上报 / Client registered",
                    now,
                )
                logger.info("发现新客户端：%s (%s)", display_name, client_id)
            else:
                self._conn.execute(
                    """
                    UPDATE clients SET
                        hostname = ?,
                        ip = ?,
                        platform = ?,
                        version = ?,
                        uptime_seconds = ?,
                        last_seen = ?,
                        heartbeat_count = heartbeat_count + 1,
                        online = 1,
                        offline_since = NULL,
                        alerted = 0,
                        recovery_pending = CASE WHEN ? = 1 THEN 1 ELSE recovery_pending END
                    WHERE client_id = ?
                    """,
                    (
                        display_name,
                        ip,
                        platform_name,
                        version,
                        uptime_seconds,
                        now,
                        1 if was_offline else 0,
                        client_id,
                    ),
                )
                if was_offline:
                    self._add_event(
                        client_id,
                        display_name,
                        "recovered",
                        "重新收到心跳 / Heartbeat recovered",
                        now,
                    )
                    logger.info("客户端恢复心跳：%s (%s)", display_name, client_id)

            return {
                "is_new": is_new,
                "was_offline": was_offline,
                "hostname": display_name,
            }

    def mark_offline_if_stale(
        self, client_id: str, now: float, threshold_seconds: int
    ) -> bool:
        """仅当客户端仍然在线且心跳确实过期时标记离线，避免与心跳竞争。"""
        cutoff = now - threshold_seconds
        with self._lock, self._conn:
            cursor = self._conn.execute(
                """
                UPDATE clients SET
                    online = 0,
                    offline_since = COALESCE(offline_since, last_seen),
                    alerted = 0,
                    recovery_pending = 0
                WHERE client_id = ? AND online = 1 AND last_seen <= ?
                """,
                (client_id, cutoff),
            )
            if cursor.rowcount == 0:
                return False
            row = self._get_row(client_id)
            if row is None:
                return False
            self._add_event(
                client_id,
                row["hostname"],
                "offline",
                f"超过 {threshold_seconds} 秒未收到心跳 / No heartbeat for {threshold_seconds}s",
                now,
            )
            return True

    def record_alert(
        self,
        client_id: str,
        success: bool,
        error: str,
        now: float,
    ) -> None:
        """记录一次掉线邮件的发送结果。失败时保留 alerted=0 以便重试。"""
        with self._lock, self._conn:
            row = self._get_row(client_id)
            if row is None:
                return
            if success:
                self._conn.execute(
                    """
                    UPDATE clients SET
                        alerted = 1,
                        last_alert_at = ?,
                        alert_count = alert_count + 1
                    WHERE client_id = ?
                    """,
                    (now, client_id),
                )
                self._add_event(
                    client_id,
                    row["hostname"],
                    "alert_sent",
                    "掉线邮件已发送 / Offline email sent",
                    now,
                )
            else:
                self._conn.execute(
                    "UPDATE clients SET last_alert_at = ? WHERE client_id = ?",
                    (now, client_id),
                )
                self._add_event(
                    client_id,
                    row["hostname"],
                    "alert_failed",
                    f"邮件发送失败 / Email failed: {error}",
                    now,
                )

    def mark_alert_disabled(self, client_id: str, now: float) -> None:
        """邮件未启用时记录事件，避免每个检查周期重复触发。"""
        with self._lock, self._conn:
            row = self._get_row(client_id)
            if row is None:
                return
            self._conn.execute(
                "UPDATE clients SET alerted = 1, last_alert_at = ? WHERE client_id = ?",
                (now, client_id),
            )
            self._add_event(
                client_id,
                row["hostname"],
                "alert_disabled",
                "邮件告警未启用 / Email alerts disabled",
                now,
            )

    def get_pending_recoveries(self) -> list[dict[str, Any]]:
        """取出需要发送恢复通知的客户端。"""
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT * FROM clients
                WHERE online = 1 AND recovery_pending = 1
                ORDER BY last_seen DESC
                """
            ).fetchall()
            return [dict(row) for row in rows]

    def finish_recovery(
        self, client_id: str, success: bool, error: str, now: float
    ) -> None:
        """清除恢复通知待发送标记。"""
        with self._lock, self._conn:
            row = self._get_row(client_id)
            if row is None:
                return
            self._conn.execute(
                "UPDATE clients SET recovery_pending = 0 WHERE client_id = ?",
                (client_id,),
            )
            self._add_event(
                client_id,
                row["hostname"],
                "recovery_sent" if success else "recovery_failed",
                "恢复邮件已发送 / Recovery email sent"
                if success
                else f"恢复邮件发送失败 / Recovery email failed: {error}",
                now,
            )

    # ------------------------------------------------------------------
    # 查询
    # ------------------------------------------------------------------
    def list_clients(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM clients ORDER BY online DESC, hostname COLLATE NOCASE"
            ).fetchall()
            return [dict(row) for row in rows]

    def get_client(self, client_id: str) -> Optional[dict[str, Any]]:
        with self._lock:
            row = self._get_row(client_id)
            return dict(row) if row else None

    def recent_events(self, limit: int = 20) -> list[dict[str, Any]]:
        safe_limit = max(1, min(int(limit), 100))
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM events ORDER BY id DESC LIMIT ?", (safe_limit,)
            ).fetchall()
            return [dict(row) for row in rows]

    def close(self) -> None:
        with self._lock:
            self._conn.close()
