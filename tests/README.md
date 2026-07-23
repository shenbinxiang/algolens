# 测试目录

开发 Agent 应按任务逐步增加 Pytest 测试。核心测试范围：

- Codeforces API 成功、失败、超时、限流与无效 Handle
- 提交同步幂等性
- SQLite 事务和唯一约束
- 薄弱标签与推荐算法的确定性
- Agent JSON 解析和 Pydantic 校验
- 证据行号、错误枚举和防剧透规则
- 只有用户确认的诊断进入长期画像

禁止把真实 API Key 放入测试，外部 API 必须 mock。

