# AlgoLens 多用户升级规划

状态：T075～T081 已完成；T082 生产灰度与回滚演练待完成
版本目标：0.3.0
日期：2026-07-24

## 1. 目标

把当前受共享密码保护的单用户实例升级为小规模多用户服务：

- 用户使用自己的 Codeforces Handle 注册和登录。
- 注册用户名必须等于 Codeforces 返回的规范 Handle。
- 用户必须配置并验证自己的 CF API Key/Secret。
- 用户配置自己的 DeepSeek API Key，模型费用由用户自己的 Key 承担。
- 每名用户只能读取和修改自己的提交、复盘、画像、偏好和训练计划。
- 现有单用户数据可迁移，且上线失败时能回退到当前共享密码入口。

本阶段面向小规模邀请测试，不承诺大规模开放注册、商业化 SLA 或多实例
水平扩展。

## 2. 当前状态与切换原则

当前线上仍是：

```text
浏览器
→ Nginx HTTPS + 共享 Basic Auth
→ 127.0.0.1:8501
→ 单进程 Streamlit
→ 单份 SQLite
```

仅更新本文不会改变线上服务。完成全部多用户任务、安全测试和迁移演练
以前，不移除 Nginx Basic Auth。

目标状态：

```text
浏览器
→ Nginx HTTPS
→ Streamlit st.App / ASGI 认证中间件
   ├─ /auth/register
   ├─ /auth/login
   ├─ /auth/logout
   └─ Streamlit HTTP + WebSocket
        → 当前用户上下文
        → 按 user_id 隔离的 repositories
        ├─ CodeforcesClient（当前用户 CF 凭据）
        ├─ TutorAgent（当前用户 DeepSeek Key）
        └─ SQLite WAL（单进程、小规模）
```

## 3. 用户流程

### 3.1 注册

用户填写：

- Codeforces Handle
- AlgoLens 登录密码
- CF API Key
- CF API Secret
- DeepSeek API Key

注册流水线：

```text
输入校验与注册限速
→ user.info 查询并取得规范 Handle
→ 规范 Handle 的大小写折叠值做唯一性检查
→ 使用 CF Key/Secret 构造官方签名请求
→ user.status(handle=规范 Handle, includeSources=true)
→ 至少一条本人提交返回可验证源码
→ 加密保存用户 API 凭据
→ Argon2id 哈希保存网站密码
→ 创建 user、profile 和初始登录会话
→ 进入 AlgoLens
```

Codeforces 官方 API 说明签名请求需要 `apiKey`、`time` 和 `apiSig`；
`user.status` 的 `includeSources` 只允许请求本人账号。规划据此把
“签名有效且同一 Handle 至少返回一条源码”作为第一阶段的账号归属证明：

