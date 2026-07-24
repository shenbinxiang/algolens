# AlgoLens 版本与发布管理

状态：当前生效
日期：2026-07-24

## 1. 版本来源

仓库根目录 `VERSION` 是应用版本的唯一事实源，格式为：

```text
MAJOR.MINOR.PATCH
```

当前版本：`0.2.0`。

`README.md`、部署记录或页面可以展示版本，但不得各自维护另一份版本号。
发布元数据检查脚本为：

```bash
.venv/bin/python scripts/check_release_version.py
```

## 2. 语义化版本规则

### MAJOR

用于不兼容的产品或数据契约变化，例如：

- 无法无损迁移的数据库结构变化。
- 移除公开支持的核心工作流。
- 改变隐私、账号所有权或 API 凭据责任边界。

### MINOR

用于向后兼容的新能力，例如：

- 新页面或完整业务流程。
- 新的可回滚数据库迁移。
- 新的外部平台适配器。
- V0.3 多用户注册和租户隔离完成上线。

### PATCH

用于兼容修复和不改变核心数据契约的改进，例如：

- Bug、安全加固和错误提示修复。
- 页面布局和性能优化。
- 部署脚本、测试和文档修正。

在 `0.x` 阶段，MINOR 仍可能包含显著架构变化；发布说明必须明确迁移和
回滚要求。

## 3. 独立版本轴

应用版本不能替代以下独立版本：

| 版本 | 事实源 | 规则 |
|---|---|---|
| 应用版本 | `VERSION` | 语义化版本 |
| 数据库 schema | SQLite schema version | 只递增，每次迁移幂等 |
| Prompt | `prompts/` 文件名与 `agent_runs.prompt_version` | 新行为新版本，不覆盖历史 |
| 凭据密钥 | `user_credentials.key_version`（V0.3 规划） | 支持轮换和重加密 |
| 部署版本 | Git commit SHA + Git tag | 精确对应服务器源码 |

数据库、Prompt 或加密密钥版本变化时，必须在 `CHANGELOG.md` 单独说明，
不能只增加应用版本。

## 4. 分支与提交

- `main` 始终对应已通过 CI 的可发布状态。
- 开发分支默认使用 `codex/<description>`。
- 一个任务对应一个聚焦提交；自然关联的连续发布任务可以合并为一个 PR，
  但 PR 描述必须列出全部任务。
- 不直接向 `main` 推送未审查的大型功能。
- 提交前显式选择文件，禁止把 `.env`、数据库、私钥、真实源码或评测结果
  加入版本控制。

推荐提交前缀：

```text
feat: fix: test: docs: refactor: chore:
```

## 5. Changelog

所有用户可见、安全、数据或部署变化先写入 `CHANGELOG.md` 的
`[Unreleased]`：

- `Added`
- `Changed`
- `Fixed`
- `Security`
- `Deprecated`
- `Removed`

发布时：

1. 把 `[Unreleased]` 内容移动到 `[X.Y.Z] - YYYY-MM-DD`。
2. 保留新的空 `[Unreleased]`。
3. 更新 `VERSION`。
4. 运行版本检查、全量测试和安全扫描。

## 6. GitHub 自动检查

`.github/workflows/ci.yml` 在 PR 和 `main` 推送时执行：

- Python 3.11 与 3.12 测试。
- 版本/Changelog 一致性检查。
- Python compileall。
- 全量 Pytest，其中包含 secrets 和危险能力扫描。

`.github/workflows/release.yml` 只在 `v*` 标签推送时执行：

1. 校验标签必须等于 `v$(cat VERSION)`。
2. 安装锁定依赖并运行全量测试与编译检查。
3. 通过后创建 GitHub Release 和自动生成的发布说明。

工作流权限遵循最小原则：CI 只读仓库；Release 仅获得创建 Release
所需的 `contents: write`。

## 7. 发布流程

```text
功能分支
→ Draft PR
→ CI
→ 人工检查 diff、迁移和安全影响
→ 合并 main
→ 确认 CHANGELOG 和 VERSION
→ 创建并推送 vX.Y.Z 标签
→ GitHub Release workflow
→ 服务器备份
→ 部署该标签对应 commit
→ 健康、数据和主链路验收
```

创建标签前：

```bash
.venv/bin/python scripts/check_release_version.py --tag v0.2.0
.venv/bin/python -m pytest -q
.venv/bin/python -m compileall -q app.py ui_common.py app_pages src scripts tests
```

## 8. 服务器发布记录

每次服务器部署必须记录：

- 应用版本。
- Git commit SHA。
- 数据库 schema version。
- 部署时间（UTC）。
- 迁移前备份路径。
- 健康检查和关键表计数。

不得用“服务器当前文件看起来一样”代替 commit SHA。生产源码必须能追溯
到 GitHub tag 或明确记录的 commit。

## 9. 回滚

发布前必须确认：

- 旧版本代码仍可取得。
- 数据库迁移是否向后兼容。
- 不兼容迁移已有发布前一致性备份。
- Nginx 和 systemd 配置有旧版本副本或仓库版本。

回滚顺序：

```text
停止新服务
→ 恢复目标 Git tag/commit
→ 必要时恢复迁移前数据库
→ 恢复对应配置
→ 启动单进程服务
→ 验证健康、数据计数和四个页面
```

V0.3 多用户切换必须额外恢复旧 Basic Auth 和迁移前数据库，详见
`docs/MULTI_USER_PLAN.md`。
