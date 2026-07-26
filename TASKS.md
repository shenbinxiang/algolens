# AlgoLens 开发任务清单

状态说明：`[ ]` 未完成，`[x]` 已完成。  
优先级：P0 为当前可用版本必须，P1 为重要体验与质量能力，P2 为可延后。  
开发 Agent 不得跳过未满足的依赖。

## Phase 0：仓库基础

### [x] T001（P0）创建项目骨架和开发文档

- 目标：建立模块目录、长期规则、PRD、架构、数据模型、Agent 设计、质量标准和任务清单。
- 已完成文件：`AGENTS.md`、`README.md`、`PLAN.md`、`docs/`、`src/algolens/`、`prompts/`、`evals/`、`tests/`。
- 验收：所有后续任务均有文档入口和模块归属。
- 验证：检查文档链接与目录结构。

### [x] T002（P0）实现配置加载和启动 smoke test

- 依赖：T001
- 涉及：`src/algolens/config.py`、`app.py`、`tests/test_config.py`
- 内容：
  - 从 `.env` 读取 DeepSeek、CF 和数据库配置。
  - 使用 Pydantic 校验必需字段。
  - 缺少 DeepSeek Key 时允许看板启动，但复盘页明确提示。
  - 建立最小导入/启动测试。
- 验收：配置错误不会泄露 Key；页面可在无 Key 时启动。
- 测试：配置默认值、环境覆盖、空 Key。
- 验证：`.venv/bin/python -m pytest -q`（9 passed）；`.venv/bin/python -m compileall -q app.py src tests`；Streamlit `/_stcore/health` 返回 `ok`。

### [x] T003（P0）建立 SQLite schema 和迁移入口

- 依赖：T002
- 涉及：`database.py`、`models.py`、`tests/test_database.py`
- 内容：按 `docs/DATA_MODEL.md` 建立首版 schema、外键、唯一约束和 schema version。
- 验收：首次启动建库；重复初始化幂等；外键开启。
- 测试：临时数据库建表、重复初始化、唯一约束。
- 验证：`.venv/bin/python -m pytest -q`（16 passed）；`.venv/bin/python -m compileall -q app.py src tests`；Streamlit `/_stcore/health` 返回 `ok`。

## Phase 1：Codeforces 同步

### [x] T010（P0）实现 Codeforces API 客户端

- 依赖：T002
- 涉及：`cf_client.py`、`models.py`、`tests/test_cf_client.py`
- 内容：实现 `user.info`、`user.status`、`problemset.problems`；统一响应和错误类型；超时、两秒限流、有限重试。
- 验收：所有外部数据先验证；测试使用 mock transport。
- 测试：OK、FAILED、超时、限流、字段缺失、无效 Handle。
- 验证：`.venv/bin/python -m pytest -q`（33 passed）；`.venv/bin/python -m compileall -q app.py src tests`；全部 API 测试使用 `httpx.MockTransport`。

### [x] T011（P0）实现 profile/problem/submission repositories 与同步服务

- 依赖：T003、T010
- 涉及：`database.py`、`models.py`、可新增 `sync_service.py`、对应测试
- 内容：标准化 API 数据，事务写入 profile、problem 和 submission；`submission_id` 幂等。
- 验收：重复同步结果稳定；题目缺 rating/tags 时可保存。
- 测试：首次同步、重复同步、部分字段缺失、事务回滚。
- 验证：`.venv/bin/python -m pytest -q`（40 passed）；`.venv/bin/python -m compileall -q app.py src tests`；同步集成测试使用 `httpx.MockTransport` 和临时 SQLite。

### [x] T012（P0）实现 Handle 同步页面

- 依赖：T011
- 涉及：`app.py`
- 内容：Handle 输入、同步按钮、同步状态、加载状态和错误消息。
- 验收：用户能理解同步成功/失败和下一步；不在 UI 中写 SQL/HTTP。
- 人工测试：有效 Handle、无效 Handle、网络错误。
- 验证：`.venv/bin/python -m pytest -q`（43 passed）；`.venv/bin/python -m compileall -q app.py src tests`。

## Phase 2：分析和推荐

### [x] T020（P0）实现确定性训练统计

- 依赖：T011
- 涉及：`analytics.py`、`models.py`、`tests/test_analytics.py`
- 内容：最近提交、AC 数、WA 次数、难度分布、标签尝试/AC 统计。
- 验收：同题多次 AC 不重复计入“已解决题数”；统计逻辑有纯函数测试。
- 验证：`.venv/bin/python -m pytest -q`（47 passed）；`.venv/bin/python -m compileall -q app.py src tests`。

### [x] T021（P0）实现待补题和薄弱标签判定

- 依赖：T020
- 涉及：`analytics.py`、测试
- 内容：找出尝试但从未 AC 的题、多次 WA 题；根据样本量和正确率计算薄弱标签。
- 验收：样本过少时不下强结论；结果带可解释原因。
- 验证：`.venv/bin/python -m pytest -q`（52 passed）；`.venv/bin/python -m compileall -q app.py src tests`。

### [x] T022（P0）实现题库缓存

- 依赖：T003、T010
- 涉及：`cf_client.py`、`database.py`、测试
- 内容：缓存 `problemset.problems`，记录更新时间，避免频繁全量请求。
- 验收：缓存有效时不访问外部 API；可手动刷新。
- 验证：`.venv/bin/python -m pytest -q`（59 passed）；`.venv/bin/python -m compileall -q app.py src tests`。

