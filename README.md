# AlgoLens

AlgoLens 是面向 Codeforces 900～1600 分中文用户的单用户、本地优先训练复盘工具。它把“同步提交 → 发现薄弱点 → 引导复盘 → 确认错因 → 长期画像 → 今日训练”连成一个可重复的学习闭环。

当前仓库提供可运行的 MVP。功能进度以 [TASKS.md](TASKS.md) 为准。
当前应用版本由根目录 [VERSION](VERSION) 管理，变更记录见
[CHANGELOG.md](CHANGELOG.md)。

## 主要功能

- 匿名同步某个 Codeforces Handle 最近 1000 条公开提交元数据，重复同步不会产生重复记录。
- 配置本人的 Codeforces API Key/Secret 后，可额外同步本人的提交源码。
- 统计 rating、AC/WA、待补题、重复 WA 和有足够样本支持的薄弱标签。
- 从本人提交预填复盘材料，或导入已结束的普通公开 Codeforces 题面；无法导入时可手动填写。
- 使用 DeepSeek V4 进行中文 Tutor 复盘，支持学习节奏和思考强度选择。
- 只有用户确认的错因才进入本地长期画像，并生成可追溯的提交前检查清单。
- 确定性生成待补题、薄弱标签题和挑战题三类每日训练，并提供 Codeforces 跳转链接。

## 环境要求

- Python 3.11 或更高版本
- 能访问 Codeforces 的网络连接
- 一个公开的 Codeforces Handle
- 可选：DeepSeek API Key，用于 Tutor 复盘
- 可选：本人的 Codeforces API Key 和 Secret，用于同步本人源码

AlgoLens 是 Streamlit 本地网页。默认数据库为 `data/algolens.db`，首次启动会自动创建或迁移。

## 快速开始

以下命令都应在仓库根目录执行。

### macOS / Linux

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
cp .env.example .env
streamlit run app.py
```

### Windows PowerShell

```powershell
py -3.11 -m venv .venv
.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
Copy-Item .env.example .env
streamlit run app.py
```

启动后打开终端显示的地址，通常是 [http://localhost:8501](http://localhost:8501)。

第一次使用时：

1. 在左侧输入 Codeforces Handle，点击“同步最近提交”。
2. 在“数据看板”查看统计、薄弱标签和待补题。
3. 在“今日训练”生成三项训练，或从推荐题进入“题目复盘”。
4. 如需使用 Tutor，先按下一节配置 DeepSeek API Key，再重启应用。

没有任何 API Key 时，应用仍能启动，也能匿名同步公开提交元数据、查看统计和使用手动复盘材料；只有模型回复和本人源码同步不可用。

## 配置

复制 `.env.example` 后，在本机 `.env` 中填写需要的配置。进程环境变量优先于 `.env`。

| 配置项 | 默认值 | 用途 |
|---|---|---|
| `DEEPSEEK_API_KEY` | 空 | 启用 Tutor；不使用 Tutor 时可留空 |
| `DEEPSEEK_BASE_URL` | `https://api.deepseek.com` | DeepSeek OpenAI 兼容接口 |
| `DEEPSEEK_MODEL_FAST` | `deepseek-v4-flash` | 快速响应模型 |
| `DEEPSEEK_MODEL_PRO` | `deepseek-v4-pro` | 深度思考模型 |
| `DEEPSEEK_TIMEOUT_FAST_SECONDS` | `30` | 快速响应超时，范围 1～1800 秒 |
| `DEEPSEEK_TIMEOUT_DEEP_SECONDS` | `300` | 深度思考超时，范围 1～1800 秒 |
| `CODEFORCES_API_BASE_URL` | `https://codeforces.com/api` | Codeforces 官方 API 地址 |
| `CODEFORCES_API_KEY` | 空 | 本人认证同步；必须与 Secret 同时配置 |
| `CODEFORCES_API_SECRET` | 空 | 本人认证同步；必须与 Key 同时配置 |
| `DATABASE_PATH` | `data/algolens.db` | 本地 SQLite 数据库路径 |
| `APP_ENV` | `development` | `development`、`test` 或 `production` |

不要把填有真实凭据的 `.env` 提交到 Git。若只配置 Codeforces Key 或 Secret 其中一个，应用会拒绝启动并提示修正。

## 无 Key 体验演示数据

如果还没有合适的 Codeforces 数据，可以创建一份独立的合成演示数据库：

```bash
.venv/bin/python scripts/create_demo_data.py
DATABASE_PATH=data/algolens-demo.db .venv/bin/streamlit run app.py
```

Windows PowerShell：

```powershell
.venv\Scripts\python scripts\create_demo_data.py
$env:DATABASE_PATH="data/algolens-demo.db"
.venv\Scripts\streamlit run app.py
```

演示库包含一个明确标记的合成用户、5 条虚构提交元数据、2 条已确认的合成错因和当天 3 项训练。它不含 API Key 或真实用户源码；题号对应公开 Codeforces 题目，跳转链接可以正常使用。脚本只创建新数据库，同名文件存在时会拒绝覆盖。也可用 `--output` 指定其他新路径：

```bash
.venv/bin/python scripts/create_demo_data.py --output data/my-demo.db
```

演示数据能直接体验看板、错误画像和今日训练。Tutor 仍需配置 DeepSeek API Key。

## 项目结构

```text
app.py                         Streamlit 入口、导航和侧边栏同步
app_pages/                     数据看板、题目复盘、错误画像、今日训练
ui_common.py                   跨页面 UI 辅助
src/algolens/config.py         唯一读取环境变量的模块
src/algolens/database.py       SQLite 初始化、迁移和仓储操作
src/algolens/cf_client.py      Codeforces 官方 API 客户端
src/algolens/analytics.py      确定性统计和错误画像聚合
src/algolens/recommender.py    确定性训练推荐
src/algolens/tutor_agent.py    DeepSeek 调用、重试和调用记录
src/algolens/memory_service.py 候选错因确认与长期记忆
prompts/                       版本化 Tutor 提示词
scripts/create_demo_data.py    安全的合成演示数据库生成器
tests/                         Pytest 自动化测试
```

