# Changelog

AlgoLens 的重要变更记录在此文件中。版本号遵循语义化版本，发布流程见
`docs/VERSIONING.md`。

## [Unreleased]

### Added

- `st.App` 多用户注册、登录、退出和 CF 归属验证。
- Argon2id 网站密码、摘要会话 token、CSRF、登录限速和账户锁定。
- AES-256-GCM 每用户 CF/DeepSeek 凭据、账号状态页和短生命周期客户端。
- schema 6、SQLite WAL、历史 owner 安全认领及备份迁移审计脚本。
- HTTP/WebSocket 统一认证与两账号租户隔离回归。

### Security

- 用户凭据密文绑定 user、字段和密钥版本，跨用户或跨字段替换会失败。
- 敏感凭据修改和删除要求当前网站密码；完整 Secret 不进入前端载荷。

### Planned

- T082 服务器灰度、现有 owner 数据核对、邀请测试和回滚演练。

## [0.2.0] - 2026-07-24

### Added

- `st.navigation` 四页界面、可收起材料栏和左右对话气泡。
- Codeforces 本人源码同步、公开题面导入和确定性推荐跳转。
- DeepSeek 快速/深度模式、学习节奏、可见进度和安全失败恢复。
- 生产 systemd 部署、SQLite 一致性备份和 Docker 备用方案。
- Nginx HTTPS、共享访问认证和 Let’s Encrypt IP 证书自动续期。
- V0.3 多用户需求、架构、数据模型、安全门槛与任务规划。

### Security

- 增加可重复运行的 secrets、私密路径和危险代码执行扫描。
- 生产 Streamlit 只监听回环地址，公网 `8501` 保持关闭。