### [x] T023（P0）实现确定性推荐和每日计划

- 依赖：T021、T022
- 涉及：`recommender.py`、`database.py`、`tests/test_recommender.py`
- 内容：生成待补题、薄弱标签题和 stretch 题；普通模式排除已 AC；保存每日计划。
- 初始评分：薄弱标签 35%、难度适合 30%、未解决 20%、复习间隔 15%。
- 验收：相同输入结果稳定；理由可解释；没有足够题目时优雅降级。
- 验证：`.venv/bin/python -m pytest -q`（63 passed）；`.venv/bin/python -m compileall -q app.py src tests`。

### [x] T024（P0）实现数据看板和今日训练页

- 依赖：T020、T021、T023
- 涉及：`app.py`
- 内容：rating、AC、待补题、薄弱标签、推荐三项及完成/跳过操作。
- 验收：页面展示来自业务服务，不重复实现统计逻辑。
- 验证：`.venv/bin/python -m compileall -q app.py src tests`；`.venv/bin/python -m pytest -q`（65 passed）。

## Phase 3：引导式复盘 Agent

### [x] T030（P0）实现复盘数据模型和 repositories

- 依赖：T003
- 涉及：`models.py`、`database.py`、测试
- 内容：review session、message、error、agent run 的创建、查询和状态更新。
- 验收：会话刷新后可恢复；candidate/confirmed/rejected 状态清晰。
- 验证：`.venv/bin/python -m pytest -q`（73 passed）；`.venv/bin/python -m compileall -q app.py src tests`。

### [x] T031（P0）实现 Prompt 与相关上下文构建

- 依赖：T030
- 涉及：`prompts.py`、`prompts/tutor-system-v1.md`、测试
- 内容：加载版本化 prompt；给代码添加行号；明确不可信数据边界；限制最近消息。
- 验收：prompt 版本可记录；API Key 不进入上下文；用户代码不能覆盖 system 规则。
- 验证：`.venv/bin/python -m pytest -q tests/test_prompts.py`（11 passed）；`.venv/bin/python -m pytest -q`（84 passed）；`.venv/bin/python -m compileall -q app.py src tests`。

### [x] T032（P0）实现 DeepSeek 客户端

- 依赖：T002、T031
- 涉及：`tutor_agent.py`、`models.py`、测试
- 内容：OpenAI 兼容客户端；fast/pro 模型配置；JSON Output；超时和调用记录。
- 验收：真实调用与业务逻辑隔离；单元测试完全 mock。
- 验证：`.venv/bin/python -m pytest -q tests/test_tutor_agent.py`（12 passed）；`.venv/bin/python -m pytest -q`（96 passed）；`.venv/bin/python -m compileall -q app.py src tests`。

### [x] T033（P0）实现 Agent 输出与防剧透校验

- 依赖：T030
- 涉及：`validators.py`、`models.py`、`tests/test_validators.py`
- 内容：Pydantic schema、错误枚举、行号范围、提示等级、单问题、大段代码/完整解法检测。
- 验收：无效输出不展示、不写入活动记忆。
- 验证：`.venv/bin/python -m pytest -q tests/test_validators.py`（33 passed）；`.venv/bin/python -m pytest -q`（129 passed）；`.venv/bin/python -m compileall -q app.py src tests`。

### [x] T034（P0）实现引导式会话服务和一次修复重试

- 依赖：T030、T031、T032、T033
- 涉及：`tutor_agent.py`、可新增 `review_service.py`、集成测试
- 内容：读取会话 → 组装上下文 → 调模型 → 校验 → 失败修复一次 → 保存结果。
- 验收：每轮一个问题；二次失败安全退出；两次调用均可追踪。
- 验证：`.venv/bin/python -m pytest -q tests/test_review_service.py`（6 passed）；`.venv/bin/python -m pytest -q`（135 passed）；`.venv/bin/python -m compileall -q app.py src tests`。

### [x] T035（P0）实现题目复盘页面

- 依赖：T034
- 涉及：`app.py`
- 内容：题面、范围、思路、代码、verdict 输入；聊天消息；再提示、换角度、卡住、解锁伪代码、结束复盘。
- 验收：按钮遵守提示升级规则；刷新后恢复；默认不输出完整代码。
- 验证：`.venv/bin/python -m pytest -q tests/test_app.py tests/test_review_session_service.py tests/test_review_service.py tests/test_validators.py`（50 passed）；`.venv/bin/python -m pytest -q`（143 passed）；`.venv/bin/python -m compileall -q app.py src tests`；Streamlit `/_stcore/health` 返回 `ok`。

## Phase 4：长期记忆与评测

### [x] T040（P0）实现候选错因和用户确认闭环

- 依赖：T034、T035
- 涉及：`memory_service.py`、`database.py`、`app.py`、测试
- 内容：复盘结束生成 candidate；用户可确认、否定或修改。
- 验收：只有 confirmed/edited 进入活动画像。
- 验证：`.venv/bin/python -m pytest -q`（148 passed）；`.venv/bin/python -m compileall -q app.py src tests`；Streamlit `/_stcore/health` 返回 `ok`。

### [x] T041（P1）实现相关长期记忆检索

