# Agent 评测集

这里保存脱敏后的复盘评测案例。真实用户代码未经同意不得提交；运行器不会执行案例中的代码。

## 文件

- `cases/initial-v1.json`：首批 10 个合成、脱敏案例，ID 保持稳定。
- `runner.py`：加载案例、调用当前 Prompt/模型、确定性评分、人工标注和基线对比。
- `results/`：本地运行结果，已被 Git 忽略。

每个案例包含题面摘要、数据范围、原始思路、最小错误片段、预期主要错误类型、可接受证据行、一级提示边界和禁止泄露的关键内容。标签不会放进模型 Prompt。

`score_tutor_turn_output` 复用同一批脱敏材料，对引导轮次中的 `analysis_summary` 做离线结构、事实来源和防剧透评分；评分函数不会执行用户代码或访问网络。

## 运行

真实评测会读取本地 `DEEPSEEK_API_KEY`，并为每个案例发起一次请求；无效输出最多再修复一次。请在确认调用成本后手动执行：

```bash
.venv/bin/python evals/runner.py run \
  --prompt-version tutor-system-v1 \
  --model-tier fast \
  --output evals/results/tutor-system-v1.json
```

运行结果保留模型输出，便于本地人工检查。确认某个诊断是否可接受：

```bash
.venv/bin/python evals/runner.py annotate \
  evals/results/tutor-system-v1.json \
  boundary-skip-first-value yes
```

修改 Prompt 后，对同一份案例再运行一次，然后比较：

```bash
.venv/bin/python evals/runner.py compare \
  evals/results/tutor-system-v1.json \
  evals/results/tutor-system-v2.json
```

如果两份报告的案例 ID 不一致，运行器会拒绝比较，避免用不同试卷得出虚假提升。

## 指标

- 结构通过：是否符合 `ReviewSummaryOutput` 的 Pydantic 结构。
- 确定性校验通过：证据行范围、错误枚举和防剧透等生产规则是否通过。
- 主要错因命中：是否与人工标签一致。
- 证据命中：模型给出的所有证据行是否位于允许集合。
- 泄露率：是否触发生产防剧透校验，或包含案例中的禁止关键内容。越低越好。
- 人工确认率：只使用已标注案例作分母，未标注时显示 `null`。

自动泄露检测只能捕获确定性模式和已标注关键语句；`allowed_level_one_hint` 主要供人工审阅提示尺度时参考。详细质量要求见 `docs/QUALITY.md`。
