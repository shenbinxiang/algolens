# AlgoLens 单用户服务器部署

本文记录当前已验证的生产部署：阿里云 Ubuntu 24.04、Python 3.12
虚拟环境、systemd 单进程托管、SQLite 持久化目录、Nginx HTTPS
反向代理和独立访问密码。

当前生产实例仍运行 V0.2 单用户入口。仓库已完成 V0.3 应用内登录和
多用户隔离，但生产 T082 灰度、owner 核对与回滚演练尚未完成。公网
必须继续保留 Nginx Basic Auth，不能把 Streamlit 的 `8501` 端口直接
开放到公网，也不要运行多个进程共享同一份 SQLite 数据库。

V0.3 的 T075～T081 已完成并通过本地回归，但尚未部署。完整
切换条件见 `docs/MULTI_USER_PLAN.md`；T082 完成以前不得移除本文的
共享 Basic Auth。

## 1. 已部署结构

```text
浏览器
  └─ https://118.31.185.8:443
       └─ Nginx + Basic Auth + Let's Encrypt IP 证书
            └─ 127.0.0.1:8501
                 └─ systemd: algolens.service
                      ├─ /opt/algolens/.venv
                      ├─ /opt/algolens/deploy/runtime/data/algolens.db
                      ├─ /opt/algolens/deploy/runtime/backups/
                      ├─ Codeforces API
                      └─ DeepSeek API
```

应用由无登录权限的 `algolens` 系统账户运行。systemd 负责开机启动、
失败重启和文件系统隔离；服务只监听服务器回环地址。

## 2. 服务器文件

```text
/opt/algolens/                         应用源码
/opt/algolens/.venv/                   Python 3.12 虚拟环境
/opt/algolens/deploy/.env.production   生产凭据，root:algolens 640
/opt/algolens/deploy/runtime/data/     SQLite，algolens:algolens 700
/opt/algolens/deploy/runtime/backups/  备份，algolens:algolens 700
/etc/systemd/system/algolens.service
/etc/systemd/system/algolens-backup.service
/etc/systemd/system/algolens-backup.timer
/etc/nginx/sites-available/algolens
/etc/nginx/algolens.htpasswd
/etc/letsencrypt/live/algolens-ip/
/etc/letsencrypt/renewal-hooks/deploy/reload-nginx-after-cert-renewal.sh
```

生产配置必须包含：

```text
DATABASE_PATH=/opt/algolens/deploy/runtime/data/algolens.db
APP_ENV=production
```

Key 和 Secret 只保存在 `.env.production`，不要提交到 Git、打印到日志
或复制进公开镜像。

## 3. 公网访问

打开：

```text
https://118.31.185.8/
```

浏览器会显示原生用户名/密码对话框。用户名为 `algolens`；生产密码只
单独交付，不写入仓库、部署文档或 Nginx 配置。认证文件只保存 bcrypt
哈希，权限为 `root:www-data 640`。

修改密码时在服务器交互输入新密码，避免把明文放进命令历史：

```bash
htpasswd -B /etc/nginx/algolens.htpasswd algolens
systemctl reload nginx.service
```

这是共享的单用户入口认证，不是应用内账号系统。不要把密码发给多名
用户共同使用；多人测试应隔离数据库和访问入口。

## 4. SSH 隧道应急访问

在自己的电脑运行：

```bash
ssh -i <private-key.pem> \
  -N \
  -L 18501:127.0.0.1:8501 \
  root@118.31.185.8
```

保持终端连接，然后打开：

```text
http://127.0.0.1:18501
```

如果本机 `18501` 被占用，可以换成其他本机端口；右侧服务器端口必须
保持 `127.0.0.1:8501`。

## 5. 服务操作

查看状态：

```bash
systemctl status algolens.service
systemctl status nginx.service
curl --fail http://127.0.0.1:8501/_stcore/health
ss -lntp sport = :8501
nginx -t
```

查看日志：

```bash
journalctl -u algolens.service --since today
journalctl -u nginx.service --since today
```

重启：

```bash
systemctl restart algolens.service
systemctl reload nginx.service
```