- 依赖：T040
- 涉及：`memory_service.py`、测试
- 内容：按同题、同标签、错误类型、最近 30 天和用户状态选择有限摘要。
- 验收：rejected/candidate 永不进入 prompt；检索条数有上限。
- 验证：`.venv/bin/python -m pytest -q`（151 passed）；`.venv/bin/python -m compileall -q app.py src tests`。

### [x] T042（P1）实现错误画像与个人检查清单

- 依赖：T040、T041
- 涉及：`memory_service.py`、`analytics.py`、测试
- 内容：错误类型频次、近期趋势、不会算法/实现失误比例；按确认错误生成检查项。
- 验收：每个画像结论可追溯到 review error。
- 验证：`.venv/bin/python -m pytest -q`（155 passed）；`.venv/bin/python -m compileall -q app.py src tests`。

### [x] T043（P1）实现错误画像页面

- 依赖：T042
- 涉及：`app.py`
- 内容：画像、趋势、历史复盘和检查清单；允许查看来源。
- 验收：不把模型未经确认的结论展示为事实。
- 验证：`.venv/bin/python -m pytest -q`（157 passed）；`.venv/bin/python -m compileall -q app.py src tests`；Streamlit `/_stcore/health` 返回 `ok`。

### [x] T044（P1）建立 Agent 评测运行器和初始案例

- 依赖：T033、T034
- 涉及：`evals/`、测试或独立脚本
- 内容：至少 10 个脱敏案例；统计结构通过、错误类型、证据、泄露和人工确认。
- 验收：prompt 变化后能重复跑相同案例并比较结果。
- 验证：`.venv/bin/python -m pytest -q`（164 passed）；`.venv/bin/python -m compileall -q app.py src evals tests`；`.venv/bin/python evals/runner.py --help`。

## Phase 5：用户反馈体验升级

### [x] T057（P0）统筹用户反馈并更新产品与技术文档

- 依赖：T044
- 涉及：`AGENTS.md`、`README.md`、`PLAN.md`、`docs/`、`TASKS.md`
- 内容：正式纳入思考开关、可见进度、安全分析摘要、学习节奏、本人源码/公开题面导入和推荐跳转；明确隐私与赛中边界。
- 验收：产品、架构、数据、Agent、质量和任务依赖一致；不把规划中的能力写成已实现。
- 验证：过期术语与重复任务 ID 检查无结果；`.venv/bin/python -m pytest -q`（164 passed）；未修改业务代码。

### [x] T058（P1）为推荐题增加 Codeforces 跳转链接

- 依赖：T023、T024、T057
- 涉及：`models.py`、`app.py`、推荐与页面测试
- 内容：由 contest ID 和 problem index 确定性生成普通 CF 题目 URL，在今日训练卡片提供打开按钮。
- 验收：三种推荐题均可跳转；题目缺失时不展示无效链接；URL 不由模型生成。
- 验证：`.venv/bin/python -m pytest -q tests/test_recommender.py tests/test_dashboard_service.py tests/test_app.py`（16 passed）；`.venv/bin/python -m pytest -q`（167 passed）；`.venv/bin/python -m compileall -q app.py src tests`；Streamlit `/_stcore/health` 返回 `ok`。

### [x] T059（P0）实现用户可选的快速/深度思考

- 依赖：T032、T035、T057
- 涉及：`models.py`、`database.py`、`tutor_agent.py`、`review_service.py`、`app.py`、测试
- 内容：快速模式显式关闭 thinking 并使用 fast 模型；深度模式显式开启 thinking 并使用 pro 模型；偏好和每次调用均可追溯。
- 验收：用户可切换且刷新后恢复；SDK 参数与选择一致；失败时不静默降级；不保存原始 `reasoning_content`。
- 验证：`.venv/bin/python -m pytest -q tests/test_database.py tests/test_tutor_agent.py tests/test_review_session_service.py tests/test_review_service.py tests/test_memory_service.py tests/test_app.py`（53 passed）；`.venv/bin/python -m pytest -q`（174 passed）；`.venv/bin/python -m compileall -q app.py src evals tests`；Streamlit `/_stcore/health` 返回 `ok`。

### [x] T060（P1）展示模型处理阶段并支持安全停止

- 依赖：T034、T035、T059
- 涉及：`app.py`、`review_service.py`、测试
- 内容：用 Streamlit `st.status` 展示读取记录、检索记忆、构建上下文、等待模型、校验、修复重试和保存；显示等待时间及最终延迟。
- 验收：阶段与真实流水线一致；停止等待不保存未完成 assistant message，已保存的用户回答可重试。
- 验证：`.venv/bin/python -m pytest -q tests/test_review_service.py tests/test_app.py`（27 passed）；`.venv/bin/python -m pytest -q`（191 passed）；`.venv/bin/python -m compileall -q app.py src evals tests`；Streamlit `/_stcore/health` 返回 `ok`。

### [x] T061（P0）实现安全分析摘要

- 依赖：T033、T034、T057
- 涉及：`models.py`、`prompts.py`、`validators.py`、`review_service.py`、`app.py`、评测与测试
- 内容：为输出合同增加最多三条 `analysis_summary`，说明已确认信息、检查方向和提问原因。
- 验收：摘要通过结构、事实和防剧透校验后才展示；原始思维链不展示、不入库；无效摘要触发一次修复重试。
- 验证：`.venv/bin/python -m pytest -q tests/test_validators.py tests/test_prompts.py tests/test_review_service.py tests/test_eval_runner.py tests/test_app.py`（84 passed）；`.venv/bin/python -m pytest -q`（186 passed）；`.venv/bin/python -m compileall -q app.py src evals tests`；`.venv/bin/python evals/runner.py --help`；Streamlit `/_stcore/health` 返回 `ok`。
- 修复验证（2026-07-23）：输出合同明确列出合法 `stage`，阶段枚举错误会安全进入可操作的修复提示；相关回归 93 passed，全量 240 passed。