页面只负责展示和触发事件；业务服务处理同步、统计、推荐和复盘；SQLite 是本地事实源；外部请求集中在专用客户端中。更完整的边界说明见 [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)，数据表见 [docs/DATA_MODEL.md](docs/DATA_MODEL.md)。

## 数据与隐私

- DeepSeek 和 Codeforces 凭据只从本机环境变量或 `.env` 读取，不写入数据库或日志。
- 匿名同步只读取公开元数据；只有配置本人的 Codeforces 凭据后，才请求并保存本人源码。
- SQLite、源码和复盘记录默认只保存在本机。使用 Tutor 时，当前复盘所需的题面、思路、代码和必要记忆摘要会发送到配置的 DeepSeek 接口。
- 模型诊断先保存为候选；只有用户确认或修改确认后，才进入活动画像。
- 不展示或持久化 DeepSeek 原始 `reasoning_content`，只保存通过校验的最终回复。
- AlgoLens 不编译或运行用户代码，也不自动提交代码。题面、源码和模型内容都按不可信输入处理。
- `.env*`、SQLite 及 sidecar 文件、私钥、源码导出和本地评测结果均被 Git 忽略；`.env.example` 只保留空白模板。

公开仓库或分享代码前运行：

```bash
.venv/bin/python -m pytest -q tests/test_security.py
git status --short
```

若凭据曾被误提交，即使后来删除，也应立即在对应平台撤销并重新生成。

## 当前限制

- 第一版只支持单用户、中文界面和本地运行。
- 只支持 Codeforces，不支持 AtCoder、牛客或 LeetCode。
- 不提供在线代码执行、自动提交、多 Agent、向量数据库、登录权限、支付或排行榜。
- 比赛进行中不提供 AI 辅助。
- 不读取其他用户源码；匿名模式只能得到公开提交元数据。
- 题面自动导入只支持已结束的普通公开 Codeforces 比赛；私有比赛、Gym 和解析失败时需手动输入。
- Codeforces 和 DeepSeek 功能依赖网络及对应服务可用性。
- 项目尚未确定正式开源许可证，公开发布前仍需补充 `LICENSE`。

## 开发与测试

运行全部测试：

```bash
.venv/bin/python -m pytest -q
```

运行基础导入检查和安全检查：

```bash
.venv/bin/python -m compileall -q app.py ui_common.py app_pages src scripts tests
.venv/bin/python -m pytest -q tests/test_security.py
```

自动化测试会 mock 外部 API，不需要真实 DeepSeek 或 Codeforces 凭据，也不会运行用户代码。测试策略见 [docs/QUALITY.md](docs/QUALITY.md)。

## 贡献方式

1. 先阅读 [AGENTS.md](AGENTS.md)、[docs/PRD.md](docs/PRD.md)、[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) 和 [TASKS.md](TASKS.md)。
2. 从依赖已完成的最高优先级未完成任务中选择一项，一次只处理一个任务。
3. 保持改动小而清晰；不要顺手重构无关模块，也不要增加超出 MVP 范围的功能。
4. 新业务逻辑需要对应测试；外部 API 在测试中必须使用 mock。
5. 提交前运行相关测试和安全检查，并确认没有 `.env`、数据库、API Key、真实用户代码或本地评测结果进入 Git。
6. 在变更说明中写清功能、测试结果、已知限制和对应任务编号。

推荐提交前缀为 `feat`、`fix`、`test`、`docs`、`refactor` 或 `chore`。

## 开源许可

项目计划开源，但许可证尚未最终确认。首次公开发布前由项目所有者选择并添加正式 `LICENSE`，当前建议优先评估 MIT License。

## 单用户服务器部署

当前生产实例使用 Python 虚拟环境和 systemd 托管。Streamlit 只监听
服务器 `127.0.0.1:8501`，公网通过 Nginx、Let’s Encrypt HTTPS 和独立
访问密码进入；SSH 隧道保留为应急访问方式。仓库同时保留 Docker
Compose 备用方案。完整的服务器状态、访问、证书续期、数据库迁移、
备份、更新和回滚步骤见
[docs/DEPLOYMENT.md](docs/DEPLOYMENT.md)。

## V0.3 多用户规划

项目所有者已批准规划下一阶段的独立注册与多用户隔离，但该功能尚未
上线。目标是让用户使用规范 Codeforces Handle 注册，验证自己的 CF
API Key/Secret，配置自己的 DeepSeek API Key，并只访问自己的提交、
复盘、画像和训练计划。

在认证、密钥加密、租户隔离、历史数据迁移和回滚演练全部完成前，线上
继续使用当前共享访问密码。需求、架构、数据表、安全门槛和任务顺序见
[docs/MULTI_USER_PLAN.md](docs/MULTI_USER_PLAN.md)。

## 版本与 GitHub 发布

AlgoLens 使用语义化版本、`CHANGELOG.md`、Git tag 和 GitHub Actions：

- PR 与 `main` 推送会在 Python 3.11、3.12 上运行版本检查、编译检查和
  全量测试。
- 推送与 `VERSION` 一致的 `vX.Y.Z` 标签后，Release workflow 会重新
  验证并创建 GitHub Release。
- 数据库 schema、Prompt 和未来的凭据密钥版本保持独立，不与应用版本
  混用。

完整分支、Changelog、发布、服务器记录和回滚规则见
[docs/VERSIONING.md](docs/VERSIONING.md)。
