# 变更影响面报告（Issue #93 变更影响面门禁）

> **门禁规则**：本次提交若修改了 `scripts/common_rules.py`、`scripts/config.json`、
> `scripts/config_loader.py` 或 `scripts/rules/` 下的任一文件，CI 的 `impact`
> 作业会**强制要求**本文件在同一次提交中被更新，且下表八项指标全部填入
> 「变更前 / 变更后」数值——否则 CI 失败。
>
> **为什么必须有这道门禁**：规则是脱敏结果的唯一决定因素，而规则的改动
> 在「测试全绿」状态下也可能造成误伤/漏脱激增。八项指标是
> `scripts/bench_metrics.py` 的**唯一口径**（与 CI 的 `gate` 作业同源），
> 前后对比是唯一能让评审者判断"这次规则改动值不值"的证据。
> 没有这道门禁，"改了规则但没测"与"改了规则且指标不退化"在流程上不可区分。

## 一、八项指标前后对比

> 指标定义与阈值口径见 `scripts/bench_metrics.py`（本表八项与该文件的
> `evaluate_gates()` 门禁项一一对应）。
> 数值写法：比率用百分数（如 `99.85%`），计数用整数（如 `0`）。

| 指标 | 变更前 | 变更后 | 结论 |
|---|---|---|---|
| gold_recall | 100% | 100% | 真名金标全部被脱敏，不变 |
| biz_misfire | 2 | 2 | 通用业务语料改动条数，不变 |
| biz_misfire_name_class | 0 | 0 | 姓名类误伤（#49 关闭口径 ≤5），不变 |
| real_biz_misfire | 0 | 0 | 真实业务语料误伤（#51 起必须为 0），不变 |
| ambiguity_accuracy | 100% | 100% | 语义歧义集正确率，不变 |
| precision | 99.85% | 99.85% | 阴性语料保持原文比例，不变 |
| determinism | 100% | 100% | 同输入多次运行输出一致，不变 |
| idempotency | 100% | 100% | 二次脱敏不再产生新改动，不变 |

**基线说明**：上表「变更前」为 Issue #93 立项时的实测基线
（`python3 scripts/bench_metrics.py --json`，2026-12-12）；
「变更后」为当前 `main` 实测值。本次引入的是**工程门禁**，不触碰任何规则，
故八项指标应逐项不变——若 CI 显示某项发生变化，说明门禁本身引入了副作用，
必须查明原因后再合入。

## 二、变更说明

| 类别 | 说明 |
|---|---|
| 规则/阈值 | 未变更（`scripts/rules/`、`scripts/config.json`、`scripts/common_rules.py` 无改动） |
| 新增能力 | 静态检查门禁（ruff / mypy / 裸 except 增量基线）、覆盖率门槛、变更影响面门禁 |
| 修复缺陷 | `_redact_wmf_buffer` / `_redact_emf_buffer` 解析失败不再静默返回原缓冲区（fail-open → 显式降级登记） |
| 回归影响 | 脱敏规则与阈值均未变动，脱敏产物应逐字节不变 |

### 2.1 第二批（Issue #94：资源保护与文档口径）

| 类别 | 说明 |
|---|---|
| 规则/阈值 | 未变更（`scripts/rules/`、`scripts/config.json` 的**规则键**均未变动） |
| 配置新增 | `config.json` 新增**非规则类**资源保护配置：`max_file_size`（输入文件大小上限，单位 MB，默认 `0` = 不限制）与 `zip_guard`（zip bomb 四项阈值）。二者**不改变任何脱敏行为**，仅新增"拒绝"路径 |
| 新增能力 | zip bomb 防护（解压前体检）、`--max-file-size`（拒绝整个文件）、批处理并发按大小分档 |
| 文档口径 | README 新增八项指标表（**带口径来源与复跑时间**）、资源保护说明；`SKILL.md` 的 Version/version 双版本说明此前已存在 |
| 回归影响 | 脱敏规则、占位符、阈值**均未变动** → 八项指标应逐项不变 |

## 三、如何复跑

```bash
# 八项指标（与 CI gate 作业同源）
python3 scripts/bench_metrics.py --json

# 变更影响面门禁自身
python3 scripts/tools/quality_gate.py impact --base origin/main
```

## 四、豁免流程

若某次规则变更**确实**导致某项指标下降，且下降被判定为可接受
（例如为修复某个 P0 漏脱而放宽某条规则），须：

1. 在本表「结论」列写明下降幅度与**接受理由**（引用 issue / 评审结论）；
2. 在 `CHANGELOG.md` 的 `[Unreleased]` 段同步记录；
3. 由评审者在 PR 中确认——门禁只校验"填了、且是数值"，
   **不校验下降是否被接受**，这一判断必须由人做出并留痕。
