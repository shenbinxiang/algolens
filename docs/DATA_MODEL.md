# SQLite 数据模型

## 1. 原则

- SQLite 是长期记忆的唯一事实源。
- 数据库结构需要显式版本和迁移。
- 外键默认开启。
- 时间统一保存为 UTC。
- 所有模型判断必须保留来源和状态。

## 2. 表定义

### `profiles`

单用户仍保留 profile 表，便于后续迁移。

| 字段 | 类型 | 说明 |
|---|---|---|
| id | INTEGER PK | 本地用户 ID |
| cf_handle | TEXT UNIQUE NOT NULL | Codeforces Handle |
| current_rating | INTEGER NULL | 当前 rating |
| max_rating | INTEGER NULL | 历史最高 rating |
| goal_rating | INTEGER NULL | 目标 rating |
| hint_preference | TEXT NOT NULL | 默认 `question_first` |
| last_synced_at | TEXT NULL | UTC 时间 |
| created_at | TEXT NOT NULL | UTC 时间 |
| updated_at | TEXT NOT NULL | UTC 时间 |

### `problems`

| 字段 | 类型 | 说明 |
|---|---|---|
| id | INTEGER PK | 内部 ID |
| contest_id | INTEGER NOT NULL | CF contest ID |
| problem_index | TEXT NOT NULL | A/B/C 等 |
| name | TEXT NOT NULL | 题名 |
| rating | INTEGER NULL | 题目难度可能缺失 |
| tags_json | TEXT NOT NULL | JSON 数组 |
| solved_count | INTEGER NULL | 可选统计 |
| updated_at | TEXT NOT NULL | UTC 时间 |

唯一约束：`(contest_id, problem_index)`。

### `submissions`

| 字段 | 类型 | 说明 |
|---|---|---|
| submission_id | INTEGER PK | CF 原始 submission ID |
| profile_id | INTEGER NOT NULL FK | 用户 |
| problem_id | INTEGER NOT NULL FK | 题目 |
| verdict | TEXT NULL | AC/WA/TLE 等 |
| language | TEXT NULL | 编程语言 |
| passed_test_count | INTEGER NULL | 通过测试数 |
| time_ms | INTEGER NULL | 时间 |
| memory_bytes | INTEGER NULL | 内存 |
| participant_type | TEXT NULL | CONTESTANT/PRACTICE 等 |
| source_code | TEXT NULL | 仅认证同步的本人源码；匿名同步为空 |
| source_synced_at | TEXT NULL | 源码最近同步时间，UTC |
| submitted_at | TEXT NOT NULL | UTC 时间 |
| synced_at | TEXT NOT NULL | UTC 时间 |

### `problemset_cache`

记录最近一次完整 `problemset.problems` 刷新的时间。`cache_id` 固定为 `1`，因此本地只有一份全局题库快照。

| 字段 | 类型 | 说明 |
|---|---|---|
| cache_id | INTEGER PK | 固定为 `1` |
| refreshed_at | TEXT NOT NULL | 完整题库刷新时间，UTC |

### `problemset_cache_entries`

当前题库快照包含的题目。题目详情和 `solved_count` 保存在复用的 `problems` 表中；该表只保存快照成员关系，避免提交历史中的旧题被误当作当前题库候选。

| 字段 | 类型 | 说明 |
|---|---|---|
| problem_id | INTEGER PK/FK | 指向 `problems.id` |

### `review_sessions`

| 字段 | 类型 | 说明 |
|---|---|---|
| id | INTEGER PK | 会话 ID |
| profile_id | INTEGER NOT NULL FK | 用户 |
| problem_id | INTEGER NULL FK | 可对应非 CF 题 |
| problem_ref | TEXT NOT NULL | 题目编号或链接 |
| statement_text | TEXT NOT NULL | 用户确认后的题面，可导入或手动填写 |
| constraints_text | TEXT NOT NULL | 数据范围 |
| source_code | TEXT NOT NULL | 用户代码，默认仅本地 |
| initial_approach | TEXT NOT NULL | 用户原始思路 |
| verdict | TEXT NULL | 当前结果 |
| context_source | TEXT NOT NULL | manual/cf_import |
| learning_pace | TEXT NOT NULL | guided/fast_locate/deep_diagnosis |
| thinking_mode | TEXT NOT NULL | fast/deep |
| current_stage | TEXT NOT NULL | 引导阶段 |
| hint_level | INTEGER NOT NULL | 0～4 |
| stuck_count | INTEGER NOT NULL | 连续卡住次数 |
| status | TEXT NOT NULL | active/completed/abandoned |
| created_at | TEXT NOT NULL | UTC 时间 |
| updated_at | TEXT NOT NULL | UTC 时间 |