不要运行会展开或打印进程环境变量的诊断命令。

## 6. HTTPS 证书

公网 IP 使用 Let’s Encrypt 的短周期证书，当前证书有效期约 6 天。
Certbot 的 systemd timer 自动续期，成功续期后由 deploy hook 检查并
无中断重载 Nginx。

检查证书和定时器：

```bash
/snap/bin/certbot certificates
systemctl status snap.certbot.renew.timer
systemctl list-timers snap.certbot.renew.timer
```

模拟续期：

```bash
/snap/bin/certbot renew --dry-run --run-deploy-hooks
```

80 端口必须持续允许公网访问
`/.well-known/acme-challenge/`，否则短周期证书无法续期。其他 HTTP
请求会跳转到 HTTPS。

## 7. 备份

每日备份定时器：

```bash
systemctl status algolens-backup.timer
systemctl list-timers algolens-backup.timer
```

立即执行一次一致性备份：

```bash
systemctl start algolens-backup.service
systemctl show algolens-backup.service -p Result -p ExecMainStatus
```

备份脚本使用 SQLite Online Backup API，并在保存前运行
`PRAGMA integrity_check`。文件保存在
`/opt/algolens/deploy/runtime/backups/`，权限为 `600`，默认保留最近
7 份。

同一服务器磁盘上的备份不能防止整机或磁盘故障，仍应定期把备份加密
复制到另一台机器或对象存储。

## 8. 更新

1. 本地运行全量测试和安全检查。
2. 运行 `scripts/check_release_version.py`，记录 `VERSION` 和目标 commit SHA。
3. 在服务器生成数据库备份。
4. 同步明确的 Git tag/commit，排除 `.env`、数据库、`.git`、虚拟环境和缓存。
5. 如依赖变化，在服务器虚拟环境中安装
   `requirements.lock.txt`。
6. 更新 systemd unit 后执行 `systemctl daemon-reload`。
7. 重启应用并检查健康状态和实际页面。
8. 记录应用版本、commit SHA、schema version、备份路径和关键表计数。

依赖安装使用：

```bash
/opt/algolens/.venv/bin/python -m pip install \
  --index-url https://mirrors.aliyun.com/pypi/simple/ \
  --requirement /opt/algolens/requirements.lock.txt
```

## 9. 恢复

恢复前：

1. 停止 `algolens.service`。
2. 保留当前数据库的额外快照。
3. 对候选备份执行 `PRAGMA integrity_check`。
4. 用备份替换主数据库。
5. 恢复 `algolens:algolens` 所有者和 `600` 权限。
6. 启动服务并检查四个页面和数据计数。

如果发布执行了数据库迁移，回退代码时也要恢复发布前数据库，不能只
回退源码。

完整版本、GitHub tag、Changelog 和 Release 规则见
`docs/VERSIONING.md`。

## 10. Docker 备用方案

仓库保留 `Dockerfile` 和 `compose.yaml` 作为其他网络环境的备用部署
方案。当前阿里云服务器访问 Docker Hub 超时，因此实际生产实例不依赖
Docker；本次安装但未使用的 Docker、containerd 和 socket 服务均已
停用。

## 11. 当前验收结果

- `algolens.service` 为 `active` 和 `enabled`。
- `nginx.service` 为 `active` 和 `enabled`。
- Streamlit 只监听 `127.0.0.1:8501`。
- 公网访问 `118.31.185.8:8501` 超时。
- HTTP 入口返回 301 并跳转到 HTTPS。
- HTTPS 未认证返回 401；正确认证后首页返回 200，健康端点返回 `ok`。
- 浏览器信任的 IP 证书覆盖 `118.31.185.8`，自动续期 timer 已启用。
- 续期 dry run 和续期后的 Nginx reload hook 均成功。
- 经过 Nginx、HTTPS 和 Basic Auth 的 Streamlit WebSocket 握手为
  `OPEN`。