- [Codeforces API 认证](https://codeforces.com/apiHelp)
- [Codeforces user.status](https://codeforces.com/apiHelp/methods?locale=en&mobile=true)

只有 `user.info` 成功不能证明归属。仅比较输入用户名和 Handle 也不能
防止抢注，因此不得作为验证成功条件。

### 3.2 无历史提交账号

第一阶段不支持没有任何可验证本人源码的 CF 账号注册：

- 页面解释“无法证明账号归属”，而不是报成网络错误。
- 不创建半完成账户，不保存 API Secret。
- 后续可增加人工挑战流程，但不得自动提交代码或在比赛进行中引导提交。

### 3.3 登录与退出

- 登录名使用规范 CF Handle，比较时大小写不敏感。
- 密码连续失败触发账户级短时锁定和来源级限速。
- 成功登录设置随机、不透明的会话 Cookie。
- Cookie 必须为 `Secure`、`HttpOnly`、`SameSite=Lax`。
- 数据库只保存会话 token 的 SHA-256 摘要，不保存原始 token。
- 会话有绝对过期时间和空闲过期时间；退出立即撤销。
- 登录前只允许认证路由、静态资源和不泄露数据的健康检查。
- 未认证 WebSocket 必须在进入 Streamlit 会话前拒绝。

### 3.4 密钥设置

- CF API Key/Secret 和 DeepSeek API Key 均由用户自己提供。
- 页面只显示“已配置/未配置、最后验证时间和末尾少量字符”，绝不回显完整值。
- 更新时要求当前网站密码或近期登录。
- 删除凭据后，对应功能立即降级并给出可操作说明。
- DeepSeek Key 优先使用不产生模型 token 的方式校验；若接口不支持，
  则保存后在第一次真实调用时验证并明确错误。

### 3.5 密码恢复

第一阶段不引入邮箱：

- 用户可重新提交同一 Handle 的 CF API Key/Secret，通过相同归属验证后
  重设网站密码。
- CF 验证不可用时只能由服务器管理员执行审计后的人工重置。
- 管理员不能查看原密码、API Secret 或 DeepSeek Key。

## 4. 认证架构

采用当前 Streamlit 版本提供的 `st.App` ASGI 包装：

- 新增 `asgi_app.py`，保留 `app.py` 为 Streamlit 页面入口。
- Starlette 路由负责注册、登录、退出和 CSRF 表单。
- 纯 ASGI 中间件同时覆盖 HTTP 与 WebSocket，不使用只覆盖 HTTP 的
  页面级判断代替认证。
- 中间件从安全 Cookie 解析会话，在请求进入 Streamlit 前完成撤销、
  过期和用户状态检查。
- `app.py` 从只读会话上下文取得 `user_id`，再构建条件导航。
- `st.session_state` 只保存当前标签页 UI 状态，不作为登录事实源。

计划新增模块：

| 模块 | 职责 |
|---|---|
| `asgi_app.py` | `st.App`、认证路由、HTTP/WebSocket 中间件 |
| `auth_service.py` | 注册、密码哈希、登录、锁定、会话生命周期 |
| `credential_service.py` | API 凭据加密、解密、轮换和脱敏状态 |
| `user_context.py` | 从已验证会话获取当前用户，提供页面守卫 |
| `app_pages/account.py` | 当前用户凭据状态、更新、退出和安全说明 |

`app.py` 仍不放 SQL、密码算法、Cookie 解析或外部 HTTP 请求。

## 5. 数据隔离

新增顶级 `users` 表，`profiles` 与 `users` 一对一。业务数据继续通过
`profile_id` 关联，但每次 repository 操作必须同时带入当前 `user_id`
或经过已验证的 `profile_id` 所有权检查。

强制规则：

- 禁止“取最近 profile”“取全部 review”后在 UI 过滤。
- 所有列表、详情、更新和删除都必须在 SQL 条件中限定租户。
- 通过 URL、表单或 session state 传入的 ID 都是不可信输入。
- 全局 `problems` 和题库缓存可共享；提交、复盘、消息、错因、偏好、
  计划和模型调用记录必须隔离。
- 缓存键必须包含 `user_id`，或只缓存不含用户数据的全局公共数据。
- 任何跨用户访问返回统一的“未找到”，不泄露记录是否存在。

SQLite 在小规模阶段继续使用：

- 单个应用进程。
- 开启 WAL、外键、`busy_timeout` 和短事务。
- Codeforces 全局限流仍满足最多每两秒一次请求。
- 达到约 20 个并发会话、持续写锁冲突或需要多副本时，再评估
  PostgreSQL 和任务队列；不提前引入。

## 6. 凭据保护

### 6.1 网站密码

- 使用 Argon2id。
- 每个密码独立 salt。
- 参数由配置集中定义并可升级。
- 绝不记录密码、哈希或验证输入。

### 6.2 用户 API 凭据

- 使用服务器主密钥进行 AEAD 加密，规划采用 AES-256-GCM。
- 主密钥只来自生产环境变量，不写入 SQLite、Git、备份日志或页面。
- 每个字段使用独立随机 nonce。
- `user_id`、凭据类型和密钥版本作为关联数据，防止密文跨用户替换。
- 数据库保存密文、nonce、密钥版本、验证状态和更新时间。
- 解密只发生在发起对应外部请求前的最小作用域内。
- 不把解密后的 Key 放入 Streamlit 全局缓存、session state 或模型上下文。

### 6.3 备份

数据库备份包含加密后的用户凭据：

- 现有 SQLite 一致性备份流程继续使用。
- 主密钥不得与数据库备份保存在同一位置。
- 恢复演练必须同时验证密钥版本可用，但不得输出明文。
- 主密钥轮换需要批量重加密任务和可回滚检查点。

## 7. 计划数据表

详细字段见 `docs/DATA_MODEL.md`。计划新增：

- `users`
- `user_credentials`
- `auth_sessions`
- `auth_attempts`

现有核心表不复制一份“每用户数据库”，而是通过 `users → profiles`
的一对一关系和 repository 所有权校验隔离。

## 8. 现有数据迁移

线上当前有多个 `profiles`，不能自动假设都属于同一账号。上线前：

1. 一致性备份并记录表计数。
2. 项目所有者明确选择自己的规范 CF Handle。
3. 为该 Handle 创建首个 owner 用户并完成 CF 归属验证。
4. 只把匹配 profile 关联到 owner。
5. 其他 profile 先隔离为待处理记录，不自动合并或公开。
6. 扫描所有业务表，确认每条私有记录都能追溯到唯一 owner。
7. 在数据库副本完成迁移、回滚和旧版本恢复演练。

迁移不得覆盖或删除现有数据。

## 9. 上线步骤

```text
开发与单元测试
→ 脱敏数据库副本迁移演练
→ 本地 ASGI HTTP/WebSocket 认证测试
→ 服务器生成一致性备份
→ 部署新代码但保留 Nginx Basic Auth
→ owner 注册与历史数据核对
→ 邀请账号试用
→ 完整安全验收
→ 移除共享 Basic Auth
→ 观察登录失败、数据库锁和外部 API 错误
```

T082 完成并实际切换多用户入口时，应用版本才从当前 `0.2.x` 提升到
`0.3.0`。仅完成规划、schema 或隐藏在 Basic Auth 后的灰度不能提前发布
`0.3.0`。版本、Changelog、tag 和服务器记录遵守
`docs/VERSIONING.md`。

回滚时恢复旧 systemd 启动命令、旧 Nginx Basic Auth 配置和迁移前数据库
备份。任何一个回滚步骤未验证，不允许切换公网认证。

## 10. 任务顺序

任务以 `TASKS.md` 为准：

1. T074：冻结需求、架构和安全边界（本文）。
2. T075：认证数据模型与可回滚迁移。
3. T076：密码、会话和凭据加密原语。
4. T077：CF Handle 规范化与归属验证注册。
5. T078：`st.App` 认证路由及 HTTP/WebSocket 中间件。
6. T079：全 repository 租户隔离。
7. T080：每用户 API 客户端、设置页和登录后导航。
8. T081：迁移、安全、并发和失败路径测试。
9. T082：服务器灰度、数据迁移、移除共享密码与回滚演练。
10. T054：邀请 3～5 名真实用户完成试用。

## 11. 完成标准

- 两个账号使用不同 CF 与 DeepSeek 凭据，互相看不到任何私有数据。
- 用户名必须是 Codeforces 返回的规范 Handle。
- 错误 CF Secret、Key 与 Handle 不匹配、无可验证提交都不能注册。
- 重复 Handle（含大小写变化）不能注册。
- 未登录的 HTTP 和 WebSocket 都不能进入应用。
- 密码、会话 token、CF Secret、DeepSeek Key 不出现在日志、异常、
  Streamlit payload 或 Git 中。
- 修改 URL 中的记录 ID 不能跨用户读取或写入。
- 同一用户重复同步仍保持幂等。
- 两用户并发同步、复盘和模型调用不会串数据或串 Key。
- 现有 owner 数据迁移前后计数和关键记录一致。
- 旧单用户版本和数据库可按演练步骤恢复。

## 12. 明确不做

- 邮箱、短信验证码或第三方社交登录。
- 管理员查看用户 API Key、Secret、源码或模型对话。
- 多组织、训练组、角色权限和付费。
- 自动向 Codeforces 提交代码。
- 支持没有可验证本人提交的 CF 新账号注册。
- 多进程共享 SQLite 或多副本部署。
- 在认证完成前取消现有公网共享密码。

## 13. 预计工作量与风险

预计 30～45 小时，分 8 个实现任务和 1 个上线任务。主要风险：

- 历史 repository 存在未显式按用户过滤的查询。
- Streamlit WebSocket 必须和 HTTP 使用同一安全会话验证。
- 用户 API 凭据进入备份后，主密钥管理成为恢复链路的一部分。
- Codeforces 全局限流会让多人同时同步排队。
- 当前线上多个 profile 的归属需要项目所有者确认，不能自动猜测。
