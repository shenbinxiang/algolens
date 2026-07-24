# AlgoLens

AlgoLens 是面向 Codeforces 900～1600 分中文用户的个人训练与复盘 Agent。它同步公开提交记录、识别薄弱标签和待补题，并由 Tutor 根据复盘材料自主组织分析、解释和建议。用户确认过的错因会保存在本地 SQLite 中，形成长期错误画像和每日训练计划。

## 当前状态

仓库目前已有可运行的 MVP：Codeforces 幂等同步、训练统计、确定性推荐、Tutor 自主复盘、候选错因确认、长期记忆、错误画像和评测运行器均已完成。推荐题跳转、学习节奏与思考模式选择、可见处理进度、本人认证源码同步和已结束公开题面导入也已实现。普通 Tutor 回复只保留最小安全边界，不再强制阶段、单问题和摘要模板。首次启动会自动创建或迁移本地数据库；未配置 `DEEPSEEK_API_KEY` 时页面仍可启动，但不能继续模型复盘。

模型回复失败后，已保存的用户输入仍可补充或重试；用户也可以直接结束并保留会话，而不生成候选错因。结束诊断成功时，候选错因仍需用户确认后才进入长期画像。

快速响应默认最多等待 30 秒，深度思考默认最多等待 5 分钟。等待期间页面持续显示读取记录、检索记忆、构建上下文、模型分析、校验和保存等真实阶段及已用时间；不会展示或保存未经校验的模型原始内部思维链。两个超时均可通过 `.env` 调整。

界面采用 `st.navigation` 多页结构：数据看板、题目复盘、错误画像、今日训练四个页面有独立导航和 URL，侧边栏承载全局 Codeforces 同步。复盘页左侧展示题面、范围与代码，右侧为对话区；材料栏可一键收起，对话区随即全宽显示，专注于与 Tutor 交流；对话采用 Tutor 居左、用户居右的气泡布局；学习节奏与思考模式收进"复盘设置"，结束操作收进独立菜单。主题在 `.streamlit/config.toml` 中配置，亮色与暗色均可用。

T065 主链路集成与回归已经完成：推荐跳转 → 选择本人提交 → 导入题面/源码 → 选择节奏和思考模式 → 查看进度与自主回复 → 完成复盘均有自动化覆盖并通过页面 smoke test。准确进度以 [TASKS.md](TASKS.md) 为准。

## MVP 范围

- 单用户、本地优先的 Streamlit 网页
- Codeforces Handle 匿名同步；配置本人 API Key/Secret 后可同步本人源码
- rating、AC/WA、薄弱标签和待补题分析
- 从本人提交预填源码，或导入已结束的普通公开 CF 题面；失败时可手动填写
- DeepSeek V4 自主复盘；学习节奏作为回答偏好
- SQLite 长期记忆
- 用户确认后写入错因画像
- 每日三项训练计划

## 当前迭代目标

- 每道推荐题可直接打开对应 Codeforces 页面
- 学习节奏和模型思考强度由用户分别控制
- 等待模型时展示真实处理阶段，并可安全停止
- 展示模型自主组织的最终回复，不展示原始 `reasoning_content`
- 认证后只读取本人提交源码，凭据和源码保持本地
- 只导入已结束的普通公开 CF 题面；赛中、私有、Gym 和解析失败回退手动输入

当前版本不做多用户登录、AtCoder/牛客、在线执行任意用户代码、自动提交、多 Agent、向量数据库、读取他人源码、私有/Gym 题面导入或支付。

## 技术栈

- Python 3.11+
- Streamlit
- SQLite
- Pydantic
- HTTPX
- Plotly
- DeepSeek V4（OpenAI 兼容接口）
- Pytest

## 开发 Agent 必读

开发 Agent 开始工作前必须完整阅读：

1. [AGENTS.md](AGENTS.md)
2. [docs/PRD.md](docs/PRD.md)
3. [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)
4. [docs/DATA_MODEL.md](docs/DATA_MODEL.md)
5. [docs/AGENT_DESIGN.md](docs/AGENT_DESIGN.md)
6. [docs/QUALITY.md](docs/QUALITY.md)
7. [TASKS.md](TASKS.md)

具体开发节奏见 [PLAN.md](PLAN.md)，交接规范见 [docs/AGENT_HANDOFF.md](docs/AGENT_HANDOFF.md)。

## 本地运行

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
streamlit run app.py
```

不要把真实 API Key、SQLite 数据库、用户粘贴的代码或评测结果提交到 Git。

## 开源许可

计划开源，但许可证尚未最终确认。首次公开发布前由项目所有者选择许可证，建议优先评估 MIT License。
