# 系统架构

## 1. 架构原则

- 本地优先：数据默认保存在用户本机 SQLite。
- 工作流优先：确定性代码负责数据、推荐和校验，模型负责需要语言理解的引导。
- 单体优先：MVP 使用 Streamlit 单体应用，不拆前后端服务。
- 可替换边界：Codeforces、DeepSeek 和数据库通过明确模块隔离。
- 可追溯：每个长期结论都能回到原始 review、模型输出和用户反馈。

## 2. 组件图

```text
Streamlit UI（app.py 入口 + app_pages/ 页面 + ui_common.py）
        |
        +-- CodeforcesClient -------- Codeforces API（匿名/本人认证）
        |
        +-- ProblemStatementClient -- 普通公开 CF 题面页
        |
        +-- AnalyticsService -------- SQLite repositories
        |
        +-- RecommendationService --- SQLite repositories
        |
        +-- MemoryService ----------- SQLite repositories
        |
        +-- TutorAgent -------------- DeepSeek API（快速/深度思考）
                 |
                 +-- PromptBuilder
                 +-- ResponseValidator
                 +-- AgentRunLogger
                 +-- ReviewProgressReporter
```

## 3. 依赖方向

```text
UI → services → repositories/clients
              → models
```

禁止：

- `database.py` 导入 `app.py`
- `analytics.py` 调用 DeepSeek
- `recommender.py` 让模型选择最终题目
- `tutor_agent.py` 直接执行 SQL
- `cf_client.py` 解析题面 HTML
- `problem_statement_client.py` 读取私有/Gym 题面或其他用户源码
- 模型直接修改用户长期画像

## 4. 数据流

### 4.1 同步提交

```text
用户点击同步
→ 校验 handle
→ CodeforcesClient 限流请求
→ 如配置本人 API Key/Secret，则生成签名并请求 includeSources
→ 验证 API status/result
→ 标准化 Submission
→ SQLite 事务内 INSERT OR IGNORE
→ 更新 profile 和 last_synced_at
→ 刷新看板
```

认证凭据只参与内存中的请求签名，不写入 SQLite、日志或模型上下文。匿名模式继续只同步公开元数据。

### 4.2 导入复盘材料

```text
用户选择本人提交或输入 CF 链接
→ 校验 contest ID / problem index
→ 确认比赛已经结束
→ 从已认证 submission 读取本人源码（可用时）
→ ProblemStatementClient 请求普通公开题面
→ 解析并展示预览
→ 用户确认或修改
→ 失败时回退到手动输入
```

题面页面内容与源码都属于不可信输入；导入过程不得抓取题解、其他用户代码或赛中内容。

### 4.3 创建复盘

```text
用户确认导入或手动填写的题面、思路、代码
→ 输入校验和代码行号化
→ 保存学习节奏与思考模式并创建 review_session
→ MemoryService 检索相关已确认记忆
→ PromptBuilder 生成上下文
→ TutorAgent 按用户选择调用快速或深度思考
→ 提取单字段自由回复并执行最小安全校验
→ 保存 agent_run 和 assistant message
→ 展示模型自主组织的最终回复
```

UI 只展示确定性的处理阶段，例如读取记录、检索记忆、等待模型、校验、修复重试和保存。普通回复不强制阶段、单问题、摘要类别或提示等级；原始模型流和 `reasoning_content` 不展示。

### 4.4 写入长期记忆

```text
复盘结束
├─ 生成诊断 → Agent 生成候选错因 → 用户确认/修改/否定
│            → 保存 feedback → 只有确认项写入 active review_errors
└─ 直接结束 → 仅把会话标记 completed，不生成 review_error
→ 重新计算错误画像和检查清单
```

## 5. 错误处理

应定义可区分的错误类型：

- 配置错误：缺少 API Key。
- 输入错误：Handle、题目链接、题面或代码为空/无效。
- 外部 API 错误：超时、限流、服务失败。
- 导入错误：未认证源码、赛中题目、私有题面或 HTML 解析失败。
- 数据错误：响应字段缺失或数据库事务失败。
- 模型错误：空输出、无效 JSON、证据无效、泄露答案。

UI 显示用户可操作的消息，日志保留不含敏感数据的诊断细节。

## 6. 并发与缓存

MVP 单用户，不引入队列、Redis 或 Celery。

- Codeforces 同步在请求间隔层限流。
- `problemset.problems` 结果本地缓存并记录更新时间。
- 普通公开题面可设置有限 TTL 的本地缓存；失败结果不长期缓存。
- DeepSeek 调用按模式使用明确超时：快速响应默认 30 秒，深度思考默认 300 秒；最多一次输出修复重试。
- Streamlit 使用 `st.status` 呈现阶段；用户停止等待时不得保存未完成回复。
- 页面按 `st.navigation` 多页组织，只计算当前页；侧边栏承载全局同步，主题由 `.streamlit/config.toml` 定义。
- 超时、连接、认证和服务状态错误应保留可操作的安全分类，不统一误报为“无法连接服务器”。
- 待重试状态继续显示输入框和直接结束入口，不把用户锁在模型调用上。
- Streamlit session state 只保存页面状态，持久数据进入 SQLite。

## 7. 后续演进边界

只有在 MVP 有真实使用后考虑：

- FastAPI + 独立前端
- 多用户认证
- 异步任务队列
- AtCoder/牛客适配器
- 安全代码沙箱
- 教练/训练组面板