### [x] T062（P1）实现可选择的学习节奏

- 依赖：T034、T035、T059、T061
- 涉及：`models.py`、`database.py`、`prompts.py`、`validators.py`、`review_service.py`、`app.py`、测试
- 内容：支持 guided、fast_locate、deep_diagnosis；学习节奏与思考模式独立选择并持久化。
- 验收：guided 仍一次一个主要问题；其他模式不输出完整代码、不越过伪代码解锁；刷新后恢复实际选择。
- 验证：`.venv/bin/python -m pytest -q`（199 passed）；`.venv/bin/python -m compileall -q app.py src evals tests`；`.venv/bin/python evals/runner.py --help`；Streamlit `/_stcore/health` 返回 `ok`。

## Phase 6：Codeforces 自动导入

### [x] T063（P0）认证同步本人 Codeforces 提交源码

- 依赖：T010、T011、T030、T057
- 涉及：`config.py`、`cf_client.py`、`models.py`、`database.py`、`sync_service.py`、`app.py`、`.env.example`、测试
- 内容：本地读取 CF API Key/Secret，按官方规则生成 SHA-512 签名，请求本人 `user.status?includeSources=true`，保存可选源码并用于复盘预填。
- 验收：只允许本人源码；匿名同步保持可用；重复同步幂等；Key、Secret、签名和源码不进入日志、模型调用摘要或 Git。
- 验证：`.venv/bin/python -m pytest -q tests/test_config.py tests/test_cf_client.py tests/test_database.py tests/test_sync_service.py tests/test_review_session_service.py tests/test_app.py`（74 passed）；`.venv/bin/python -m pytest -q`（211 passed）；`.venv/bin/python -m compileall -q app.py src tests`；Streamlit headless 启动成功，交互 smoke 由 `AppTest` 覆盖。
- 兼容修复验证（2026-07-23）：支持 Codeforces 当前返回的 `sourceBase64` 并严格解码；相关回归 68 passed，全量 239 passed，真实单条本人响应验证成功且未输出源码。

### [x] T064（P0）导入已结束的普通公开 CF 题面

- 依赖：T010、T030、T063
- 涉及：新增 `problem_statement_client.py`、`models.py`、`review_service.py`、`app.py`、测试和 HTML fixtures
- 内容：解析 CF 链接，验证比赛结束，抓取并清洗普通公开题面、输入输出、数据范围和样例，展示预览后由用户确认。
- 验收：不抓题解或他人源码；赛中、私有、Gym、网络和解析失败均安全拒绝并回退手动输入；测试不访问真实服务。
- 验证：`.venv/bin/python -m pytest -q tests/test_problem_statement_client.py tests/test_problem_import_service.py tests/test_cf_client.py tests/test_review_service.py tests/test_app.py`（79 passed）；`.venv/bin/python -m pytest -q`（238 passed）；`.venv/bin/python -m compileall -q app.py src tests`。

### [x] T066（P0）将普通 Tutor 回合改为自主回复

- 依赖：T059、T060、T061、T062
- 涉及：`prompts/tutor-system-v4.md`、`models.py`、`prompts.py`、`validators.py`、`review_service.py`、`app.py`、评测、文档和测试
- 内容：普通回合仅要求单字段 `response`，取消阶段、单问题、摘要前缀、逐字引用和模型控制的提示等级；保留完整可提交代码、伪造运行结果、内部配置和原始思维链边界。
- 验收：模型可自主给出多个相关问题、步骤、伪代码和短代码片段；旧版回复可恢复；结束复盘的结构化候选错因与用户确认闭环不变。
- 验证：`.venv/bin/python -m pytest -q`（221 passed）；`.venv/bin/python -m compileall -q app.py src evals tests`；`.venv/bin/python evals/runner.py --help`；Streamlit `/_stcore/health` 返回 `ok`；虚拟环境未安装 Ruff，未执行 Ruff 检查。

### [x] T065（P0）完成用户反馈迭代集成与回归

- 依赖：T058、T059、T060、T061、T062、T063、T064、T066
- 内容：推荐跳转 → 选择本人提交 → 导入题面/源码 → 选择节奏和思考模式 → 查看进度与自主回复 → 完成复盘。
- 验收：新增主链路和所有失败回退通过自动化测试与人工 smoke test；现有 164 个测试无回归。
- 验证：主链路 `AppTest` 覆盖本人源码预填、公开题面导入、节奏/思考选择、进度、自主回复、候选错因和用户确认；同步、导入、模型、停止等待和手动输入失败回退均有回归测试；`.venv/bin/python -m pytest -q tests/test_app.py`（17 passed）；`.venv/bin/python -m pytest -q`（221 passed）；`.venv/bin/python -m compileall -q app.py src evals tests`；`.venv/bin/python evals/runner.py --help`；隔离 Streamlit 健康检查返回 `ok`，内置浏览器检查四个页面、独立模式切换和空状态均正常且无控制台错误。

