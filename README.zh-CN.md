# WatchDog 客户端心跳监控

[English](README.md) | **简体中文**

一个轻量、易部署的机器在线看门狗。

被监控机器上的客户端每 **10 秒**向远程服务器发送一次 HTTP 心跳；远程服务器使用
FastAPI 接收并持久化心跳，在网页上展示所有客户端状态。客户端连续丢失若干次心跳后，
服务器通过 163 邮箱发送告警邮件；客户端恢复后，再发送一封恢复邮件。

> **GPU 状态上报暂时关闭。** 被监控机器的 `nvidia-smi` 已损坏，当前客户端只上报心跳。
> 服务端协议保留了可选的 `gpu` 字段，后续可无痛扩展，详见
> [GPU 状态上报（暂缓）](#gpu-状态上报暂缓)。

---

## 目录

- [工作原理](#工作原理)
- [功能特性](#功能特性)
- [仓库结构](#仓库结构)
- [环境要求](#环境要求)
- [快速开始](#快速开始)
- [配置说明](#配置说明)
- [邮件告警](#邮件告警)
- [HTTP 接口](#http-接口)
- [监控面板](#监控面板)
- [部署说明](#部署说明)
- [GPU 状态上报（暂缓）](#gpu-状态上报暂缓)
- [安全说明](#安全说明)
- [常见问题](#常见问题)

---

## 工作原理

```text
 被监控机器（client）                            远程服务器（47.93.124.173:8000）
 ┌─────────────────────┐   POST /api/heartbeat  ┌──────────────────────────────────┐
 │ watchdog.py          │   每 10 秒一次          │ FastAPI 应用                     │
 │  - 主机名 / 运行时长 │ ─────────────────────> │  - SQLite 持久化                 │
 │  - 客户端 ID / token │ <───────────────────── │  - 后台 Monitor 任务             │
 └─────────────────────┘     200 OK (JSON)       │      - 丢 3 次心跳判定离线       │
                                                 │      - 163 SMTP 邮件告警         │
 浏览器                                          │      - 恢复邮件                  │
 ┌─────────────────────┐   GET /（每 5 秒）      │                                  │
 │ 监控面板             │ <───────────────────── │  - /api/status                   │
 └─────────────────────┘                         └──────────────┬───────────────────┘
                                                                │ SMTP SSL 465
                                                                ▼
                                                  alerts@example.com（可配置）
```

1. 客户端每 10 秒向 `/api/heartbeat` 发送一次 JSON 心跳。
2. 服务端把心跳写入 SQLite，并更新客户端状态。
3. 后台任务每 2 秒检查一次；最后一次心跳超过 `10 秒 × 3 = 30 秒` 时判定离线并发送邮件。
4. 客户端重新上报后发送恢复邮件，面板状态恢复为在线。
5. 浏览器每 5 秒请求 `/api/status`，局部刷新页面。

状态保存在 SQLite 中，服务端重启不会丢失客户端。监控任务启动时有 2 个心跳周期的
宽限期，避免服务重启造成误告警。

## 功能特性

- **协议简单** —— 一个 JSON POST；客户端只用标准库，不依赖任何第三方包。
- **策略可配置** —— 心跳间隔、离线阈值、检查周期、告警重试与重复间隔均可通过环境变量调整。
- **邮件告警** —— 163 SMTP SSL 发信；中英双语纯文本，包含主机名、IP、最后心跳、
  丢失次数和面板链接；恢复后发送恢复邮件。
- **状态持久化** —— SQLite（WAL 模式）保存客户端和最近 2000 条事件。
- **实时面板** —— 深色响应式 HTML/CSS/JS，不依赖 CDN，服务器无法访问公网时也能正常显示。
- **心跳鉴权** —— 可选共享令牌（`X-Watchdog-Token`），防止公网接口被随意写入。
- **systemd 就绪** —— 自带服务端 unit 和客户端用户级 unit。
- **一键部署** —— 推送 GitHub → 远程 `git pull` → 重启服务 → 健康检查。

## 仓库结构

```text
watch-dog/
├── client/
│   ├── watchdog.py             # 心跳客户端（仅标准库）
│   ├── config.example.json     # 客户端配置模板
│   ├── requirements.txt        # 无第三方依赖
│   └── run.sh                  # 开发启动脚本
├── server/
│   ├── app.py                  # FastAPI 应用、路由、生命周期
│   ├── settings.py             # WD_* 环境变量配置
│   ├── store.py                # SQLite 持久化
│   ├── monitor.py              # 离线判定与告警循环
│   ├── notifier.py             # 163 SMTP 发信 / 测试命令
│   ├── static/                 # 监控面板（index.html、style.css、app.js）
│   ├── .env.example            # 服务端配置模板（不含真实密码）
│   ├── requirements.txt
│   └── run.sh
├── deploy/
│   ├── deploy.sh               # 推送 + 远程拉取 + 重启 + 健康检查
│   ├── install_server.sh       # 在服务器安装 systemd 服务
│   ├── install_client.sh       # 在本机安装 systemd 用户服务
│   ├── watch-dog-server.service
│   └── watch-dog-client.service
├── README.md                   # 英文文档
└── README.zh-CN.md             # 本文档
```

## 环境要求

| 组件 | 要求 |
| --- | --- |
| 服务端 | Python 3.10+、FastAPI、Uvicorn（远程服务器自带环境已满足） |
| 客户端 | Python 3.8+、Linux（读取 `/proc/uptime`，失败时自动上报 `null`） |
| 邮箱 | 163 邮箱及其 **SMTP 授权码**（不是网页登录密码） |
| 服务守护 | 两端均使用 systemd（可选，用于自动重启） |

客户端刻意只使用 Python 标准库（`urllib`、`json`、`logging`、`signal` 等），
被监控机器无需安装任何依赖。

## 快速开始

### 1. 启动服务端

```bash
git clone git@github.com:Qiao712/watch-dog.git
cd watch-dog

cp server/.env.example server/.env
# 编辑 server/.env：
#   WD_SMTP_USER / WD_SMTP_PASSWORD / WD_ALERT_TO
#   WD_TOKEN（生成一个随机值）
#   WD_PUBLIC_URL（邮件里展示的面板地址）

python3 -m pip install -r server/requirements.txt
cd server
./run.sh
# 面板：http://127.0.0.1:8000/
```

正式启用告警前，先验证邮件配置：

```bash
cd server
python3 notifier.py
```

### 2. 启动客户端

```bash
cd watch-dog
cp client/config.example.json client/config.json
# 编辑 client/config.json：
#   server_url  -> http://<服务器IP>:8000
#   client_id   -> 唯一且稳定的名称（字母/数字/._:-）
#   token       -> 与服务端 WD_TOKEN 一致

cd client
python3 watchdog.py --config config.json --once   # 自检：只发一次
python3 watchdog.py --config config.json          # 持续发送
```

客户端会同时输出到 stdout 和 `client/logs/client.log`（滚动日志，单文件 2 MB，
最多 4 个文件）。

### 3. 安装为系统服务（推荐）

**服务端（远程，root）：**

```bash
ssh root@<服务器IP>
cd /root/watch-dog
./deploy/install_server.sh
systemctl status watch-dog-server
journalctl -u watch-dog-server -f
```

**客户端（被监控机器，无需 root）：**

```bash
cd /home/qiaohr/watch-dog
./deploy/install_client.sh
systemctl --user status watch-dog-client
journalctl --user -u watch-dog-client -f
```

`install_client.sh` 会把 unit 中的 `%h/watch-dog` 替换成实际项目路径，因此项目放在
其他目录也能直接使用。

## 配置说明

### 服务端环境变量

除 SMTP 凭据和收件人外，其余均有默认值。可写入 `server/.env`、项目根目录 `.env`
或 systemd 的 `EnvironmentFile`。

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `WD_HOST` | `0.0.0.0` | 监听地址（`python3 app.py` 使用） |
| `WD_PORT` | `8000` | 监听端口（`python3 app.py` 使用） |
| `WD_DB_PATH` | `data/watchdog.db` | SQLite 路径，相对 `server/` |
| `WD_HEARTBEAT_INTERVAL` | `10` | 预期心跳间隔（秒） |
| `WD_OFFLINE_AFTER_MISSES` | `3` | 丢失多少次判定离线，阈值 = 间隔 × 次数 |
| `WD_CHECK_INTERVAL` | `2.0` | 后台检查周期（秒） |
| `WD_EMAIL_ENABLED` | `true` | 邮件总开关 |
| `WD_SMTP_HOST` | `smtp.163.com` | SMTP 服务器 |
| `WD_SMTP_PORT` | `465` | 465 使用 SSL，其他端口使用 STARTTLS |
| `WD_SMTP_USER` | — | 163 登录账号 |
| `WD_SMTP_PASSWORD` | — | 163 SMTP 授权码 |
| `WD_ALERT_FROM` | 同账号 | 发件地址 |
| `WD_ALERT_TO` | — | 收件地址（当前实现只支持一个地址） |
| `WD_ALERT_REPEAT_MINUTES` | `30` | 持续离线时每隔多少分钟重复告警；`0` 表示只发一次 |
| `WD_ALERT_RETRY_SECONDS` | `60` | 发送失败后的重试间隔（秒） |
| `WD_TOKEN` | 空 | 设置后，心跳必须携带 `X-Watchdog-Token` |
| `WD_TIMEZONE` | `Asia/Shanghai` | 页面与邮件时间所用时区 |
| `WD_SITE_NAME` | `WatchDog` | 告警邮件中的发件人显示名 |
| `WD_PUBLIC_URL` | 空 | 邮件中附带的面板地址 |

### 客户端配置（`client/config.json`）

| 字段 | 默认值 | 说明 |
| --- | --- | --- |
| `server_url` | `http://127.0.0.1:8000` | 服务端基础地址 |
| `client_id` | 主机名 | 唯一 ID；非法字符会替换为 `-` |
| `token` | 空 | 服务端启用 `WD_TOKEN` 时必须一致 |
| `heartbeat_interval` | `10` | 心跳间隔（秒），≥ 1 |
| `request_timeout` | `5` | HTTP 超时，必须 **小于** 心跳间隔 |
| `log_file` | `logs/client.log` | 滚动日志路径，相对 `client/` |

环境变量覆盖：`WATCHDOG_SERVER_URL`、`WATCHDOG_CLIENT_ID`、`WATCHDOG_TOKEN`、
`WATCHDOG_INTERVAL`、`WATCHDOG_TIMEOUT`、`WATCHDOG_LOG_FILE`。
命令行覆盖：`--server`、`--client-id`、`--token`、`--interval`、`--timeout`、
`--once`、`--verbose`。

## 邮件告警

服务端通过 `smtp.163.com:465`（SSL）和邮箱的 SMTP 授权码发信。

- **掉线告警** —— 超过阈值时发送一次，包含主机名、客户端 ID、IP、平台、最后心跳、
  失联时长、丢失次数、阈值和服务器时间。
- **重复提醒** —— 持续离线时每 `WD_ALERT_REPEAT_MINUTES` 分钟重复一次（默认 30，
  设为 `0` 关闭）。
- **恢复邮件** —— 离线后重新收到心跳时发送。
- **失败重试** —— SMTP 发送失败会记录事件，并在 `WD_ALERT_RETRY_SECONDS`（默认 60 秒）
  后重试。
- **面板链接** —— 配置 `WD_PUBLIC_URL` 后附在邮件末尾。

不启动监控也可以单独测试邮件：

```bash
cd server
python3 notifier.py
```

若 163 返回 `535 Error: authentication failed`，说明填的不是 SMTP 授权码。请在 163
网页版设置中开启 POP3/SMTP/IMAP 并生成新的授权码。如果没收到邮件，请检查垃圾箱。

## HTTP 接口

交互式文档：`http://<服务器>:8000/docs`。

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| `POST` | `/api/heartbeat` | 注册 / 更新一次心跳 |
| `GET` | `/api/status?events=20` | 面板数据：客户端、统计、配置、事件 |
| `GET` | `/api/clients` | 仅返回客户端列表 |
| `GET` | `/api/health` | 健康检查 |
| `GET` | `/` | 监控面板 HTML |

心跳示例：

```bash
curl -X POST http://47.93.124.173:8000/api/heartbeat \
  -H 'Content-Type: application/json' \
  -H 'X-Watchdog-Token: <token>' \
  -d '{
    "client_id": "iic-bc-3090-05",
    "hostname": "iic-bc-3090-05",
    "platform": "Linux 6.8.0 (x86_64)",
    "version": "1.0.0",
    "uptime_seconds": 67861.7
  }'
```

响应：

```json
{
  "ok": true,
  "client_id": "iic-bc-3090-05",
  "registered": false,
  "recovered": false,
  "server_time": 1797757599.21,
  "server_time_iso": "2026-12-20T17:06:39+08:00",
  "heartbeat_interval": 10,
  "offline_after_misses": 3,
  "offline_threshold_seconds": 30
}
```

可选的 `gpu` 对象当前会被接受但客户端不发送、服务端也不落库。令牌缺失或错误返回 `401`。

## 监控面板

`http://47.93.124.173:8000/` —— 每 5 秒自动刷新：

- 概览卡片：客户端总数、在线、离线、累计心跳；
- 每个客户端：状态徽章、主机名 + ID、IP、最后心跳（相对 + 绝对时间）、丢失心跳数、
  累计心跳、主机运行时长、平台与版本；
- 最近事件：注册、离线、邮件发送成功/失败/未启用、恢复；
- 页脚显示当前心跳策略与服务器时钟。

页面完全自包含：不使用 CDN、不需要构建、不依赖前端框架。

## 部署说明

本项目当前部署信息：

- GitHub 仓库：`git@github.com:Qiao712/watch-dog.git`
- 远程主机：`root@47.93.124.173`，代码目录 `/root/watch-dog`
- 公网面板：`http://47.93.124.173:8000/`
- systemd 服务：`watch-dog-server.service`
- 本机客户端：systemd **用户级**服务 `watch-dog-client.service`

### 服务器首次部署

```bash
# 1. 在开发机推送仓库（SSH remote）
git remote set-url origin git@github.com:Qiao712/watch-dog.git
git push -u origin main

# 2. SSH 登录服务器，用 git 克隆
ssh root@47.93.124.173
git clone git@github.com:Qiao712/watch-dog.git /root/watch-dog

# 3. 创建服务端密钥文件（不要提交到 git）
cd /root/watch-dog
cp server/.env.example .env
chmod 600 .env
vi .env        # 填写 WD_SMTP_USER、WD_SMTP_PASSWORD、WD_ALERT_TO、WD_TOKEN 等
```

服务器需要能访问 `smtp.163.com:465`。原先占用 8000 端口的旧应用
（`/root/question-bank-system/app.py`，PID 53680）已停止，以便 WatchDog 监听该端口：

```bash
ss -ltnp | grep ':8000 '
kill <旧进程PID>          # 优雅停止
# kill -9 <旧进程PID>     # 仅在无法退出时使用
```

安装并启动服务：

```bash
cd /root/watch-dog
./deploy/install_server.sh
```

脚本检测到 8000 端口被其他进程占用时会拒绝启动。

### 日常更新

```bash
cd /home/qiaohr/watch-dog
./deploy/deploy.sh
```

脚本依次执行：语法检查、`git push`、远程 `git pull --ff-only`、
`systemctl restart watch-dog-server`、`GET /api/health`。不会覆盖
`/root/watch-dog/.env` 和 SQLite 数据库（两者均未纳入 git）。

## GPU 状态上报（暂缓）

最初需求还包含“每分钟上报一次 GPU 状态”。当前被监控机器的 NVIDIA 驱动 /
`nvidia-smi` 已损坏（执行会卡住），因此暂不采集：

- 客户端不会调用 `nvidia-smi` 或 NVML；
- 心跳协议保留了可选的 `gpu` 对象，后续扩展不会破坏现有服务端；
- 驱动修复后，可增加带硬超时的 GPU 采集（利用率、显存、温度），最多每 60 秒随心跳
  上报一次，并为客户端表增加一列（例如 `gpu_json`）持久化。

## 安全说明

- `server/.env`、`client/config.json`、`data/`、`logs/` 已被 `.gitignore` 排除；
  仓库中只提交 `.env.example`。
- 8000 端口上的面板和只读接口是公开的，会暴露主机名、IP、平台和心跳时间，请勿将端口
  扩散到不必要的范围。写入接口由 `WD_TOKEN` 保护。
- SMTP 授权码等同于密码，泄露后请立即在 163 邮箱中重置。
- 为方便免密 `git pull` 和 systemd 操作，已给 `root@47.93.124.173` 安装本机 SSH 公钥；
  如不需要，请删除 `~/.ssh/authorized_keys` 中对应条目。
- 如果部署策略允许，建议用非 root 用户运行服务端；当前 unit 使用 root 仅因为项目位于
  `/root` 下。

## 常见问题

| 现象 | 排查方向 |
| --- | --- |
| `401 invalid X-Watchdog-Token` | 对比 `client/config.json` 的 token 与 `server/.env` 的 `WD_TOKEN` |
| 面板没有客户端 | 客户端服务是否运行：`journalctl --user -u watch-dog-client -f`；`curl http://<server>:8000/api/health` |
| 客户端日志 `network error` | 服务器防火墙/安全组是否放行 TCP 8000；服务端是否运行 |
| 没收到掉线邮件 | 运行 `python3 server/notifier.py`；检查 163 授权码、垃圾箱、`journalctl -u watch-dog-server` |
| `Address already in use` | `ss -ltnp \| grep :8000`；先停掉旧进程再启动 |
| 每个检查周期都发邮件 | `WD_ALERT_RETRY_SECONDS` 太小或 SMTP 持续失败；查看面板事件 |
| 时间显示不对 | 设置 `WD_TIMEZONE=Asia/Shanghai`；用 `timedatectl` 检查服务器时钟 |
| 服务端重启后误告警 | 客户端应在 2 个心跳周期内重连；检查网络与启动宽限期 |

---

本项目为 `iic-bc-3090-05` 主机与阿里云服务器 `47.93.124.173` 维护。
英文文档见 [README.md](README.md)。
