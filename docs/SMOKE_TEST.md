# T053 全流程 Smoke Test 记录

日期：2026-07-24

## 1. 环境与隔离

- 系统：macOS 26.4，Apple Silicon
- Python：3.14.5
- Streamlit：1.59.2
- SQLite：3.53.1
- 应用入口：`app.py`
- 页面端口：8513
- 数据库：`/tmp` 下的独立临时 SQLite
- DeepSeek Key、Codeforces Key/Secret：全部显式留空

本次没有读取或写入项目所有者的 `.env`、默认数据库或私人代码。真实页面测试只使用公开 Handle `tourist` 的公开提交元数据；认证源码和模型路径使用自动化 mock，不需要真实凭据。

## 2. 验收结果

| 流程 | 验证方式 | 结果 |
|---|---|---|
| 匿名同步 | 本地浏览器调用 Codeforces 官方 API | 通过：首次保存 1000 条公开提交，重复同步新增 0 条 |
| 匿名隐私边界 | 检查隔离数据库 | 通过：`source_code` 非空记录为 0 |
| 数据看板 | 本地浏览器 | 通过：rating、AC、待补题、近期提交和难度统计正常显示 |
| 认证同步 | Streamlit AppTest + mock 官方响应 | 通过：签名参数存在，只保存匹配 Handle 的本人源码，页面不显示凭据 |
| 今日训练 | 本地浏览器调用真实题库 | 通过：生成 2 项训练；因当前数据无足够薄弱标签样本，明确显示降级说明 |
| 推荐跳转 | 本地浏览器 + AppTest | 通过：生成项均有确定性的普通 Codeforces 题目链接，三种任务类型自动化覆盖 |
| 自动题面导入 | 本地浏览器导入已结束的 Codeforces 4A | 通过：题面、输入输出、范围和样例进入可编辑预览 |
| 手动输入回退 | 本地浏览器清除导入 + AppTest 模拟导入失败 | 通过：预览被清除，手动表单保持可用 |
| 复盘模式 | AppTest + mock DeepSeek | 通过：学习节奏与快速/深度思考分别保存，刷新后恢复，调用模型层级正确 |
| Tutor 回复 | AppTest + mock DeepSeek | 通过：自主回复、进度提示和最终消息保存正常，不展示原始思维链 |
| 候选错因与确认 | AppTest + mock DeepSeek | 通过：先生成 `candidate`，用户确认后才变成 `confirmed` |
| 错误画像 | AppTest | 通过：只展示 confirmed/edited，candidate/rejected 不作为事实 |
| 服务重启恢复 | 停止并重启同一临时数据库 | 通过：看板数据与当天训练计划均恢复；复盘会话刷新恢复由 AppTest 覆盖 |
| 页面运行错误 | 浏览器控制台与服务日志 | 通过：修复后无应用异常或 Arrow traceback；主动停服重启期间仅出现预期的临时 health 断连日志 |

## 3. Smoke 中发现并修复的问题

看板“近期提交”的“难度”列原先混合保存整数 rating 和字符串“未标”。当真实提交同时包含有 rating 和无 rating 题目时，Streamlit 会记录 Arrow 序列化 traceback，再自动转换列类型。

修复后，所有难度统一转换为展示字符串，并增加回归测试确认：

- 页面仍显示 `1000` 或“未标”。
- 同一列全部为字符串。
- 不再记录 Streamlit 的 Arrow 自动修复日志。

## 4. 验证命令

关键链路回归：

```bash
.venv/bin/python -m pytest -q \
  tests/test_app.py \
  tests/test_sync_service.py \
  tests/test_problem_import_service.py \
  tests/test_problem_statement_client.py \
  tests/test_demo_data.py \
  tests/test_security.py
```

结果：61 passed。

完整回归与导入检查：

```bash
.venv/bin/python -m pytest -q
.venv/bin/python -m compileall -q app.py ui_common.py app_pages src scripts tests
```

结果：完整回归 241 passed，导入检查通过。

本地真实页面使用以下形式启动，所有凭据均显式留空：

```bash
env \
  DATABASE_PATH=/tmp/algolens-smoke.db \
  DEEPSEEK_API_KEY= \
  CODEFORCES_API_KEY= \
  CODEFORCES_API_SECRET= \
  .venv/bin/streamlit run app.py --server.headless true --server.port 8513
```

## 5. 未使用真实凭据的范围

- 没有执行真实认证 Codeforces 请求，避免接触或记录项目所有者的 Key/Secret；签名、Handle 归属和源码保存使用 mock 官方响应验证。
- 没有执行真实 DeepSeek 调用，避免发送代码或产生调用费用；快速/深度参数、回复、修复、候选错因和确认闭环使用 mock 验证。
- 没有使用真实用户私人代码或提交任何本地数据库。