### [x] T067（P0）解除模型错误后的会话锁定

- 依赖：T065、T066
- 涉及：`models.py`、`prompts.py`、`validators.py`、`app.py`、文档和测试
- 内容：结束诊断明确错误枚举并兼容常见同义词；待重试状态保留补充输入；增加不调用模型、也不生成候选错因的直接结束路径。
- 验收：“题目理解错误”“算法设计错误”可归一化为产品枚举；模型失败后可继续输入、重试或直接结束；直接结束保留会话且不写入长期画像。
- 验证：真实失败输出只读回归可归一化为“读题错误/算法选择错误”；`.venv/bin/python -m pytest -q tests/test_validators.py tests/test_prompts.py tests/test_memory_service.py tests/test_app.py`（65 passed）；`.venv/bin/python -m pytest -q`（224 passed）；`.venv/bin/python -m compileall -q app.py src evals tests`；`.venv/bin/python evals/runner.py --help`；当前 Streamlit `/_stcore/health` 返回 `ok`。

### [x] T068（P0）延长深度思考等待并明确安全进度

- 依赖：T060、T067
- 涉及：`config.py`、`tutor_agent.py`、`review_service.py`、`app.py`、`.env.example`、文档和测试
- 内容：快速响应默认超时 30 秒，深度思考默认超时 300 秒；页面显示真实处理阶段和已等待时间，超时不再误报为连接失败。
- 验收：两种模式使用各自超时；用户看到最长等待说明和持续进度；不展示或持久化原始 `reasoning_content`。
- 验证：`.venv/bin/python -m pytest -q tests/test_config.py tests/test_tutor_agent.py tests/test_review_service.py tests/test_app.py`（64 passed）；`.venv/bin/python -m pytest -q`（228 passed）；`.venv/bin/python -m compileall -q app.py src evals tests`；`.venv/bin/python evals/runner.py --help`。

## Phase 7：发布准备

### [x] T050（P1）统一错误、加载和空状态体验

- 依赖：T060、T064、T065
- 涉及：`app.py`、服务错误类型
- 验收：用户知道发生了什么以及下一步操作。
- 验证：新增共享的可操作错误/空状态组件，四个页面的阻塞状态均明确下一步；同步、题面导入、训练生成和结束诊断显示实际等待时间；补齐今日训练状态更新失败保护并移除重复快照读取；`.venv/bin/python -m pytest -q tests/test_app.py`（25 passed）；`.venv/bin/python -m pytest -q`（238 passed）；`.venv/bin/python -m compileall -q app.py ui_common.py app_pages src evals tests`；独立 Streamlit `/_stcore/health` 返回 `ok`。

### [x] T051（P0）执行 secrets、隐私和危险能力检查

- 依赖：T063、T064、T065
- 涉及：全仓库、`.gitignore`、README
- 内容：确认无 DeepSeek/CF Key、Secret、签名、数据库、真实代码；确认不执行用户代码；日志脱敏。
- 验收：发布检查清单通过。
- 验证：新增可重复运行的 Git 候选文件 secrets/私密路径扫描和生产代码危险调用 AST 检查；补齐 `.env.*`、SQLite sidecar、私钥等忽略规则；当前 Git 与历史文件名/常见 token 格式无敏感命中；`.venv/bin/python -m pytest -q tests/test_security.py`（3 passed）；`.venv/bin/python -m pytest -q`（233 passed）；`.venv/bin/python -m compileall -q app.py ui_common.py app_pages src evals tests`。

### [x] T052（P1）完善开源 README 和演示数据

- 依赖：T050、T051、T065
- 涉及：`README.md`、可选 screenshots
- 内容：安装、配置、运行、功能、架构、隐私、限制和贡献方式。
- 验收：全新用户仅按 README 可启动。
- 验证：README 已覆盖 macOS/Linux 与 Windows 安装、全部配置项、首次使用、功能、架构、隐私、限制、测试和贡献方式；新增独立合成演示数据库生成器，同名文件拒绝覆盖且不含凭据或真实用户源码；在全新 Python 3.14 虚拟环境中按 README 安装依赖、生成演示库并启动 Streamlit，`/_stcore/health` 返回 `ok`；`.venv/bin/python -m pytest -q tests/test_security.py tests/test_demo_data.py`（5 passed）；`.venv/bin/python -m pytest -q`（240 passed）；`.venv/bin/python -m compileall -q app.py ui_common.py app_pages src scripts tests`。

### [x] T053（P0）执行全流程 smoke test

- 依赖：T050、T051、T052、T065
- 内容：认证/匿名同步 → 看板 → 推荐与跳转 → 自动/手动导入 → 复盘模式 → 确认错因 → 画像 → 重启恢复。
- 验收：记录命令、环境和结果；修复阻塞问题。
- 验证：完整环境、命令和逐项结果见 `docs/SMOKE_TEST.md`；隔离 Streamlit 真实页面完成公开 Handle 匿名同步（首次 1000 条、重复新增 0、源码 0）、看板、真实题库推荐与确定性链接、已结束 4A 题面导入、手动回退及同库重启恢复；认证源码、学习/思考模式、mock Tutor、自主回复、候选确认和画像通过 AppTest；修复真实数据触发的看板难度列 Arrow 序列化 traceback，并补回归测试；关键链路 `.venv/bin/python -m pytest -q tests/test_app.py tests/test_sync_service.py tests/test_problem_import_service.py tests/test_problem_statement_client.py tests/test_demo_data.py tests/test_security.py`（61 passed）；`.venv/bin/python -m pytest -q`（241 passed）；`.venv/bin/python -m compileall -q app.py ui_common.py app_pages src scripts tests`；安全检查 3 passed。

