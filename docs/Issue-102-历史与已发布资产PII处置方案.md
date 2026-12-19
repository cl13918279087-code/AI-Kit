# Issue #102 — 历史与已发布资产的 PII 残留处置方案

- 立项日期：2026-12-19
- 立项来源：维护者复核（#96 关闭后的残留面）→ GitHub Issue #102
- 状态：**门禁侧已实施；资产下架与历史改写待所有者决策**

## 1. 问题边界

#96 关闭的三条已实测成立：发布流水线强制 `--strip-pii`、构建后三重断言、
默认分支快照的真名替换为合成夹具。**但它们覆盖的是「以后」和「当前快照」**，
不覆盖下面两个面：

| 面 | 现状（2026-12-19 实测） | 可见性 |
|---|---|---|
| 已发布资产 | `v1.6.0` / `v1.6.1` 的 4 个资产仍在线，manifest `pii_stripped=false`，包内含 7,399 条真实人名 | 任何人都能下载 |
| git 历史 | `git show c69641c:scripts/config.json` 可导出 7,399 条真实姓名 | `git clone` 即得 |

一句话：**HEAD 干净不等于仓库干净；本次构建达标不等于线上资产达标。**

## 2. 取证（可复跑）

```bash
# ① 已发布资产
python3 scripts/audit_release_assets.py
# 实测输出：
#   [ ok ] v1.6.2：manifest.pii_stripped=true，资产齐全
#   [FAIL] v1.6.1：manifest.pii_stripped 非 true —— 包内可能含未剥离的真实人名
#   [FAIL] v1.6.0：manifest.pii_stripped 非 true —— 包内可能含未剥离的真实人名
#   [ ok ] v1.5.0：manifest.pii_stripped=true，资产齐全

# ② 历史
python3 scripts/scan_history_pii.py
# 实测：27 处历史名册命中，均为 7,398/7,399 条 × scripts/config.json 与
#       scripts/rules/name.json 的历史版本；另有 tests/benchmark/gold_names.json
#       的 188 条（#96 已替换为合成夹具，但历史版本是真名）。

# ③ 当前快照（对照，应为绿）
python3 scripts/scan_repo_pii.py --strict
```

两个新脚本的**输出约束**：只报条数 + 内容指纹 + 路径 + 提交短哈希，
**从不回显名单条目**——扫描日志本身不能成为二次泄露渠道（与 #97 同口径）。

## 3. 本次已实施（门禁层）

### 3.1 `scripts/scan_history_pii.py`

- 枚举 `git rev-list --objects --all` 覆盖的**全部唯一 blob**，只取 `.json` / `.txt`；
- 按 blob 内容去重（同一份名单在 20 个提交里出现只报 1 次）；
- 复用 `scan_repo_pii.py` 的名册判据（姓氏开头 + 中文姓名形态 + 与公共词典重合率）；
- 存量登记在 `scripts/data/history_pii_baseline.json`（按内容指纹）：
  默认 WARN 放行，`--strict` 一律 FAIL；
- 接入 CI `history-pii` job（`fetch-depth: 0`，全量历史）；
- 实测：全量历史扫描 4.6s，命中 27 处，与人工核对一致。

### 3.2 `scripts/audit_release_assets.py`

- 遍历线上全部非草稿 Release，逐个读取 manifest 并断言三件事：
  manifest 资产在、`pii_stripped == true`、`.zip` 在；
- 存量登记在 `scripts/data/release_pii_baseline.json`，**必须带 `expires` 到期日**：
  未到期 WARN 放行、到期 FAIL、缺到期日按已到期处理（不允许无限期挂账）；
- 独立 workflow `Release Audit`：每周一 01:00 UTC 巡检 + 支持 `workflow_dispatch --strict`；
- 只用标准库（`urllib` / `json`），不引入新依赖。

### 3.3 文档

- `SECURITY.md` §5 防线表补两行（历史扫描、已发布资产审计）；
- `SECURITY.md` §6.1 新增**PII 泄露处置 runbook**（六步、带时限、带责任方）。

## 4. 待决策（属于所有者，不属于代码改动）

### 4.1 已发布资产（v1.6.0 / v1.6.1）

可逆方案（推荐先做）：把两个 Release 转为 **draft**，页面即不再对外可见，
资产与 tag 全部保留，随时可恢复；确认无人依赖后再决定是否彻底删除 `.zip`。

不可逆方案：直接删除 `.zip`，保留 manifest 与 sha256 作为审计物证。

无论哪种，Release 说明顶部都要加撤回通告（禁止使用、改用 v1.6.2）。

### 4.2 git 历史

三选一，须在 Issue #102 内记录决策与理由：

1. `git filter-repo` 重写 + force push——彻底，但变更全部 commit SHA，
   所有已克隆副本失效，需全体协作者重新 clone；
2. 仓库转 Private——保留历史完整性，牺牲公开共创属性；
3. 明确风险接受——写清接受理由、评审人、复核周期，并保留
   `history_pii_baseline.json` 作为长期可见的存量登记。

> 依据 `SECURITY.md` §6：历史改写必须由维护方统一协调，
> **不自行执行** `git filter-repo`。

## 5. 验收对照（Issue #102）

- [x] 历史名册可被自动检出，且对含 7,399 条名单的历史提交返回非 0（`--strict`）
- [x] 已发布资产可被自动审计，对 `pii_stripped=false` 返回非 0 并输出撤回指引
- [x] 两项门禁接入 CI，并有回归用例（11 条，夹具全合成）
- [x] `SECURITY.md` 含 PII 事件处置 runbook
- [ ] `v1.6.0` / `v1.6.1` 含名单的资产已删除、替换或转 draft，处置记录入库
- [ ] 历史清理方案已决策并记录