### `review_messages`

| 字段 | 类型 | 说明 |
|---|---|---|
| id | INTEGER PK | 消息 ID |
| session_id | INTEGER NOT NULL FK | 会话 |
| role | TEXT NOT NULL | user/assistant/system_event |
| content | TEXT NOT NULL | 展示内容 |
| structured_json | TEXT NULL | Agent 结构化结果 |
| created_at | TEXT NOT NULL | UTC 时间 |

### `review_errors`

| 字段 | 类型 | 说明 |
|---|---|---|
| id | INTEGER PK | 错因 ID |
| session_id | INTEGER NOT NULL FK | 来源会话 |
| error_type | TEXT NOT NULL | 固定枚举 |
| summary | TEXT NOT NULL | 简短说明 |
| evidence_json | TEXT NOT NULL | 行号与理由 |
| confidence | REAL NOT NULL | 0～1 |
| user_status | TEXT NOT NULL | candidate/confirmed/rejected/edited |
| user_note | TEXT NULL | 用户修正 |
| created_at | TEXT NOT NULL | UTC 时间 |
| confirmed_at | TEXT NULL | UTC 时间 |

### `user_preferences`

| 字段 | 类型 | 说明 |
|---|---|---|
| profile_id | INTEGER NOT NULL FK | 用户 |
| key | TEXT NOT NULL | 偏好键 |
| value_json | TEXT NOT NULL | JSON 值 |
| updated_at | TEXT NOT NULL | UTC 时间 |

主键：`(profile_id, key)`。

约定偏好键：

- `default_learning_pace`：新复盘默认学习节奏。
- `default_thinking_mode`：新复盘默认快速响应或深度思考。

偏好只提供新会话默认值；每个 `review_session` 保存创建时的实际选择，避免刷新或默认值变化后改变历史行为。

### `daily_plans`

| 字段 | 类型 | 说明 |
|---|---|---|
| id | INTEGER PK | 计划项 ID |
| profile_id | INTEGER NOT NULL FK | 用户 |
| plan_date | TEXT NOT NULL | 用户本地日期 |
| problem_id | INTEGER NULL FK | 推荐题 |
| task_type | TEXT NOT NULL | upsolve/weak_tag/stretch/review |
| reason | TEXT NOT NULL | 确定性原因 |
| status | TEXT NOT NULL | pending/started/completed/skipped |
| reflection | TEXT NULL | 一句话复盘 |
| created_at | TEXT NOT NULL | UTC 时间 |
| completed_at | TEXT NULL | UTC 时间 |

### `agent_runs`

| 字段 | 类型 | 说明 |
|---|---|---|
| id | INTEGER PK | 调用 ID |
| session_id | INTEGER NULL FK | 关联复盘 |
| model | TEXT NOT NULL | 模型 ID |
| prompt_version | TEXT NOT NULL | 如 tutor-system-v1 |
| input_summary_json | TEXT NOT NULL | 脱敏摘要，记录学习节奏、思考模式和消息数，不存 API Key |
| raw_output | TEXT NULL | 本地调试使用 |
| parsed_output_json | TEXT NULL | 解析结果 |
| validation_status | TEXT NOT NULL | passed/failed/retried |
| validation_errors_json | TEXT NULL | 校验错误 |
| latency_ms | INTEGER NULL | 延迟 |
| input_tokens | INTEGER NULL | 如 API 返回 |
| output_tokens | INTEGER NULL | 如 API 返回 |
| created_at | TEXT NOT NULL | UTC 时间 |

## 3. 活动画像查询规则

长期画像只读取：

```sql
WHERE user_status IN ('confirmed', 'edited')
```

`candidate` 和 `rejected` 只能用于评测与调试。

## 4. 数据隐私

- `data/*.db` 不提交。
- 完整用户代码只在本地数据库保存。
- CF API Key/Secret 永不写入 SQLite；源码只允许来自认证账户本人。
- 不持久化 DeepSeek 原始 `reasoning_content`，只保存通过校验的分析摘要。
- 导出评测案例前必须脱敏并获得用户同意。
- 日志默认不打印题面和完整代码。