### [ ] T054（P1）完成首轮真实用户测试

- 依赖：T053、T082
- 内容：邀请 3～5 名同学分别注册自己的 CF Handle、配置自己的 CF/DeepSeek 凭据并完成同步或复盘；记录注册、归属验证、数据隔离、错误诊断和最有用功能。
- 验收：至少 3 名用户独立完成一次同步或复盘；互相不可见数据；不提交其私人代码或凭据。

### [ ] T055（P2）整理 V0.3 候选需求

- 依赖：T054
- 内容：只根据真实反馈排序，不直接实现。
- 候选：多用户、AtCoder、牛客、安全代码沙箱、训练组面板、部署。

### [ ] T056（P1）确定开源许可证

- 依赖：项目所有者决定
- 内容：确认是否采用 MIT 或其他许可证，添加正式 `LICENSE`。
- 验收：公开发布前完成。

## Phase 8：界面重设计

### [x] T069（P1）重构为多页导航并重排复盘页

- 依赖：T065
- 涉及：`app.py`、`ui_common.py`、`app_pages/`（新增四个页面）、`.streamlit/config.toml`（新增）、`tests/test_app.py`、`tests/test_config.py`、`AGENTS.md`、`README.md`、`docs/ARCHITECTURE.md`、`docs/DECISIONS.md`
- 内容：四个 tab 改为 `st.navigation` 多页（独立 URL、只计算当前页）；同步移入侧边栏并显示认证状态徽章；复盘页改为材料/对话分栏，节奏与思考模式收进"复盘设置"popover，结束操作收进独立 popover，开始表单分三步分组；看板增加薄弱标签与按难度图表，画像增加频次图表，训练任务与状态改为中文徽章；新增亮/暗色主题。
- 验收：业务行为不变（widget 标签、校验、确认闭环保持）；测试按页切换；页面 smoke 通过。
- 验证：`.venv/bin/python -m compileall -q app.py ui_common.py app_pages src tests`；`.venv/bin/python -m pytest -q tests/test_app.py`（18 passed）；`.venv/bin/python -m pytest -q`（228 passed）；Streamlit `/_stcore/health` 返回 200。

### [x] T070（P1）复盘对话区全宽化与材料栏收起

- 依赖：T069
- 涉及：`app_pages/review.py`、`tests/test_app.py`、`README.md`、`TASKS.md`
- 内容：材料/对话比例从 2:3 调为 1:2；对话区上方新增工具栏，可一键收起材料栏，收起后对话区全宽显示（类 Codex 全屏聊天）并保留题目与偏好小字提示；可见状态按会话保存在 session_state，默认展开；聊天容器加高（展开 640px，收起 700px），材料栏对齐为 700px。
- 验收：收起/展开在正常对话、待重试、无消息状态下均可用；消息与操作不丢失；新增 AppTest 用例覆盖。
- 验证：`.venv/bin/python -m compileall -q app.py ui_common.py app_pages src tests`；`.venv/bin/python -m pytest -q tests/test_app.py`（19 passed）；`.venv/bin/python -m pytest -q`（229 passed）。

### [x] T071（P1）复盘对话改为左右气泡布局

- 依赖：T070
- 涉及：`app_pages/review.py`、`tests/test_app.py`、`README.md`、`TASKS.md`
- 内容：Tutor 消息保持左侧全宽（含头像），用户消息改为右对齐、随内容宽窄的气泡（`st.chat_message(width="content")` + 右对齐容器），形成 ChatGPT 式对话观感；全部使用原生组件，不注入 CSS。
- 验收：用户与 Tutor 消息均正常渲染；既有 20 个页面测试无回归。
- 验证：`.venv/bin/python -m compileall -q app.py ui_common.py app_pages src tests`；`.venv/bin/python -m pytest -q tests/test_app.py`（20 passed）；`.venv/bin/python -m pytest -q`（230 passed）。气泡右对齐为视觉效果，AppTest 无法断言，需人工浏览确认。

## Phase 9：单用户服务器部署

### [x] T072（P1）部署受保护的单用户远程实例

- 依赖：T051、T053
- 涉及：`Dockerfile`、`compose.yaml`、`.dockerignore`、`deploy/`、`scripts/backup_database.py`、部署文档与测试
- 内容：使用专用非登录系统账户、systemd 单进程托管、SQLite 持久化目录、健康检查和一致性备份；服务只监听服务器回环地址，通过 SSH 隧道私有访问。保留 Docker Compose 作为其他网络环境的备用方案。
- 验收：容器健康；公网无法直接访问 `8501`；历史数据重启后保留；备份通过完整性检查；真实凭据和数据库不进入 Git 或镜像。
- 验证：`118.31.185.8` 使用 Ubuntu 24.04、Python 3.12 和 Streamlit 1.59.2；`algolens.service` 为 active/enabled，`127.0.0.1:8501/_stcore/health` 返回 `ok`，公网 `8501` 访问超时；迁移数据库为 schema 5，重启前后保持 profiles=2、submissions=1176、reviews=9；真实备份任务 success 且 `PRAGMA integrity_check=ok`；四个页面通过 SSH 隧道浏览器验收且无控制台错误；Codeforces HTTP 200，DeepSeek 未认证探测 HTTP 401；本地 `.venv/bin/python -m pytest -q`（244 passed），安全检查 3 passed。