- 数据库迁移后为 schema 5，重启前后计数一致。
- 真实备份任务返回 `success`，备份完整性为 `ok`。
- 数据看板、题目复盘、错误画像和今日训练均可通过隧道打开。
- 浏览器控制台无错误。
- Codeforces 返回 HTTP 200；DeepSeek 未带认证请求返回 401，证明两条
  外部网络链路均可达。

## 12. V0.3 多用户切换预案

未来切换必须按以下顺序执行：

1. 在脱敏数据库副本完成认证 schema 迁移与回滚。
2. 明确当前多个 profile 中哪个 Handle 属于项目所有者，不自动合并。
3. 生成生产数据库一致性备份，并确认恢复命令可用。
4. 部署 `st.App` 认证入口，同时继续保留 Nginx Basic Auth。
5. owner 注册并核对提交、复盘、画像和计划计数。
6. 使用至少两个邀请账号完成跨用户越权和凭据路由验证。
7. 公网验证 HTTPS、登录 Cookie 和 Streamlit WebSocket。
8. 仅在 T081 安全门槛全部通过后移除共享 Basic Auth。
9. 执行一次旧 systemd、旧 Nginx 和迁移前数据库的完整回滚演练。

目标部署仍保持单进程和 `127.0.0.1:8501` 回环监听；多用户登录不等于
允许公开 8501，也不允许多个进程共享当前 SQLite。

### 12.1 灰度前本地验收

```bash
.venv/bin/python -m pytest -q tests/test_multi_user.py
.venv/bin/python -m pytest -q
.venv/bin/python -m compileall -q \
  asgi_app.py app.py ui_common.py app_pages src scripts tests
```

使用临时库启动时必须配置独立测试主密钥：

```bash
DATABASE_PATH=/tmp/algolens-v03-smoke.db \
AUTH_MASTER_KEY=<32-byte-url-safe-base64> \
APP_ENV=test \
.venv/bin/streamlit run asgi_app.py \
  --server.address=127.0.0.1 --server.port=8514 --server.headless=true
```

未登录访问 `/` 应返回 303 到 `/auth/login`，健康端点应返回 `ok`；
自动化测试还需确认未登录 WebSocket 以 4401 拒绝。

### 12.2 数据库迁移与恢复点

停止切换前先执行一致性备份。迁移脚本会再次生成一份备份，核对全部业务
表行数、外键、完整性、WAL 和未归属记录：

```bash
/opt/algolens/.venv/bin/python scripts/migrate_multi_user.py \
  --database /opt/algolens/deploy/runtime/data/algolens.db \
  --backup-directory /opt/algolens/deploy/runtime/backups/
```

输出不得包含密码或 API Key。`unowned_private_records` 在 owner 注册前
可以非零；owner 只有重新通过同一规范 CF Handle 的签名源码验证后，
才能认领完全匹配的历史 profile。其他 profile 继续保持未归属且不可见。

回滚前停止服务并保留当前 schema 6 数据库额外快照，然后恢复：

1. 灰度前的 `algolens.service`。
2. 灰度前的 Nginx Basic Auth 配置。
3. 迁移脚本输出的备份数据库。
4. 旧版本 commit/tag 对应源码和依赖。
5. 启动后核对健康、四个页面和迁移前业务表计数。

### 12.3 灰度顺序

1. 生成并独立备份 `AUTH_MASTER_KEY`，只写入
   `/opt/algolens/deploy/.env.production`，不得与数据库备份同位置。
2. 安装锁定的 `argon2-cffi`、`cryptography` 依赖。
3. 保存旧 systemd unit 和 Nginx 配置，执行数据库迁移审计。
4. 部署仓库中的 ASGI systemd unit，但继续保留 Nginx Basic Auth。
5. owner 使用自己的 CF/DeepSeek 凭据注册，核对历史数据计数。
6. 至少两个邀请账号完成同步、复盘和跨用户 ID 访问验证。
7. 验证 HTTPS Cookie、登录、退出、恢复和 Streamlit WebSocket。
8. 完整执行一次旧 unit、旧代理和迁移前数据库恢复，再重新进入灰度。
9. 只有以上结果全部记录通过后，才移除共享 Basic Auth 并发布 `0.3.0`。
