"use strict";

/**
 * WatchDog 监控面板前端逻辑。
 * 每 5 秒拉取一次 /api/status，局部刷新页面，无需整页重载。
 */

const REFRESH_MS = 5000;
const REQUEST_TIMEOUT_MS = 8000;

const EVENT_META = {
  registered: { label: "首次上报 / Registered", cls: "info" },
  offline: { label: "判定离线 / Offline", cls: "danger" },
  alert_sent: { label: "掉线邮件已发送 / Offline email sent", cls: "danger" },
  alert_failed: { label: "邮件发送失败 / Email failed", cls: "warn" },
  alert_disabled: { label: "邮件告警未启用 / Email disabled", cls: "warn" },
  recovered: { label: "恢复心跳 / Recovered", cls: "ok" },
  recovery_sent: { label: "恢复邮件已发送 / Recovery email sent", cls: "ok" },
  recovery_failed: { label: "恢复邮件发送失败 / Recovery failed", cls: "warn" },
};

const $ = (id) => document.getElementById(id);
let refreshTimer = null;
let clockTimer = null;

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined && text !== null) node.textContent = String(text);
  return node;
}

function fmtNumber(value) {
  return Number(value || 0).toLocaleString("zh-CN");
}

function fmtDuration(seconds) {
  const total = Math.max(0, Math.floor(Number(seconds) || 0));
  if (total < 60) return `${total} 秒`;
  const minutes = Math.floor(total / 60);
  if (minutes < 60) return `${minutes} 分钟`;
  const hours = Math.floor(minutes / 60);
  if (hours < 24) return `${hours} 小时 ${minutes % 60} 分`;
  const days = Math.floor(hours / 24);
  return `${days} 天 ${hours % 24} 小时`;
}

function fmtAgo(timestamp) {
  const seconds = Math.max(0, Math.floor(Date.now() / 1000 - Number(timestamp)));
  if (seconds < 2) return "刚刚";
  if (seconds < 60) return `${seconds} 秒前`;
  return `${fmtDuration(seconds)}前`;
}

function fmtClock(timestamp) {
  return new Date(Number(timestamp) * 1000).toLocaleString("zh-CN", {
    hour12: false,
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
  });
}

function fmtFull(timestamp) {
  return new Date(Number(timestamp) * 1000).toLocaleString("zh-CN", {
    hour12: false,
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
  });
}

function setConn(state, text) {
  const box = $("conn");
  box.dataset.state = state;
  $("conn-text").textContent = text;
}

function setText(id, text) {
  const node = $(id);
  if (node) node.textContent = text;
}

function buildStatusCell(client) {
  const cell = el("td");
  const online = client.status === "online";
  const badge = el("span", `badge badge--${client.status}`);
  badge.appendChild(el("i"));
  badge.appendChild(document.createTextNode(online ? "在线" : "离线"));
  badge.appendChild(el("em", "", online ? "online" : "offline"));
  cell.appendChild(badge);
  if (!online && client.email_alerted) {
    cell.appendChild(el("span", "mail-flag", "邮件告警已发送 / emailed"));
  }
  return cell;
}

function buildClientCell(client) {
  const cell = el("td");
  cell.appendChild(el("div", "client-name", client.hostname || client.client_id));
  cell.appendChild(el("div", "client-id", client.client_id));
  return cell;
}

function buildSeenCell(client) {
  const cell = el("td");
  const online = client.status === "online";
  const ago = online
    ? fmtAgo(client.last_seen_ts)
    : `已离线 ${fmtDuration(client.offline_for)}`;
  const agoNode = el("span", "seen-ago", ago);
  agoNode.title = `最后心跳 / Last heartbeat: ${fmtFull(client.last_seen_ts)}`;
  cell.appendChild(agoNode);
  cell.appendChild(el("span", "seen-abs", fmtClock(client.last_seen_ts)));
  return cell;
}

function buildMissedCell(client, config) {
  const cell = el("td");
  const danger =
    Number(client.missed_heartbeats) >= Number(config.offline_after_misses);
  cell.appendChild(
    el("span", danger ? "missed is-danger" : "missed", client.missed_heartbeats)
  );
  return cell;
}

function buildPlatformCell(client) {
  const cell = el("td");
  cell.appendChild(el("span", "platform", client.platform || "—"));
  if (client.version) {
    cell.appendChild(el("span", "version", `v${client.version}`));
  }
  return cell;
}