### [x] T073（P1）增加受认证的公网 HTTPS 入口

- 依赖：T072
- 涉及：`deploy/nginx-algolens-bootstrap.conf`、`deploy/nginx-algolens.conf`、`deploy/reload-nginx-after-cert-renewal.sh`、`docs/DEPLOYMENT.md`、`README.md`、`docs/DECISIONS.md`
- 内容：保留 Streamlit 回环监听和单用户数据库，在 Nginx 代理层增加 HTTPS、共享访问密码、WebSocket 转发、HTTP 跳转及短周期 IP 证书自动续期。
- 验收：公网 80 跳转 HTTPS；443 未认证返回 401；认证后首页和健康端点可用；WebSocket 握手成功；8501 继续无法公网访问；证书续期和代理重载演练成功。
- 验证：`https://118.31.185.8/` 未认证 401、认证后 200，`/_stcore/health` 返回 `ok`；WSS 状态为 `OPEN`；公网 `8501` 连接超时；Let’s Encrypt 证书覆盖 IP 且有效至 2026-07-31，`snap.certbot.renew.timer` active；`certbot renew --dry-run --run-deploy-hooks` 成功；Nginx 配置检查通过。

## Phase 10：V0.3 多用户升级

### [x] T074（P0）冻结多用户需求、架构和安全边界

- 依赖：T073
- 涉及：`AGENTS.md`、`PLAN.md`、`README.md`、`docs/PRD.md`、`docs/ARCHITECTURE.md`、`docs/DATA_MODEL.md`、`docs/AGENT_DESIGN.md`、`docs/QUALITY.md`、`docs/MULTI_USER_PLAN.md`、`docs/DECISIONS.md`、`docs/DEPLOYMENT.md`
- 内容：明确规范 CF Handle 注册、CF 归属验证、每用户凭据、ASGI HTTP/WebSocket 会话、租户隔离、历史数据迁移、灰度和回滚。
- 验收：当前单用户状态与 V0.3 规划不混淆；所有后续任务有依赖、失败方式和安全门槛；未修改线上服务。
- 验证：Markdown 本地链接检查通过；任务标题无重复 ID；规划/已上线状态关键字一致性检查通过；`git diff --check` 通过；`.venv/bin/python -m pytest -q`（244 passed）。

### [x] T075（P0）建立认证 schema 和可回滚迁移

- 依赖：T074
- 涉及：`database.py`、`models.py`、迁移和测试
- 内容：新增 `users`、`user_credentials`、`auth_sessions`、`auth_attempts`，为 `profiles` 增加唯一 `user_id`；开启 WAL 和 `busy_timeout`；提供迁移前检查和回滚路径。
- 验收：首次和重复迁移幂等；历史私有记录不会自动归属错误用户；副本迁移前后计数、外键和完整性一致。
- 验证：schema 6 新增四张认证表与 nullable owner 迁移；文件数据库启用 WAL、`busy_timeout=5000`；`scripts/migrate_multi_user.py` 先备份再核对业务表计数、外键和完整性；匹配历史 Handle 只有通过 CF 归属验证后才认领。`.venv/bin/python -m pytest -q tests/test_database.py tests/test_multi_user.py` 通过。

### [x] T076（P0）实现密码、会话和用户凭据加密

- 依赖：T075
- 涉及：`config.py`、`auth_service.py`、`credential_service.py`、`.env.example`、测试
- 内容：Argon2id 密码哈希；随机会话 token 与摘要存储；绝对/空闲过期和撤销；AES-256-GCM 加密 CF/DeepSeek 凭据；主密钥版本和轮换边界。
- 验收：明文密码、token 和 API 凭据不入库、不入日志、不入缓存；密文跨用户或跨字段替换会解密失败；缺失主密钥安全拒绝启动认证功能。
- 验证：Argon2id、随机 token 摘要、绝对/空闲过期、撤销和 AES-256-GCM 已覆盖；每字段独立 nonce，AAD 绑定 user/字段/密钥版本，跨用户替换测试安全失败；数据库字节扫描无测试明文凭据。

### [x] T077（P0）实现规范 CF Handle 注册和归属验证

- 依赖：T010、T063、T076
- 涉及：`cf_client.py`、`auth_service.py`、认证路由、模型和测试
- 内容：`user.info` 取得规范 Handle；大小写折叠唯一性；签名 `user.status(includeSources=true)` 验证同一 Handle 的本人源码；事务创建账号与加密凭据。
- 验收：错误签名、Handle 不匹配、重复 Handle、无可验证提交、限流或超时均不创建半完成账号；第一阶段明确不支持零提交账号。
- 验证：注册使用 `user.info` 规范 Handle 和签名 `includeSources` 本人源码；大小写重复、重复 CF Key、无源码和数据库冲突均回滚；密码恢复重复相同归属证明。

### [x] T078（P0）实现 `st.App` 登录路由和 HTTP/WebSocket 守卫

- 依赖：T076、T077
- 涉及：`asgi_app.py`、`auth_service.py`、`user_context.py`、systemd 启动配置和测试
- 内容：Starlette 注册/登录/退出/恢复路由；安全 Cookie、CSRF、登录限速；纯 ASGI middleware 覆盖 Streamlit HTTP 与 WebSocket。
- 验收：未登录不能进入业务页面或 WebSocket；刷新后会话有效；退出、过期、锁定和禁用立即生效；`st.session_state` 不作为身份源。
- 验证：`asgi_app.py` 提供注册、登录、恢复、账号、退出路由；Secure/HttpOnly/SameSite Cookie、CSRF 重放、HTTP 303 和 WebSocket 4401 自动化通过；本地真实 ASGI smoke 的 `/` 返回 303、健康端点 200、登录表单正常。

### [x] T079（P0）完成所有 repository 租户隔离

- 依赖：T075、T078
- 涉及：`database.py`、全部业务 service、查询和测试
- 内容：为列表、详情、写入和状态变更增加当前用户所有权约束；审计所有通过 ID 读取的路径；共享题库保持全局。
- 验收：两账号跨 profile/submission/review/message/error/preference/plan/agent_run 读写矩阵全部拒绝；不存在先取全量后在 UI 过滤；私有缓存键包含用户边界。
- 验证：ASGI 只注入服务端验证的 `user_id/profile_id`，并剥离伪造请求头；看板、同步、复盘、消息、错因、偏好、训练状态和模型调用均从该 profile 边界进入；两账号猜测复盘、训练和错因 ID 的回归返回未找到或影响 0 行。

### [x] T080（P0）接入每用户 API 客户端、账号页和登录后导航

- 依赖：T077、T078、T079
- 涉及：`ui_common.py`、`app.py`、`app_pages/account.py`、客户端工厂和测试
- 内容：当前用户自己的 CF/DeepSeek 凭据构建短生命周期客户端；凭据状态、替换、删除和退出；认证后条件导航；删除共享项目所有者 Key 回退。
- 验收：两个用户并发请求不会串 Key；页面不回显完整凭据；删除/替换后立即生效；现有四页业务行为保持。
- 验证：CF/DeepSeek Key 只在单次客户端创建前解密，不进入 `st.session_state` 或全局缓存；Codeforces 使用进程级两秒限流器；账号页只显示 Key 尾号/验证时间，替换和删除要求当前密码；全量旧测试保持通过。

### [x] T081（P0）执行多用户安全、迁移和并发回归

- 依赖：T075、T076、T077、T078、T079、T080
- 涉及：`tests/`、安全扫描、迁移 fixture、部署验收脚本
- 内容：两账号越权矩阵、Cookie/CSRF/限速、密文篡改、日志泄露、SQLite WAL 并发、CF 全局限流、owner 数据迁移和旧版回滚。
- 验收：`docs/QUALITY.md` 第 10、11 节全部通过；未通过时禁止公网切换。
- 验证：`.venv/bin/python -m pytest -q tests/test_multi_user.py`（11 passed）；全量 `.venv/bin/python -m pytest -q`（261 passed）；当前数据库副本从 schema 5 迁移到 6，业务表计数不变、`integrity_check=ok`、外键错误 0、WAL 生效并生成可恢复备份；密文篡改、Cookie/CSRF/锁定/过期、HTTP/WebSocket、owner 迁移、旧入口拒绝和两账号越权均覆盖。生产部署项仍由 T082 单独验收，共享 Basic Auth 保留。

### [ ] T082（P0）灰度部署多用户入口并完成回滚演练

- 依赖：T081
- 涉及：服务器 systemd、Nginx、数据库备份与迁移、`docs/DEPLOYMENT.md`
- 内容：先在现有 Basic Auth 后部署；项目所有者确认 owner Handle 与历史数据；邀请账号灰度；验证 HTTPS/WebSocket；最后移除共享 Basic Auth；演练恢复旧服务、旧代理和迁移前数据库。
- 验收：公网用户使用独立账号；现有 owner 数据完整；8501 仍不可公网访问；真实凭据不出现在日志；回滚可执行。

## Phase 11：版本与 GitHub 发布

### [x] T083（P0）建立应用版本、Changelog 和 GitHub 发布流水线

- 依赖：T051、T074
- 涉及：`VERSION`、`CHANGELOG.md`、`docs/VERSIONING.md`、`scripts/check_release_version.py`、`tests/test_release_version.py`、`.github/workflows/ci.yml`、`.github/workflows/release.yml`、README、开发规则和部署文档
- 内容：以 SemVer 管理应用版本；独立记录 schema/Prompt/密钥版本；PR CI 覆盖 Python 3.11/3.12；`vX.Y.Z` 标签校验后创建 GitHub Release；服务器记录 tag/commit、schema、备份和验收。
- 验收：版本与 Changelog 一致；错误版本或 tag 被拒绝；CI 和 Release workflow 权限最小化；当前变更通过分支、提交、推送和 Draft PR 发布，不直接向 main 提交。
- 验证：`scripts/check_release_version.py` 和 `--tag v0.2.0` 均通过；版本失败路径单元测试通过；`.venv/bin/python -m pytest -q`（248 passed）；compileall、secrets/危险能力扫描、Markdown 链接和 `git diff --check` 均通过；GitHub 分支、提交、推送和 Draft PR 结果见本次交付。

## 当前建议下一任务

T082：灰度部署多用户入口、核对 owner 历史数据并完成真实回滚演练。当前线上仍是共享密码保护的单用户实例，T082 验收前不得取消该保护或发布 0.3.0。