function renderClients(data) {
  const tbody = $("client-rows");
  const table = document.querySelector(".clients-table");
  const empty = $("empty");
  const rows = [];

  for (const client of data.clients) {
    const tr = el(
      "tr",
      client.status === "online" ? "is-online" : "is-offline"
    );
    tr.appendChild(buildStatusCell(client));
    tr.appendChild(buildClientCell(client));
    tr.appendChild(el("td", "mono", client.ip || "—"));
    tr.appendChild(buildSeenCell(client));
    tr.appendChild(buildMissedCell(client, data.config));
    tr.appendChild(el("td", "beats", fmtNumber(client.heartbeat_count)));
    tr.appendChild(
      el(
        "td",
        "uptime",
        client.uptime_seconds == null
          ? "—"
          : fmtDuration(client.uptime_seconds)
      )
    );
    tr.appendChild(buildPlatformCell(client));
    rows.push(tr);
  }

  tbody.replaceChildren(...rows);
  const hasClients = data.clients.length > 0;
  table.hidden = !hasClients;
  empty.hidden = hasClients;
}

function renderEvents(events) {
  const list = $("events");
  const empty = $("events-empty");
  const items = [];

  for (const event of events) {
    const meta = EVENT_META[event.event_type] || {
      label: event.event_type,
      cls: "info",
    };
    const item = el("li", `event event--${meta.cls}`);
    item.appendChild(el("span", "event-dot"));

    const body = el("div", "event-body");
    const title = el("p", "event-title");
    title.appendChild(el("span", "event-client", event.hostname));
    title.appendChild(el("span", "event-label", meta.label));
    body.appendChild(title);
    // 事件类型已经说明了结果时，不再重复显示同一条消息
    if (event.message && event.message !== meta.label) {
      body.appendChild(el("p", "event-msg", event.message));
    }
    item.appendChild(body);

    const time = el("time", "", fmtAgo(event.created_at_ts));
    time.title = fmtFull(event.created_at_ts);
    item.appendChild(time);
    items.push(item);
  }

  list.replaceChildren(...items);
  list.hidden = items.length === 0;
  empty.hidden = items.length > 0;
}

function render(data) {
  const { stats, config } = data;
  setText("stat-total", fmtNumber(stats.total));
  setText("stat-online", fmtNumber(stats.online));
  setText("stat-offline", fmtNumber(stats.offline));
  setText("stat-beats", fmtNumber(stats.total_heartbeats));

  const hint =
    `心跳每 ${config.heartbeat_interval} 秒上报 · 连续丢失 ` +
    `${config.offline_after_misses} 次（${config.offline_threshold_seconds} 秒）判定离线 · ` +
    `邮件告警${config.email_alerts ? "已启用" : "未启用"}`;
  setText("threshold-hint", hint);
  setText(
    "footer-rule",
    `${config.heartbeat_interval}s heartbeat · offline after ${config.offline_after_misses} misses`
  );

  renderClients(data);
  renderEvents(data.events || []);
  setText("last-update", `更新于 / updated ${new Date().toLocaleTimeString("zh-CN", { hour12: false })}`);

  document.title =
    stats.offline > 0
      ? `(${stats.offline} 离线) WatchDog`
      : "WatchDog · 客户端心跳监控";
}

async function refresh() {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), REQUEST_TIMEOUT_MS);
  try {
    const response = await fetch("/api/status?events=20", {
      cache: "no-store",
      headers: { Accept: "application/json" },
      signal: controller.signal,
    });
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    const data = await response.json();
    render(data);
    setConn("connected", "实时连接 / Live");
  } catch (error) {
    console.error("刷新状态失败 / refresh failed:", error);
    setConn("error", "连接中断，重试中 / Reconnecting…");
  } finally {
    clearTimeout(timer);
    clearTimeout(refreshTimer);
    refreshTimer = setTimeout(refresh, REFRESH_MS);
  }
}

function updateClock() {
  $("footer-clock").textContent = new Date().toLocaleString("zh-CN", {
    hour12: false,
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
  });
}

document.addEventListener("visibilitychange", () => {
  if (!document.hidden) {
    clearTimeout(refreshTimer);
    refresh();
  }
});

window.addEventListener("beforeunload", () => {
  clearTimeout(refreshTimer);
  clearInterval(clockTimer);
});

updateClock();
clockTimer = setInterval(updateClock, 1000);
refresh();
