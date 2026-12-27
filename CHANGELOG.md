# Changelog

## [1.7.1] - 2026-12-27（用户复检三份交付件：PDF 姓名列 / 文本框姓名 / 名单块）

> 用户复检八文件交付件指出三处漏遮误遮：周例会 PDF 第 7 页「秦胜利」「徐祖全」漏遮、
> 第 9 页「计财部」误遮；UAT3 规划 docx 文本框 5 人漏遮；差异分析启动会
> 「张俊霞」漏遮。逐条定性后整改，六组标准件比对保持 召回 100% / 误遮 0.47%。

### 新增

- **无分隔姓名串通道**（`_apply_name_chain_pass`）：文本框里姓名连写
  「黄华峰韩悦石艳平张乐韦俊辉…」，没有任何顿号/逗号，名单块规则（要分隔符）
  与单名规则（要上下文）都够不着。改为按连续汉字段做 DP 切分（3/2 字姓名），
  合形比例 ≥70% 且 ≥3 个姓名才整串遮盖。
- **Word 文档级已确认姓名传播**（`_record_confirmed_names` /
  `_propagate_confirmed_names`）：任一处被判定为姓名（姓名列/名单块）后，
  同文档其余出现处一并遮盖；仅传播 3 字以上姓名并跳过机构/地点后缀
  （避免「南平自来水」「洪山支行」误遮）。
- **PDF 姓名列候选改为「行内 CJK 段切窗」**：合并单元格常把「状态」与「责任人」
  拼成一条 line（「完成 秦胜利【3.26】…」「进行中徐祖全」），旧的
  「整行必须是 2~4 字纯汉字」直接判否 → 漏遮。改为按段切窗后交表头列坐标筛。

### 修复

- **PDF 误遮部门名「计财部」**：新增机构后缀守卫（部/处/科/室/局/组/中心…），
  姓名列候选与全文姓名传播两条路都拦住（「计财」被传播进「计财部」曾整格删黑）。
- **顿号名单块被前置通道打断导致尾项漏遮**（「缺席人员李旭、栗志芳、徐浩、张俊霞」）：
  通用词典层先把「徐浩」遮成 XXX，块结构断裂，S4 认不出名单 → 张俊霞漏遮。
  改为 ≥3 项的纯姓名名单块推迟给 S2/S4 整块处理。

## [1.7.0] - 2026-12-24（六组人工标准件比对驱动的脱敏效果整改）

> 以 6 组「原件 + 人工脱敏标准版」做三方比对（命中/漏遮/误遮），
> 初始召回 26.7%、误遮 19.6%；整改后六组**召回 100%、漏遮 0**，
> 误遮 0.47%（6 条均为既定口径）。测试 1201 passed。

### 新增

- **口令值通道（同位数 X）**：`_apply_password_pass` 在脱敏链最前执行。
  覆盖「初始密码为 Abc123」「密码（622695）」「登录口令是 xxx」等形态，
  值统一遮盖为**与原文等长的 X**；标签无值时（「密码长度不少于8位」）不动作。
  原 5 条固定 `******` 规则下线。
- **Word 表单式表格姓名通道**：`_process_table_form_names` 解决
  「标签格 + 值格」布局（会议纪要常见，`主持人 | 姓名 | 记录人 | 姓名`）
  无列头、无冒号导致的整体漏遮；支持顿号/逗号/空格名单逐个判定。
- **xlsx 列形态兜底**：`detect_name_columns_by_shape` —— 无表头
  （合并单元格、表头名为「A角/B角」）时，按列内姓名形态占比判定姓名列。

### 修复

- **xlsx 整份 0 遮盖（P0）**：单元格文本存于 sharedStrings，worksheet 只有
  索引 → 角色列检测恒空、遮盖恒 0。新增 `materialize_shared_strings`
  就地展开为 inlineStr；`parse_shared_strings` 解析字符串表。
- **xlsx 单元格被吞（P0）**：`_XLSX_CELL_RE` 在自闭合空单元格
  `<c r="A1" s="2"/>` 上误匹配，把紧随其后的单元格整段吞掉（姓名列因此全跳过）。
  新增 `_normalize_self_closing_cells` 预处理。
- **Word 多段表漏判**：表头不在首行（一个表内多个区块）时判不出姓名列。
  改为自上而下滚动扫描，遇表头即更新生效姓名列。
- **确认列字频闸门漏遮**：`_mask_confirmed_name_cell` 三级兜底
  （全局规则 → `redact_name_cell(relaxed=True)` → 形态强制遮盖）。
- **独立分支行后缀误遮**：`支行→分行` 这类流程链与句首主体不再被
  遮成 `XX支行`；`总行、分行` 口径保持不变。
- **业务条线名误遮**：`投资银行部`/`公司银行部`/`零售银行部`/`私人银行部`
  等被银行名规则拆成 `XX银行` 的问题，按用户口径归入通用职能保留；
  具体银行（`建行`/`微众银行` 等）仍照常脱敏。
- **xlsx 表头标签误遮**：整列姓名脱敏把「新开账号：」遮成「XXXX：」，
  改为以冒号结尾的单元格视为字段标签跳过。

### 口径与决策留痕

- **内网地址一律遮（2026-12-23 用户拍板）**：脱敏件只作参考、不交接收方使用，
  可读性让位于安全。`protect_urls`/`restore_urls` 机制保留但**默认不接入**；
  `test_issue76` 关于 IPv4/内网 URL 属有意脱敏项的断言继续有效。
- **通用业务部门不遮、具体机构必遮**：`org_name_rules.generic_words`
  增补 13 条通用部门词；`_BANK_GENERIC_KEEP` 增补 6 条业务条线词。
- **整词保护表按「只增不减」校验**：`common_word_guards` 与
  `org_name_rules` 的通用词表新增 `test_issue92` 断言，禁止删除既有保护词。

### 测试

- 全量 1201 passed / 3 failed（`test_build_package_runs_from_clean_dir`、
  `test_l6_01_package_runs_in_clean_dir`、`test_doctor_reports_ok_when_env_matches_lock`）；
  三项在干净 HEAD 工作树同样失败，属既有打包环境与依赖 lock 漂移问题。
- 口径变更同步修订：`test_issue63`（`******` → 同位数 X，新增 2 条用例）、
  `test_skill_full_validation.test_l1_03`（ORG 启用证据改用「某某部」）。

## [Unreleased] - 2026-12-19（历史与已发布资产的 PII 残留处置：#102）

> #96 收口的三条（发布流水线强制剥离、构建后三重断言、快照换合成夹具）
> 只覆盖「以后」和「当前快照」。本批次补上两个漏掉的面：
> **已发布资产**与 **git 历史**。

### 修复

- **git 历史名册无任何自动检查（#102，P0）**：`scan_repo_pii.py` 只扫工作区
  与待发布产物，从不看历史，于是 `git show <2026-11 的提交>:scripts/config.json`
  仍能导出 7,399 条真实姓名且 CI 始终绿。新增 `scripts/scan_history_pii.py`：
  遍历 `git rev-list --objects --all` 的全部唯一 blob，复用名册判据识别历史名册，
  输出只报条数与内容指纹（不回显条目）；存量按指纹登记在
  `scripts/data/history_pii_baseline.json`（默认 WARN，`--strict` 不豁免）；
  接入 CI `history-pii` job（`fetch-depth: 0`）。实测全量历史 4.6s、命中 27 处。
- **已发布资产的 PII 状态无人复核（#102，P0）**：`release.yml` 只断言「本次
  构建」，线上 `v1.6.0` / `v1.6.1` 的 manifest 仍是 `pii_stripped=false` 且
  `.zip` 可匿名下载。新增 `scripts/audit_release_assets.py`：遍历线上非草稿
  Release，断言 manifest 在、`pii_stripped` 为真、`.zip` 在；存量登记在
  `scripts/data/release_pii_baseline.json` 且**必须带到期日**（到期即 FAIL）；
  新增 `Release Audit` workflow（每周巡检 + 手动 `--strict`）。
- **处置流程无固定口径（#102）**：`SECURITY.md` 新增 §6.1 PII 泄露处置
  runbook（确认 → 24h 止损 → 禁用通道 → 5 工作日决策 → 留痕 → 10 工作日补门禁），
  §5 防线表补「历史名册扫描」「已发布资产审计」两行。

### 待决策（不属于代码改动）

- ~~`v1.6.0` / `v1.6.1` 含名单的资产转 draft 或删除，并加撤回通告~~ ——
  **已完成（2026-12-22）**：两个 Release 已转 draft 并加撤回通告，资产匿名访问 404。
- ~~历史层三选一（filter-repo 重写 / 转 Private / 明确风险接受）~~ ——
  **已完成（2026-12-22）**：按所有者决策执行 `git filter-repo` 重写，
  163 个提交 + 15 个 tag + 分支全部重写并强推；作者署名保持原样。
  全过程与验证见 `docs/处置记录-PII历史重写-20261222.md`。

### 历史重写后的门禁调整

- 历史基线新增 `synthetic: true` 语义：已登记且确认为合成夹具的指纹只打印
  `[info]`，`--strict` 也不失败；**未登记指纹仍然 FAIL**。
  `--update-baseline` 不自动置位，必须人工确认后再标。
- 重写后实测：69 处历史名册全部为合成夹具；全量真实姓名串匹配断言 0 命中。

### 测试

- `tests/test_issue102_history_and_release_audit.py`（11 条）：历史名册可检出、
  不回显条目、基线豁免与 `--strict`、干净仓库不误报、资产审计三类失败形态、
  到期日强制有效。夹具全合成，不引入真实姓名。

## [1.6.2] - 2026-12-18（PII 剥离收口 + CI 门禁根治：#96–#99）

> **main 领先 Release 说明**：本节变更已合并入 main，随 tag `v1.6.2` 发布。
> 上一版 v1.6.1 的**公开分发包与公开仓库**携带 7,399 条客户真实姓名
> （`scripts/config.json` 与 `scripts/rules/name.json`），自 `03aa268`
> （2026-11-24）起延续两个版本，故按 patch 位递增出补丁版完成剥离与门禁收口。

### 修复

- **发布构建从未开启 PII 剥离（#96，P0）**：`.github/workflows/release.yml`
  构建命令为 `python scripts/build_package.py --outdir ./dist`，脱敏能力
  （`--strip-pii`）早已存在但发布时从未传参，产物 manifest 恒为
  `pii_stripped: false`。现强制传 `--strip-pii`，并在构建后新增
  「发布包 PII 断言」步骤：`scan_repo_pii.py --package ... --manifest ... --strict`
  三重把关（manifest 声明、包内名册、包内 config 名单），任一不满足即中止发布。
- **`--strip-pii` 只洗快照、不洗规则文件（#96 根因之二）**：Issue #92 把配置
  拆到 `scripts/rules/*.json` 后，加载顺序变为 `config.json`（快照）→
  `rules/*.json`（**覆盖**）；而剥离只改写快照，`rules/name.json` 的完整名单
  仍进包并在运行时覆盖掉空名单 —— **即使传了 `--strip-pii` 也等于没做**。
  新增 `strip_pii_from_rule_file()`，对 `scripts/rules/*.json` 同口径剥离；
  并同步清空 `name_rare_char_layer.veto_words`（126 条条目本身即真实姓名）。
  实测：修复前剥离包仍报 `rules/name.json :: $.full_name_list 7399 条`，修复后归零。
- **通用分发模式（#96）**：上游安全契约是「无花名册即拒绝打包」（避免交付
  能力残缺的包）。公开 Release 面向不特定部署方，构建机上不应存在本行花名册，
  故新增显式 `--generic-dist`：显式声明后允许无花名册，包内只写空白模板，
  精确匹配层由部署方注入。**不传该旗标仍拒绝**，避免「无名单也打包」变成默认行为。
- **仓库门禁完全不看人名（#97，P1）**：`scan_repo_pii.py` 原先只校验四家机构名，
  对 7,399 条真实姓名始终绿灯。新增名册检测：
  · 键名形态（`*_name_list` 且 ≥500 条）直接判可疑；
  · 内容指纹（≥50 条、中文姓名形态 ≥90%、**以常见姓氏开头 ≥85%**、
    与公开人名词典重合率 ≤5%）。
  姓氏判据是关键：只用「中文短词 + 与词典零重合」时，姓名短语表、词边界对、
  机构词根等词表类数组共误报 10 处（最多一处 2,988 条）；加姓氏判据后误报归零。
- **存量基线增量门禁（#97）**：新增 `scripts/data/pii_baseline.json`，与 #93 的
  ruff/mypy 增量门禁同构——存量 5 处登记放行（CI 保持常绿），**新增名册立即失败**；
  发布路径与 `--package` 一律走 `--strict`，不读基线。每个基线条目都必须在
  名册外置（#96 第 4 项）完成后删除。
- **分发包扫描与断言（#96/#97）**：`scan_repo_pii.py` 新增 `--package`（扫 zip 内部）、
  `--manifest`（断言 `pii_stripped=true`）、`--strict`、`--no-roster-check`。
  实测可拦下历史泄漏包，对修复后的剥离包放行。

### 安全

- 扫描输出**永不回显名单内容**，只报条数、姓氏率与重合率，与 `--show-words`
  的既定姿态一致，避免扫描日志成为二次泄露渠道。

### 口径与发布一致性

- **银行卡号口径登记（#98，P2）**：#46 关闭时未留痕「银行卡号标准版不脱敏」
  的口径变更，导致后续误判为缺陷。现登记为已知限制，并落地 `enable_bank_card`
  显式开关（默认 `false`）：开启时启用上下文感知版卡号规则（仅替换数字段、
  保留关键词前缀、18 位身份证形态防误伤），`active_redaction_labels()` 按开关
  动态返回 `BANK_CARD` 条目，消除「标签表有条目但规则不生效」的死类目。
- **Release 资产一致性（#99，P2）**：v1.6.1 说明虚列 `.sig` 签名资产（未配置
  `RELEASE_GPG_PRIVATE_KEY` 时实际不产出）且包内 `ruleset_version` 与包版本不一致。
  新增 `verify_release_assets.py`：按实际产物生成 Release 说明并做双向一致性校验
  （说明↔产物、校验命令引用资产存在性），`.sig` 改为条件性产物据实说明；
  `release.yml` 改用 `body_path` 并在发布前生成 + 校验两步门禁；版本语义显式声明
  `ruleset_version` 与包版本不要求相等。

### 收口与 CI 门禁根治（2026-12-18）

- **仓库侧人名库合成化（#96 第 4 项）**：以确定性合成名册整体替换散落在
  测试夹具、统计表、文档与规则文件中的真实姓名（54 个受控文件 / 2,269 处），
  并对 `common_name_dict.txt` 混入的 4/5 字合成名、字频表把 21 个 GB2312
  二级生僻字误升 hot 档、合成姓氏字池灌入 `name_pool` 致「任务」被误脱敏
  三类连带污染逐一修正；同步补 `biz_guard_words` 与快照，八项门禁保持全绿。
- **合成化夹具的系统性适配**：18 个失败用例全部由「测试硬编码旧姓名」与
  合成库不对齐引起，逐文件按形态合规 + 词典层覆盖口径换用合成样本；
  `test_skill_full_validation` 的 3 个波动经干净 worktree 对照定性为
  本机沙箱 `tempfile` 删除受限 + spawn 多进程竞态，非代码回归（CI 环境 3/3 通过）。
- **CI Static 增量门禁新增违规修复**：16 处 ruff（现代注解 / `--fix` / S311 例外 /
  冗余编码声明）与 1 处 mypy arg-type 归零；同步 tqdm 4.70.1→4.70.2 的上游漂移。
- **覆盖率门槛**：`test_issue98` 补 3 个进程内用例（原启用态全走子进程，
  coverage 只统计主进程），`common_rules.py` 覆盖率 81.94% → 82.2%（门槛 82.06%）。
- **Lock 门禁根治（结构性）**：`requirements.txt` 用范围声明而门禁要求
  「pin == pip-compile 当前解析的最新版」，上游每次发版必红（tqdm 4.70.2、
  ruff 0.17.8 连续两次）。改为校验「每个直接依赖已 pin 且 pin 落在声明范围内」，
  移除无用的重编译；哈希闭包仍由 `--require-hashes` 校验。

- **发布自检阻断：剥离包花名册模板双写（发版前实测发现）**：
  `scripts/data/extra_name_list.txt` 既被 `collect_files` 收进待打包文件，
  又是 `--strip-pii` 的 `extra_name_list_file` 空白模板路径，两处各写一次 →
  zip 出现重名条目、manifest 出现两条同 path 记录；而 `verify_release.py`
  的逐文件哈希只取 `zip.read()` 返回的**最后一份**内容，第一条必然不符，
  Release 自检 FAIL、发布无法产出。现统一预构造模板表：命中的文件直接用
  模板内容替换且只登记一次，未命中的模板照常补写；新增回归用例锁定
  「包内无重名条目 + manifest 每条哈希与实际内容一致」。修复后 60 个文件
  全部一致，发布自检通过（仅剩未配置 GPG 签名的既有 WARN）。

### 验证与收口

- 最终 CI run `50116592922`（sha `f9ffc984`）**10/10 job 全绿**；
  全量测试 1200 passed / 0 failed（干净环境），仓库 PII 名册扫描 0 命中，
  八项指标门禁 `gold_recall=1.0` / 真实业务语料零误伤。
- 提交链：`3bcda42`（主收口）→ `94af60a`（CI 修复）→ `71ddde2`（覆盖率）
  → `f9ffc98`（Lock 门禁根治），均未改写历史；`#96/#97/#98/#99` 四个 issue
  全部回评关闭，开放 issue 归零（98/98）。

### 测试

- 新增 `tests/test_issue97_roster_scan.py`（15 例）：指纹命中 / 短语表反例 /
  公共词库豁免 / 基线豁免与 `--strict` 阻断 / 输出不泄露 / 分发包模式 /
  历史泄漏包拦截。
- 新增 `tests/test_issue96_release_pii.py`（10 例）：规则文件剥离 / 快照否决名单
  剥离 / `--generic-dist` 必须显式 / release.yml 强制剥离与二次断言 / 端到端
  构建后包内名单清零且字频表保留（识别能力不被剥离废掉）。
- 新增 `tests/test_issue98_bank_card_scope.py`（14 例）：默认不脱敏 / 开关运行时
  可配 / 关键词后脱敏且非上下文数字保留 / 标签表动态条目 / 手机与身份证标签
  不受影响 / 文档已知限制与 #46 交叉引用 / schema 与真实配置校验。
- 新增 `tests/test_issue99_release_asset_consistency.py`（19 例）：必选资产缺失 /
  说明虚列 .sig / 产物漏登记 / 校验命令引用不存在资产 / 锁文件非资产 /
  生成说明与实际一致 / 条件性签名 / 版本语义 / 包内双版本 / 发布流程生成校验门禁。

## [1.6.1] - 2026-12-13（v1.6.1 补丁版：修复 v1.6.0 发布流水线与 CI 长红）

> **main 领先 Release 说明**：本节变更已合并入 main，随 tag `v1.6.1` 发布。
> 上一版 v1.6.0 的 Release 流水线虽已产出产物，但其**发布包内含下述
> doctor.py stdout 污染缺陷**（内网 Agent 以 `--json` 编排时无法解析），
> 故按 patch 位递增出补丁版修正。

### 修复

- **Release 流水线版本号提取失败（硬阻断，Release 无法产出）**：release.yml
  三处内联正则用 `read_text()[:400]` 截断取版本，#84 新增的注释把
  `version: 1.6.0` 挤到第 689 字符 → 正则返回 None → 流水线崩在
  `AttributeError: 'NoneType' object has no attribute 'group'`。
  新增 `scripts/tools/read_version.py`，按 frontmatter 边界（首行 `---`
  到下一个 `---`）解析，不再依赖「前 N 字符恰好含版本号」。
- **CI 漏装可选依赖导致 unit / coverage 长红**：#84 把依赖拆成必装/可选
  两个文件后，CI 的 5 处安装步骤未同步补 `requirements-optional.lock.txt`，
  报 `ModuleNotFoundError: No module named 'docx'`。已补齐。
- **lock 生成器不校验目标 Python 兼容性**：原实现只看版本约束不看
  `requires_python`，numpy 被解析到 2.5.5（声明 `requires_python>=3.12`），
  而 CI 跑 3.11 装不上 → Lock 作业报「仓库 pin 与重新编译结果不一致」。
  新增 `TARGET_PYTHON="3.11"` 并在 pip 解析后逐个复核、不兼容则按目标
  版本重选（numpy 2.5.5 → 2.4.6）。
- **CI 把 doctor.py 的「告警」当「失败」**：doctor 退出码 2 表示「无失败项
  但有能力降级」，CI 原按非零即红。改为只对 1（阻断）/3（自检无法执行）
  判红，2 记为 WARN。
- **doctor.py --json 的 stdout 被第三方警告污染**：体检需 import 可选依赖，
  而 PyMuPDF ≥ 1.25 的 `import fitz` 会往 stdout 打印弃用警告，
  使 `--json` 输出变成 `warning: ...\n{...}` → `json.loads` 抛
  JSONDecodeError（CI 11 例长红）。现导入期重定向 stdout → stderr，
  stdout 始终只承载 JSON。

### 修复（#95）

- **交付产物混入 secure_tmp 属主标记文件（泄露处理机 PID 与时间戳）**：
  `secure_tmp.mkdtemp_secure()` 会在临时目录根部写 `.secure_tmp_owner`
  （记录属主 PID + 创建时间，供启动清扫判定「属主是否还活着」）。
  而打包交付产物的四处代码直接对临时目录 `rglob("*")`，把这个**内部实现
  细节打进了交付产物**：
  · `redact_word.py::_repack_docx()` —— 产出的 .docx 多出 `.secure_tmp_owner`
  · `redact_word.py::_redact_ole_docx_inplace()` / `_redact_ole_zip_inplace()`
  · `redact_excel.py` / `redact_ppt.py` 的重新打包处
  后果：交付给内网的文件里多出一个无意义的隐藏文件，且泄露处理机 PID。
  修复：`secure_tmp.py` 导出公开常量 `OWNER_FILE_NAME`，四处打包点排除该文件。

### 补测（#95）

- **Word 嵌入附件（OLE）递归脱敏链路此前零测试覆盖**：这条链路是安全相关
  的核心能力（嵌入的 docx / xlsx / pptx 也须脱敏），却完全没有测试。
  新增 `tests/test_issue95_coverage_backfill.py` 覆盖 15 个场景：嵌入 docx /
  xlsx / pptx 的递归脱敏、缺 olefile 时降级可见、嵌套 ZIP 受 #94 zip bomb
  防护约束、银行 Logo 三条识别策略、EMF / WMF 解析失败须登记降级 +
  人工检查（#93 fail-open 治理）、交付产物不得混入 `.secure_tmp_owner`。

### 维护（#95）

- **覆盖率门槛基线的环境错配**：`redact_word.py` 的门槛 60.54% 是在
  「开发机未装可选依赖」的环境下标定的——依赖缺失使大量
  `except ImportError:` 兜底分支被计入「已覆盖」；CI 补装
  `requirements-optional.lock.txt` 后这些分支不再执行，实测降到 56.96%，
  导致 Coverage 作业自 #93 合并起**从未绿过**。
  按 ratchet 只进不退的口径，此处**不下调**门槛，而是补测试把 CI 环境下
  的真实覆盖路径测起来；补测后 CI 实测 redact_word 66.78%，门槛按
  「CI 实测 - 0.5pp」重标为 66.28（common_rules 82.06 / manifest 92.95 /
  pipeline 65.62 / overall 53.79），**Coverage 作业自 #93 合并以来首次转绿**。

### 维护

- 裸 except 增量门禁：新增代码中的 `except Exception` 全部改写为具体
  异常类型（`ImportError` / `InvalidSpecifier` / `InvalidVersion`），
  存量豁免基线保持只减不退。

## [1.6.0] - 2026-12-13（v1.6.0 内网分发版：批次十三 #83/#84 + 批次十四 #85–#94 架构与安全审计整改）
### 批次十三 #83 文档级偏移漂移修复 + #84 装载验证改进项


> 批次十三与批次十四同属 v1.6.0，同批发布。

#### ① 缺陷修复（#83）

- **#83 混合结构 docx 中身份证号仅遮前 3 位，15 位明文残留**（P0，违反 G2 证件号零残留）：
  - 根因一：`_extract_full_text()` 为段落分隔符 `"\n"` 也占用了一个 `ranges` 槽位，
    导致 `ranges` 与 `nodes` **错位一位**，跨段 span 被写入错误段落——
    实测"张三"的 span 写进身份证所在段落，把 `110101199001011234` 打断成
    `XXX` + 15 位明文，后续正则兜底再无完整串可命中。
    修复：分隔符只计入 `full_text` 的 offset，不再占 `ranges` 槽位；
    并加 `len(nodes) == len(ranges)` 不变式断言。
  - 根因二：LLM/检测器返回的 `start/end` 属**预筛文本坐标系**，
    而回写用**全文坐标系**，两者不同源直接混用会漂移。
    修复：新增 `_build_llm_offset_map()` 建立逐字符映射，
    并校验偏移处文本确为该实体，否则回退文本搜索。
  - 根因三：`_apply_spans_to_nodes()` 对**跨 run 实体整体跳过**（"跨节点即跳过"），
    Word 把身份证拆进多个 `w:t` 时彻底漏脱。
    修复：跨节点 span 改为"替换串写入首节点、其余节点删除被覆盖字符"。
  - 附带修正：纯规则模式下实体替身被计入"LLM实体"（统计与实际能力相反），
    现按 `source` 归类为"LLM实体"/"规则实体"；
    offset 精确回写层**只承载 LLM 实体**，
    role_word/regex 层粗粒度实体交由段落级 regex 兜底
    （避免"汇报进展"类业务短语被当人名先写入，破坏 #52 称谓口径）。

#### ② 装载验证改进项（#84）

- **改进 1（P1）银行卡能力与文档宣称不符**：采用方案 (b)——
  在 SKILL.md / README.md / references 明确"标准版不脱敏银行账号"，
  并移除 `REDACTION_LABELS["BANK_CARD"]` 死条目（该标签永不命中，统计口径失真）。
- **改进 2（P2）分发包 zip 中文条目未置 UTF-8 标志位**：包内条目名改为 ASCII 路径
  `install-notes/README.md`（正文首行保留中文标题），
  写入统一经 `_zip_write()` 显式置 UTF-8 标志位 0x800 并校验条目名为 ASCII。
  修复 macOS 自带 unzip 报 `write error (disk full?)` / `fchmod: Bad file descriptor`、
  留下乱码名残缺文件的问题（同类见 Issue #67）。
- **改进 3（P2）doctor.py 对 `--strip-pii` 产物固定误报**：
  关键项判定由"值非空"改为"键存在"；`*_file` 型配置额外校验文件可达且非空；
  内联名单为空但已外置时输出 INFO 而非 WARN。
- **改进 4（P2）semver 与 main 不同步**：SKILL.md `version` 递增至 `1.6.0`，
  并在 frontmatter 固化 semver 递增口径（整改批次合并即递增，不等 Release）。
- **改进 5（P3）可选依赖未分组**：拆分 `requirements-optional.txt`，
  `requirements.txt` 只保留必装项；doctor 输出"缺失影响 + 是否阻断投产"。

### ① 清单密级分级（#85）


- 清单输出从「全量原文」改为**三档密级**（`summary` / `masked` / `full`），
  默认 `masked`：实体原文遮罩 + `sha256[:8]` 指纹，上下文整体指纹化为
  `[masked#xxxxxxxx]`；落盘权限收口到 `0600`。
- 三档的差异此前完全不存在——运维在「要不要把清单发给业务方」这个问题上
  没有任何可选口径，只能二选一：发全文（泄露）或不发（没法排查）。
- **收尾补录（CLI 闭环）**：`--manifest-level` 此前只存在于函数形参、CLI 未暴露，
  验收标准「`--manifest-level full` 需显式指定」无法达成。现 `redact_all.py` 支持
  `--manifest-level summary|masked|full`（两种写法），非法值退出码 1 且不产清单，
  `full` 档打印密级醒目提示；`to_markdown()` 增 level 参数，
  **Markdown 与 JSON 两出口同档同源**（此前 Markdown 恒遮罩、full 档下与 JSON
  口径割裂）；summary 档 Markdown 不再输出实体明细章节。
  新增 `tests/test_issue85_manifest_cli_level.py`（15 例）。

### ② fail-open 治理（#86）


- 部件级异常不再静默放行：降级写入 `manifest.degradations`，退出码非 0；
  会话级状态隔离到 `run_context`；产物级残留复检（`residual_gate`）
  不通过时以退出码 3 隔离产物，避免「带着残留的产物被当成正常产出交付」。

### ③ LLM 出网守卫加固（#87）


- `allow_redirects=False`、`Session(trust_env=False)`（不读环境代理）、
  DNS 解析后复核全部解析 IP 必须落在内网网段、`strict_dns` 失败即关闭
  （fail-closed，不再「解析失败就放行」）；manifest 增出口审计字段。

### ④ 公开仓库敏感物治理（#88）


- `config.json` 的 `bank_names` 内联名单外置（`bank_names_file`），
  `org_name_rules.bank_entities` 移除对应条目；全库 40 个受控文件的中性化。
- **结构性发现**：`scripts/common_rules.py` 原将**整段银行规则**包在
  `if bank_names:` 条件块内——清空内联名单会使 11c 通用兜底、11b 分支行、
  D-12 前缀豁免、D9 前导词剥离、11d 地名**整块失效**
  （实测 `'宁夏银行' -> '宁夏银行'`，清空前为 `'XX银行'`）。
  修复：把通用规则拆出无条件执行，仅「配置化专名 pattern」与
  「分行支名前缀表」受 `bank_names` 驱动。
- 新增 `scripts/scan_repo_pii.py` 作为 CI 常驻防线（词表由 CI Secret 外部
  注入、不入库；内置词表以片段拼接运行时构造，扫描器源码不含字面量；
  命中只报长度不报原文，避免 CI 日志二次泄露），CI 新增 `pii-scan` job。
- 新建 `SECURITY.md`：敏感物七类判定口径、GitHub Private Reporting 渠道、
  响应时限分级、历史泄露协调口径。

### ⑤ 临时区与产物生命周期（#90）


- 新增 `scripts/secure_tmp.py`：`mkdtemp_secure()`（0700 + 属主 PID 标记 +
  进程级注册表）、`install_process_guards()`（atexit + SIGTERM/SIGINT）、
  `cleanup_stale_temp_dirs()`（**属主已死 → 立即清理 / 属主存活 → 跳过 /
  无标记且超 TTL(24h) → 清理**）、`secure_file()` / `secure_dir()` /
  `restrict_umask()`、`shred_file()`、`temp_area_report()`。
- 8 处 `mkdtemp` 全部改造；7 个 CLI 入口统一装 `umask 077` + 进程兜底 +
  启动清扫；产出件与清单 chmod `0600`；新增默认关闭的 `--shred-input`。
- doctor 新增「G. 临时区与生命周期」组（可写性 / 权限 / 加密卷 / 历史残留），
  加密卷判定为 best-effort：macOS 查 `diskutil info` 的 FileVault 字段，
  **无法判定时给手工确认提示，绝不误报为已加密**。

### ⑥ 供应链可信度（#91）


- **依赖锁定**：新增**三档 lock**——`requirements.lock.txt`（必装 9 包）、
  `requirements-optional.lock.txt`（可选 23 包）、`requirements-dev.lock.txt`
  （开发 5 包），均含全平台 sha256 摘要，格式与 `pip-compile --generate-hashes`
  兼容，可直接 `pip install --require-hashes -r <lock>`。
  此前 `requirements.txt` 里「精确锁定版本见 requirements.lock.txt」
  是**空头支票**——文件根本不存在。
  分三档而非合一份的原因：三份声明的**安装语义**不同（必装=缺失即崩 /
  可选=缺失只降级 / 开发=内网不需要），合成一份会迫使内网把 pytest 等
  开发依赖装进生产环境；三档中共享的包版本由 CI 强制一致。
- **顺带修复**：`requirements-optional.txt` 的 `xlwt>=1.5,<2` 在 PyPI 上
  **无任何满足版本**（最高 1.3.0），导致 `pip-compile` 直接失败、
  可选依赖分组无法整组安装。现收敛为 `xlwt>=1.3,<2`。
- 新增 `scripts/gen_requirements_lock.py`（自研 lock 生成器：pip 解析闭包 +
  per-version JSON 取全平台哈希 + 缓存复用）、`scripts/gen_sbom.py`
  （CycloneDX 1.5 SBOM）、`scripts/verify_release.py`（装载前校验器：
  验签 → sha256 → 包内逐文件哈希 → lock 一致性 → SBOM → 构建环境）。
- `build_package.py` 的 manifest 增记 `requirements_lock_sha256` /
  `requirements_lock_pins` / `requirements_dev_lock_sha256` / `build_env`；
  manifest **同时随包分发**（收包方只有 zip 也能核对包内文件与 lock）。
- doctor 新增「H. 供应链」组（**必装项版本与 lock 不一致 → FAIL 禁止投产**，
  可选项不一致 → WARN）；CI 新增 `lock` job（三重校验：结构完整 + 哈希齐备 /
  `--require-hashes` 可装 / pip-compile 重新编译后直接依赖 pin 一致），
  且 CI **自身也按 lock 安装**（否则「回归全绿」不代表可复现）；
  新增 `.github/workflows/release.yml`（产出 `.sig` + SBOM 并附到 Release）。
- **验收硬指标达成**：篡改包上 `verify_release.py` 返回**退出码 1**。

### ⑦ 批次十四剩余项补录（#92 / #93 / #94）


原「待补」段已闭环，三项均已实施并回评关闭：

- **#92 规则追溯与配置分域** → 见本文 ⑧ 节；
- **#93 工程门禁与静态检查** → 见本文 ⑨ 节；
- **#94 资源保护与文档口径** → 见本文 ⑩ 节。

**发布状态**：本版 `version: 1.6.0` / `Version: V1.6.0`，随 tag `v1.6.0` 发布。

### ⑧ 规则追溯与配置分域（#92）


- **清单新增追溯三元组**：`ruleset_version` / `config_sha256` / `git_commit`
  （另含 `schema_version`）——拿到一份三个月前的报告，能明确回答"当时用的是
  哪版规则、什么配置、哪次构建"。`git_commit` 优先取包内 `BUILD_INFO.json`
  （构建期注入），其次环境变量 `AIKIT_BUILD_COMMIT`，再次开发态 `git rev-parse HEAD`。
- **配置按规则域拆分**：`scripts/rules/` 下 `name` / `id_card` / `contact` /
  `organization` / `date` 五个域文件为规则真源；`scripts/config.json` 是
  **自动生成的完整快照**（加载时合并以保持兼容），改动规则只动小文件，
  改完跑 `scripts/tools/sync_config.py` 刷新快照即可。
- **配置 schema 化**：`scripts/config_schema.json` + `scripts/config_loader.py`，
  非法配置**在启动阶段即失败**（`ConfigError` → 退出码 2），不再拖到某份文档
  跑批时才暴露；快照与真源漂移同样启动即失败（防"改了 rules/ 忘了刷新快照"）。
- **CI 新增 `ruleset` 作业**：配置 schema 校验 + 「规则文件变更必须同时改
  CHANGELOG.md」强制检查——否则追溯字段只对"记得写 changelog 的人"成立。
- 新增 `tests/test_issue92_traceability.py`（22 例）。

### ⑨ 工程门禁与静态检查（#93）


- **CI 从「只会语法编译」升级为四道新门禁**：新增 `static`（ruff / mypy /
  裸 `except` 增量门禁）、`coverage`（核心模块覆盖率门槛）、`impact`（规则变更
  必须附八项指标前后对比）三个作业；此前 `.github/workflows/ci.yml` 的 `lint`
  job 只有 `python -m compileall`，仓库内**无任何静态检查配置**。
- **新增 `pyproject.toml`**：ruff 规则集 `E,F,W,B,UP,S,BLE`、mypy 渐进配置
  （`common_rules` / `pipeline` / `manifest`，`strict=false`）、pytest 与
  coverage 配置——静态检查从此有了配置载体，不再靠"记着跑"。
- **裸 `except` 增量门禁（AST 扫描）**：存量约 200 处记入
  `quality/baselines/bare_except.json` 豁免但可见；**新增未标注即 CI 拒绝**。
  另开「逐条标注」通道：
  `# aikit-bare-except: 预期=... 兜底=... 降级=是|否`，三要素齐全即放行
  （「降级=是」表示已登记进 `manifest.degradations`）。
- **矢量图 fail-open 治理**：`_redact_wmf_buffer` / `_redact_emf_buffer` 解析失败
  **不再静默返回原缓冲区**，改为抛 `MetafileParseError` → 登记人工检查 +
  `metafile_parse` 降级事件 → 进入 `manifest.degradations` 与批量报告。
  此前「图里的文字没被处理」与「图里没有文字」在外部完全不可区分。
- **覆盖率门槛**：`quality/coverage_thresholds.json` 记录核心四模块
  （`common_rules` / `pipeline` / `redact_word` / `manifest`）的实测阈值，
  ratchet 口径（只进不退），低于门槛 CI 失败。
- **变更影响面门禁**：改动 `common_rules.py` / `config.json` / `rules/` 时，
  必须同批次更新 `docs/quality/impact_report.md` 并填齐八项指标前后对比，
  否则 CI 失败——否则"改了规则但没测"与"改了规则且指标不退化"不可区分。
- **门禁工具链进开发依赖**：`requirements-dev.txt` 增加 `ruff` / `mypy` /
  `pytest-cov`，`requirements-dev.lock.txt` 同步刷新（哈希锁定）。
- 新增 `tests/test_issue93_quality_gate.py`（23 例）。

### ⑩ 资源保护与文档口径（#94）


- **zip bomb 防护（解压前体检）**：新增 `scripts/zip_guard.py`，`redact_word` /
  `redact_excel` / `redact_ppt`（含嵌入对象递归解压）不再直接 `extractall`，
  改为解压前体检——**条目数**（默认 50,000）、**单条目体积**（512MB）、
  **总解压体积**（2GB）、**压缩比**（200:1）、**条目路径越界**五项，
  任一项越界即**拒绝**（零磁盘写入、原因明确）。
- **输入文件大小上限**：`config.json` 新增 `max_file_size`（MB，`0` = 不限制），
  CLI 新增 `--max-file-size`（`redact_all.py` / `pipeline.py`，支持 `50` /
  `50MB` / `1GB` 写法）；超限文件**整体拒绝**并给出明确错误，**不做部分处理**。
  参数经环境变量 `AIKIT_MAX_FILE_SIZE` 传给批处理子进程（否则父进程限了、
  子进程不限等于没限）。
- **批处理并发按大小分档**：小文件（<50MB）满并行、大文件（50~200MB）≤2、
  超大文件（≥200MB）串行——避免"一批大文件 × 满并行"打满内存。
- **文档口径**：
  - README 新增八项指标表，**每行带口径来源（文本级 / 门禁）与复跑日期**，
    并注明「产物级指标未随本表复跑」；表格由 `scripts/tools/metrics_table.py`
    自动生成，不手写、不漂移；
  - `SKILL.md` 的 `Version`（对外发布标识）/ `version`（semver，装载契约）
    差异说明此前已存在（#84 改进 4），本次复核确认无需改动；
  - `requirements.txt` 引用的 `requirements.lock.txt` 已由 #91 补齐，
    本次复核确认引用成立。
- 新增 `tests/test_issue94_resource_guard.py`（22 例）。

## [1.5.0] - 2026-11-08（v1.5.0 内网分发版：PII 治理 + 依赖闭包 + 外置名单贯通）

### 背景

技能包拟安装到**企业内网**。以「银行资深架构师 / 内网 Agent 平台」视角复核
分发链路，发现三类阻断级问题与四类 PII 治理缺口：仓库能跑 ≠ 内网能装、
≠ 内网能脱敏、≠ 分发出去不外泄客户信息。

对应社区 Issue：#65 / #66 / #67 / #68 / #69 / #70 / #71 / #72 / #73
（统一归入里程碑 **v1.5.0 内网分发版**）。

### ① 阻断级缺陷修复

- **#65 运行时依赖闭包自动推导**：原 `DEV_SCRIPT_EXCLUDE` 把
  `table_role_detector` 等模块当"开发期脚本"剥离，但它们在运行时 import 链上
  （`redact_excel.py:22`、`redact_ppt.py:33` 为**顶层 import**），
  导致内网装包后 Excel/PPT 直接 ImportError。
  改为 `_runtime_closure()` 用 AST 从运行时入口求 import 闭包。
- **#66 D16 精确匹配层读取外置花名册**：`_build_patterns()` 原取
  `cfg.get("full_name_list")`（仅内联），分发包剥离内联名单后，
  外置花名册在 D16 直配层**完全失效**。改用 `_get_full_name_list(cfg)`。
  实测四类场景（冒号槽位 / 单列 / 姓名在前 / 顿号名单）全部正确脱敏。
- **#67 zip 路径分隔符归一**：Windows 下产出 `references\\xxx.md` 怪路径，
  Linux 解压后目录丢失且条目重复。新增 `_as_posix()` 统一归一。

### ② PII 治理（#68~#71）

- **#68 字频表外置**：`full_name_list` 有双重身份——D16 精确名单（PII，须剥离）
  + 名字位字频自举种子（聚合统计，非 PII）。原剥离实现把两者一起丢掉，
  导致闸门失效、热字集 262 退回全池 1283。现剥离时同步导出
  `name_char_freq_map`，**闸门行为与原始完全一致，召回不掉**。
- **#69 目标银行名单外置**：新增 `bank_names_file` / `AIKIT_BANK_NAMES`，
  剥离内联客户银行名；`biz_guard_words` 移除客户项目组代号
  （该项目组本应按普通机构名脱敏，保留豁免反而把客户信息带进内网）。
- **#70 extra_name_list 外置**：#60 D-5 引入的 20 条人工确认真名同属客户 PII，
  新增 `extra_name_list_file` / `AIKIT_EXTRA_NAME_LIST`，与花名册同构。
- **#71 案例人名改写动态推导**：改写规则改为「静态表 ∪ 从配置动态推导」，
  名单更新不再漏项；**数据文件（config.json / 公共语料）不参与人名改写**，
  避免把名单数据本身改掉导致包内召回归零。

### ③ 打包契约（#72 / #73）

- **#72 `--roster` 参数化**：保留上游「未提供花名册即拒绝打包」的安全契约，
  但花名册路径改由命令行参数指定，**无需改动仓库 `config.json`**。
- **#73 AST 闭包区分顶层 / 函数内 import**：顶层 import 是硬依赖（缺失即
  ImportError），函数内延迟 import 是软依赖。仅硬依赖 + 被硬依赖模块引用的
  软依赖纳入包；`bench_metrics.py` 等纯评测资产显式排除。

### 验证

- 全量测试 **537 passed**（剩余 4 项为 Windows 权限语义差异，基线同样失败）
- 分发包 PII 校验：客户真实人名 / 客户机构名 **零命中**，公共语料 117201 条完整
- 闸门行为：剥离前后热字集 262 / 温字集 693 **完全一致**
- 七组真实文档实跑：填入完整花名册后 g1/g2/g4/g5 与未剥离本地版**输出完全一致**，
  g6/g7 差异仅为占位符长度，**姓名残留 0**

## [Unreleased] - 2026-11-07（技能文件头按平台规范填制完善）

### 变更

- `SKILL.md` frontmatter 按平台文件头规范填制完善，新增字段：
  `display_name`（文档脱敏）、`author`（hui.zhao18）、`department`（BUCON）、
  `Version`（V0.0.1）、`Usage_scope`（云端本地都能使用）；
  `name` 保持 `doc-redact`（小写 + 短横线分隔，兼作唯一标识 key），
  `description` 改为带引号的中文用途描述。
- `Version`（对外发布标识）与 `version`（内网装载契约 semver）并存，
  职责分离：后者供 Agent 做升级/回滚判定，`scripts/build_package.py` 只读小写 `version`。
- `README.md` 增补「技能元信息」表，`docs/内网部署指南.md` 同步 4.1 装载示例与版本标识发布流程。
- `tests/test_install_readiness.py` 新增 4 项文件头契约测试（字段齐备、name 命名格式、
  中文展示名与描述、双版本字段格式），共 35 项通过。

## [Unreleased] - 2026-11-07（内网安装就绪性整改第四批：技能包可无缝装载至内网 Agent）

### 背景

以「银行资深 AI 专家 / 内网 Agent 平台」视角复核本技能包的**内网可装载性**，
识别出 8 类不符合项。核心风险在于：**仓库能跑 ≠ 内网 Agent 能装**。
四层差异：① Python 包缺失（import 期失败）② 外部二进制缺失（功能期降级）
③ 开发者本机路径残留（内网必然不存在）④ 分发包内容边界（仓库 ≠ 可交付物）。
本批次全部实施整改（改代码 + 补测试 + 验证 + 提交）。

### ① 新增安装自检工具 `scripts/doctor.py`

- 装载后一键体检，**六组检查**：Python 版本（≥3.9）、必需包（`lxml`/`requests`/`tqdm`）
  与可选包（13 项）、外部二进制（`tesseract`/`soffice`/`antiword`）、包内必需文件（9 项）、
  LLM 端点合规（复用 `llm_egress.check_egress`，口径同源）、开发者本机路径残留。
- 退出码门禁语义：`0`=通过 / `1`=必装项缺失或端点不合规（**禁止投产**）/
  `2`=仅告警（可运行，须确认降级影响面）/ `3`=自检无法执行。
- `--json` 机器可读（供内网合规扫描归档）、`--strict`（告警升级为失败）、
  `--base-url`（可重复）校验实际使用的 LLM 端点。
- 实测 36 项检查：通过 28 / 提示 1 / 告警 7 / 失败 0；公网端点 `https://api.openai.com/v1`
  → fail + exit 1；内网端点 → ok。

### ② 依赖声明修复（装完即崩项）

- `requirements.txt` 重写为分层 + 版本约束口径。
- **补入 `tqdm`**：`pipeline.py` 顶层 `from tqdm import tqdm`，缺失则 `import pipeline`
  直接失败，且两个测试文件 `import pipeline` → CI 上 collection error。
- 补齐 `jieba`（分词）；`requirements-dev.txt` 新建，测试依赖独立。
- **依赖声明唯一来源**：`requirements.txt`（运行时）+ `requirements-dev.txt`（测试）；
  CI 各 job 一律按 requirements 安装，不再手写包名清单。

### ③ 开发者本机硬编码路径清零

- `mine_guard_words.py` / `mine_boundary_pairs.py` → `AIKIT_CORPUS_DIR` 环境变量优先。
- `redact_iterative_v2.py` / `redact_iterative_compare.py` → `AIKIT_WORK_DIR` 环境变量优先。
- `test_common_rules.py` 文档字符串、`references/redaction_spec.md` 示例路径 → 通用写法。
- `grep /Users/clzxr scripts/` 仅剩注释行（已改通用）。

### ④ LICENSE + 内网部署指南

- 新增 `LICENSE`：MIT + 「第三方组件与数据许可说明」（Apache-2.0 语料许可、
  通用人名词典适用 Apache-2.0、`full_name_list` 属使用方自有数据可用 `full_name_list_file` 替换）。
- 新增 `docs/内网部署指南.md`（九章）：部署形态总览 / 分发包准备（含人名清单三种处置
  口径 A保留 B外置 C脱敏）/ 内网侧安装（校验、解压、pip 内外网镜像与离线 wheelhouse、
  外部二进制、自检门禁）/ Agent 装载与调用 / LLM 端点合规 / 数据目录与权限 /
  升级与回滚 / FAQ / 文件清单速查。

### ⑤ 分发包构建脚本 `scripts/build_package.py`

- 产出**三件套**：`doc-redact-<version>.zip` + `.zip.sha256`（验签）+ `.manifest.json`
  （逐文件 SHA256 + 依赖声明 + 外部二进制清单）。
- **最小运行集 31 文件**（剥离 `tests/`、`docs/`、`.github/`、`scripts/mine_*.py`、
  `bench_metrics.py` 等开发资产）。
- `strip_pii_from_config()`：清空内联 `full_name_list`；**未配置 `full_name_list_file`
  时直接 `raise SystemExit`**（拒绝交付「看着干净但能力残缺」的包）。
- 包内自动写入「安装与部署说明（分发包内）」。
- 实测 587,019 字节；解压到干净目录后 doctor 通过 + 真实脱敏冒烟通过。

### ⑥ `SKILL.md` 元数据与装载契约

- frontmatter 新增 `version: 1.0.0`、`requires_python: ">=3.9"`、
  `requires_binaries: [tesseract, soffice]`、`license: MIT`（Agent 注册入口）。
- 新增「零、安装与自检（装载后必做）」章节：pip 安装 + `doctor.py`；退出码语义表；
  包根定位约定（`SKILL_ROOT`），保证包内脚本自解析路径不依赖 CWD。

### ⑦ `config.json` 真实人名库外置化

- 新增 `full_name_list_file`（紧邻 `common_name_dict_file`）。
- 统一入口 `common_rules._get_full_name_list()`：语义 = **内联 ∪ 外置**（外置优先、
  去重保序）；4 处原调用点全部改走该入口。
- 双注入通道：`AIKIT_FULL_NAME_LIST`（直接指定文件）/ `AIKIT_DATA_ROOT`（数据根目录）；
  外置缺失**静默回退**内联，不报错不中断。
- 实测内联 7399 → 外置合并 7401（+2 新增，注释行跳过，重复去重）。

### ⑧ CI 新增 `install-check` 作业层

- 9 steps：构建分发包 → SHA256 校验 → 解压到 `/tmp/agent-skills/doc-redact` →
  从 `/` 运行 doctor（验证任意 CWD 可用）→ JSON 存档 → **真实脱敏冒烟**
  （构造 docx → `redact_word.py` → 断言姓名/手机/身份证均已遮盖）→ 上传报告。
- 修掉 `unit`/`gate` job 手写依赖清单漏装 `tqdm` 导致的 collection error。

### 顺带修复的 3 处真实缺陷

- **`redact_image.py` 的 `tesseract_cmd` 从未生效**：原代码在模块级直接赋值
  `pytesseract.pytesseract.tesseract_cmd`，但 `pytesseract` 是函数内延迟导入 →
  `NameError` 被 `except Exception` 吞掉 → 该赋值从未执行。Windows 内网 tesseract
  不在 PATH 时 OCR 完全不可用且**无任何报错**。改为 `_detect_tesseract()`：
  探测候选路径 → 校验可执行 → 在探测函数内完成注入。
- **配置缓存语义固化**：`_load_config()` 返回**进程内共享缓存对象**，调用方就地改写会
  污染全进程。测试改用 `dict(...)` 副本，并新增 `test_load_config_returns_cache_protected` 固化。
- **`describe_policy` 调用参数**：doctor 初版误传字典导致 `list(dict)` 得键名，
  输出 `allowed_hosts=['allowed_hosts','require_private_network']`；改为位置参数。

### 验证结论

- 新增 `tests/test_install_readiness.py` **31 passed**（六大组：doctor 契约 /
  requirements / 无开发者路径 / 分发包 / 人名库外置 / SKILL.md 元数据）。
- 全量回归 **377 passed / 1 skipped / 1 xfailed / 1 xpassed**，零失败。
- 八项门禁 `python3 scripts/bench_metrics.py` **总判定: PASS**
  （recall 100% 283/283、precision 99.9%、通用语料改动 2/102（姓名类 0/102）、
  真实语料误伤 0/1200、歧义集 13/13、确定性/幂等 100%）。
- 分发包端到端验收：解压到干净目录 → 从 `/` 运行 doctor 通过 → 真实 docx 脱敏输出
  `联系人XXX，手机XXXXXXXXXXX，身份证XXXXXXXXXXXXXXXXXX`（姓名/手机/身份证均正确遮盖，
  LLM 通道正确降级为纯规则）。

## [Unreleased] - 2026-11-06（架构评审整改第三批：审计链闭环 P0-3 + CI 接入 P0-4 + 合规覆盖面扩展）

### 背景

架构评审（`docs/架构评审-2026-11-05.md`）第一、二批整改后仍遗留 4 项：
**P0-3 降级标记未进审计链**、**P0-4 无 CI 流水线**、
**预脱敏覆盖仅 5 类唯一标识**、**Agent 直处理模式端点无从验证**。
本批次按常规工程模式（改代码 + 补测试 + 验证 + 提交）全部实施。

### ① P0-3 降级标记贯通审计链

- **新增降级台账 `scripts/degradation.py`**：进程内列表统一登记「有降级但产物仍生成」的
  失真风险，三级分级（`info` / `warn` / `critical`）；登记内容**只含组件名、级别、原因与
  复核提示，不含任何文档原文**。
- **审计链三处贯通**：
  - manifest（`scripts/manifest.py`）新增 `degradations` 段（`count` + `items`）
    与 Markdown「⚠️ 降级产物」章节；
  - 批量报告（`scripts/pipeline.py`）新增 `RedactResult.degradations` 字段与
    「⚠️ 降级产物清单（需人工复核）」章节；
  - 退出码（`scripts/redact_all.py`）新增 `_exit_code_for_degradations()`。
- **登记入口**：`redact_word.py`（`.doc` 三级转换降级、人工检查项）、
  `redact_ppt.py`（未找到 LibreOffice 直接复制原文件 → `critical`）、
  `entity_detector.py`（配置要求启用 LLM 却实际不可用 → `warn`；默认关闭属正常口径，不登记）。
- **跨进程约束**：`batch_process` 用 `ProcessPoolExecutor`（spawn），台账为进程内状态，
  故在**子进程内、处理刚结束时**读取后随 `RedactResult` 回传父进程。

### ② P0-4 CI 流水线接入

- **新增 `.github/workflows/ci.yml`**，三层作业：
  - `lint`：`python -m compileall -q scripts tests` + 全仓 JSON 合法性校验；
  - `unit`：`pytest tests/ -q --ignore=tests/benchmark` → 再跑完整 `pytest tests/ -q`；
  - `gate`：`python scripts/bench_metrics.py`（**八项门禁，唯一阈值源**）+ `--json` 存档
    并以 artifact 上传。
- 触发条件：`push` / `pull_request` on `main` + `workflow_dispatch`；同分支并发取消；
  `permissions: contents: read`。
- **阈值不硬编码**：全部取自 `scripts/bench_metrics.py`（与 `quality_validator.py` 同源），
  避免两处口径漂移。
- 依赖补全：`requests` 为 `entity_detector → llm_client` 的**模块级** import，
  缺失会直接 ImportError，已补入 `pip install` 列表。

### ③ 预脱敏覆盖面扩展

- `scripts/entity_detector.py` 的 `_PREMASK_PATTERNS` 由 5 类扩展为：
  - 唯一标识：身份证 / 邮箱 / 银行卡 / 固话 / 手机（原有）
  - 准唯一标识：**银行账号与卡号**（可带空格分组）、**证件号码**（护照 / 通行证 / 社保 /
    公积金，含纯格式护照号）、**住址**（关键词前缀限定）
  - 敏感载体：**证件影像引用**（正反面 / 扫描件 / 复印件 / 照片 + 图片扩展名）
- **掩码引擎支持「命名组掩码」**：只遮蔽数值部分、保留「账号：」「地址：」等上下文标签，
  既满足最小化又不破坏 LLM 的语义理解。
- 住址采用**关键词前缀限定**（住址 / 通讯地址 / 户籍地址 …），避免误伤机构地址与正文地名；
  「邮箱地址 / 网址 / IP地址」有负向断言排除。

### ④ Agent 直处理模式端点管控

- **新增 `scripts/endpoint_check.py`**：**只读、不发任何网络请求**，复用
  `llm_egress.check_egress()`，保证「自检口径」与「实际守卫口径」永不漂移；
  退出码 `0` 全部合规 / `2` 存在不合规端点 / `3` 参数或配置错误；支持 `--json` 输出
  供内网合规扫描与流水线调用。
- `SKILL.md` 第五节-A 新增 **Step 0 · LLM 端点合规自检（内网部署必做）**。

### 顺带修复的两处真实缺陷（实测发现）

1. **`.doc` 路径 TypeError 崩溃**：`redact_doc_to_docx()` 把 `doc_converter`（str）、
   `degraded_level`、`degraded_note` 直接塞进 counts 字典，`redact_word()` 随后
   `sum(counts.values())` 抛 `TypeError: unsupported operand type(s) for +: 'int' and 'str'`。
   修复：统计字典只保留 int 值（`{k: v for k, v in raw.items() if isinstance(v, int)}`），
   元数据改由降级台账承载。
2. **失败被降级掩盖**：`.doc` 转换全链失败属**失败**（R-④ 契约：拒绝生成输出文件），
   但失败路径同样登记了 `manual_check` 降级事件，导致退出码被判为 2（降级）而非 1（失败）。
   修复：新增 `_LAST_FILE_FAILED` 标志，**失败优先于降级**；批量场景另增
   `_ALL_DEGRADATIONS` 累计列表，避免退出码只反映最后一个文件。

### 文档同步

- `docs/架构评审-2026-11-05.md`：新增 §五之四「修复记录（第三批）」，含四项整改明细、
  两处顺带修复的缺陷分析、验证结果；§一 P0-3 / P0-4 标记已闭环；§五之三遗留项更新。
- `docs/技术架构文档.md`：§6.3 预脱敏覆盖范围改写、新增 §6.3.1「Agent 直处理模式的端点
  合规自检」；§八 新增 §8.4「降级台账与审计链」与 §8.5「CI 门禁」。
- `README.md`：新增「退出码与降级产物」「CI 门禁」两节，补 Agent 端点自检用法与项目结构。
- `SKILL.md`：第五节-A 新增 Step 0 端点自检；Step 2A 掩码范围更新为扩展后的分类表。

### 验证

- 新增 `tests/test_degradation_audit.py`：**31 项全 PASS**（台账登记/清空/分级/摘要、
  manifest 序列化与 Markdown 章节、批量报告降级章节、退出码 0/1/2 语义、
  `.doc` counts 与元数据分离、预脱敏新类别/等长/偏移/上下文保留、端点自检四类判定）。
- 全量回归：**346 passed / 1 skipped / 1 xfailed / 1 xpassed**，零失败（272s；
  较上一批 310 增 36 项）。
- 门禁八项 `bench_metrics.py`：**全 PASS**（recall 283/283、precision 99.9%、
  真实语料误伤 0/1200、歧义集 13/13、确定性/幂等 100%）。
- CI workflow YAML 经 `yaml.safe_load` 解析通过，三个 job 结构正确。
- **未改动任何脱敏规则**，金标与真实语料基线零劣化。

### 说明

- 沙箱环境下 pytest 内置 `tmp_path` fixture 不可用（basetemp 创建报 `EEXIST`），
  致 `test_pipeline_status_consistency` / `test_full_name_list_perf` 共 12 项 ERROR；
  指定 `--basetemp` 后全绿；**改动前基线同样如此**，与本批次无关，CI 全新容器不受影响。

## [Unreleased] - 2026-11-06（架构评审整改第二批：LLM 层合规收口 P0-1 + 中间产物受控 P1-2）

### 背景

银行系统建设架构师视角评审后，对「LLM 层在文档未脱敏前发原文」的合规风险作出定性：
本项目是 **Agent 技能包**，LLM 调用能力由 Agent 侧承载，agent 与 LLM 均部署于企业内网，
故该风险的性质由「数据外泄」降级为「**端点管控 + 最小化 + 审计留痕**」。
但代码层存在两处与该定性不符：脚本侧留有指向公网的直连通道、且送 LLM 的原文未做预脱敏。
本批次即按此口径整改。

### 变更

- **P0-1 LLM 出网端点收口（新增 `scripts/llm_egress.py`）**：
  - **`base_url` 不再有公网默认值**：`llm_client.py` 原默认 `https://api.minimaxi.com/v1`、
    `redact_llm.py` 原硬编码 `https://api.openai.com`，现均改为**必填**，缺省即不可用。
  - **新增出网守卫 `check_egress()`**：端点须命中 `llm.allowed_hosts` 白名单，
    或为内网地址（私网 IP / localhost / `.local` / `.internal` / `.lan` / `.corp` 等）；
    二者皆不满足即**拒绝**，调用方降级纯规则检测。拒绝原因只回显端点与规则名，
    **不回显任何文档原文**。
  - **默认关闭**：`config.json` 新增 `llm` 段，`enabled: false`。此前虽因缺 `api_key`
    侥幸不出网，但属「靠配置缺省安全」；现改为「靠设计安全」。
  - `LLMClient.available` 统一判定（enabled + 端点合规 + 有密钥）；
    `chat()` 在守卫未通过时**直接短路**，不发任何请求（回归用例以 monkeypatch
    拦截 `requests.post` 验证零调用）；`entity_detector` / `quality_validator` /
    `r4_name_scoring` 的降级判定同步改用 `available`。
- **P0-2 送 LLM 前最小化预脱敏（`entity_detector.pre_redact_for_llm`）**：
  - 送 LLM 前先对**个人唯一标识**（身份证 / 银行卡 / 手机 / 固话 / 邮箱）做**等长掩码**
    （全角 `Ｘ`），LLM 只收到完成任务所必需的上下文。
  - **等长是硬约束**：LLM 返回的 `start/end` 为字符偏移，长度变化会使偏移失效、
    实体无法回写原文。等长掩码保证偏移语义完全不变（实测「张三」偏移仍为 3/5）。
  - **银行名 / 日期 / 金额 / 地址不遮蔽**：它们是 LLM 判「角色词+姓名」所需的上下文，
    且由规则层确定性脱敏，不构成自然人唯一标识；遮蔽会显著削弱人名识别准确率。
  - LLM 对掩码段的误识别结果予以丢弃（其文本在原文中不存在）。
  - 新增 CLI 工具 `scripts/llm_premask.py`，供 **SKILL.md 第五节-A（Agent 直处理模式）**
    在送 LLM 前执行同一套掩码，保证脚本侧与 Agent 侧口径一致。
- **P1-2 敏感中间产物受控（新增 `scripts/workdir.py`）**：
  - 灰区评审清单、裁决回灌文件、`.doc`/`.ppt` 转换中间产物原先散落系统临时目录，
    现统一落 `<基准目录>/.redact_work/`，目录权限 **0700**、文件权限 **0600**。
  - 裁决回灌文件在任务结束后清理（`main()` 以 `finally` 保证异常路径亦清理）；
    灰区评审清单属「人工评审交付物」，保留在受控目录由评审方处置。
  - 裁决记录增记 `fingerprint`（sha256(原文)[:12]），供审计以**不可逆**方式关联。

### 文档同步

- `docs/架构评审-2026-11-05.md`：新增 §五之三「修复记录（第二批）：LLM 层合规收口」，
  含定性依据、三项缺口证据、整改明细、验证结果与本批次未覆盖的遗留；
  §五第二批清单中 P1-2 标记为已完成。
- `docs/技术架构文档.md`：§六「LLM 集成方案」改写为「6.1 部署形态与模型接入 /
  6.2 内网推理网关配置 / 6.3 送 LLM 前的最小化预脱敏 / 6.4 LLM 使用策略」，
  移除 MiniMax/OpenAI/智谱公网端点示例，改为内网推理网关 + `allowed_hosts` +
  `pre_redact_before_llm`，并补出网守卫判定顺序与预脱敏覆盖边界。
- `README.md`：配置文件示例的 `llm` 段改为内网网关形态，补出网守卫与合规三点提示。

### 审计留痕

- `manifest` 新增 `llm_audit` 段：LLM 是否启用、送出字符数、是否预脱敏、
  遮蔽字符数与段数、出网策略指纹——**只记状态与计数，不含任何原文**。
- 运行时状态经 `llm_egress.record_runtime()` / `get_runtime()` 传递，
  随 `manifest.json` 归档，满足内网投产的合规留痕要求。

### 验证

- 新增 `tests/test_llm_egress_guard.py`：**31 项全 PASS**（公网端点拦截、内网与白名单放行、
  白名单精确匹配防误放行、默认关闭、违规端点 `available=False`、`chat()` 零网络调用、
  检测器降级、预脱敏遮蔽范围/等长/上下文保留/统计不含原文、manifest 审计字段序列化、
  工作目录与文件权限、指纹不可逆与稳定、清理函数）。
- 全量回归：**310 passed / 1 skipped / 1 xfailed / 1 xpassed**，零失败（261s）。
- 门禁八项 `bench_metrics.py`：**全 PASS**（recall 283/283、precision 99.9%、
  真实语料误伤 0/1200、歧义集 13/13、确定性/幂等 100%）。
- 端到端实测：默认配置下 LLM 层**零外发**（日志「LLM 不可用（出网守卫/开关/密钥未通过）」），
  输出文档不含身份证/手机原文；启用内网端点时 `llm_audit` 字段完整填充。
- **未改动任何脱敏规则**，金标与真实语料基线零劣化。

### 说明

- 沙箱环境下 pytest 内置 `tmp_path` fixture 不可用（basetemp 创建报 `EEXIST`），
  致 `test_pipeline_status_consistency` / `test_full_name_list_perf` 共 12 项 ERROR；
  **改动前基线同样如此**，与本批次无关。

## [Unreleased] - 2026-11-06（架构评审整改第一批：P0-1 状态值统一 + P0-2 输出目录兜底）

### 变更

- **P0-1 批量主链路状态值不一致 → 审计报表统计归零（已修复）**：
  - **根因**：`process_single_file()` 产出终态 `"complete"`，而**全部消费方**
    （断点续传 `mark_done`/`mark_failed`、进度条计数、Markdown 报告三分类与敏感项总数、
    CLI 摘要）一律判定 `"success"`。后果：批量报告输出「处理 1 / 成功 0 / 失败 0 / 跳过 0」，
    **审计台账三项恒零**；断点续传 `mark_done` 永不触发，`--resume` 形同虚设。
  - **修复口径**：终态成功统一取 `"complete"`（与 `redaction_engine.RedactionStatus.COMPLETE`
    及 `RedactResult` 既有注释一致，不引入第二套词汇）；新增终态常量与判定函数
    `is_success_status()` / `is_failed_status()` / `is_skipped_status()`，消费方一律经判定函数
    判定，**不再散落字符串字面量比较**；`"success"` 作为**历史别名**保留兼容，外部调用方
    构造 `RedactResult(status="success")` 仍按成功处理。
  - **台账完整性补强**：此前被静默丢弃的文件（类型不支持 / 不在 `--types` 范围 /
    断点续传已完成）各占一条记录（分别为 `failed` / `skipped`），保证恒等式
    **处理文件数 == 成功 + 失败 + 跳过** 成立。
- **P0-2 批量处理不创建输出目录 → 首次运行必然全量失败（已修复）**：
  `batch_process()` 入口处 `Path(output_dir).mkdir(parents=True, exist_ok=True)` 兜底。
  CLI 层 `main()` 原本已建目录，缺口仅在 API 层调用。

### 验证

- 新增 `tests/test_pipeline_status_consistency.py`：**15 项全 PASS**（覆盖状态常量、
  判定函数、产出方终态、报告三分类、断点续传 mark_done、输出目录兜底、台账完整性）。
- 全量回归：**291 passed / 1 skipped / 1 xfailed / 1 xpassed**，零失败（283s）。
- 门禁八项 `bench_metrics.py`：**全 PASS**（recall 283/283、precision 99.9%、
  真实语料误伤 0/1200、确定性/幂等 100%）。
- CLI 端到端：报告「处理文件数 1 / 成功 1 / 失败 0 / 跳过 0」，摘要 `✅1 ❌0 ⏭️0`，退出码 0。
- **未改动任何脱敏规则**，金标与真实语料基线零劣化。

### 归档

整改记录见 `docs/架构评审-2026-11-05.md` §五之二「修复记录」。
**P0-3（降级标记未进审计链）、P0-4（无 CI 流水线）仍待整改。**

## [Unreleased] - 2026-11-04（#55 通用人名词典层 + #56 D16 长名层优先）

### 变更

- **#56 D16 二字名层截断三字姓名（已关闭）**：
  - **根因**：D16 双层构造中 2 字名层**先于** 3 字名层执行，
    导致库内三字姓名被 2 字层先吃掉前两字（「韩韦盘渠」→「韩XXX」类残缺输出）。
  - **修复**：改为**长名层优先**（两层各自保留原边界语义 —— 2 字层左边界 `(?<![a-zA-Z0-9])`、
    3 字及以上层左边界 `(?<![一-鿿])`），提交 `0ff2cba`。
  - 回评评论已发布，issue 已关闭；10 项回归守卫全 PASS。

- **#55 通用人名词典层（已关闭）** —— 引入**独立于 D16 的精确匹配人名词典层**，
  补齐「孤立 + 无上下文锚点 + 库外」的短名覆盖缺口。
  - **根因定性**：D16 全名库（7398 条）是**本项目语料内出现过的姓名**而非通用人名词典，
    实测抽查 86 个高频中文人名 **66 个（77%）不在库** —— 这是**词典覆盖缺口**，
    任何形态粗筛（笛卡尔积）方案都会重新引入 #49 的误伤放大器，故改走**精确词表**路线。
  - **数据源与许可**：**Chinese-Names-Corpus（120W）**，**Apache License 2.0**
    （明确可再分发），许可全文随词表入库 `scripts/data/LICENSE-Chinese-Names-Corpus.txt`。
    ❌ **明文禁止**用 jieba `nr` 词性直接入层（实测 102 语料误标 11 条、1200 语料含 `nr` 28 条）。
  - **准入漏斗**：形态（仅 2/3 字全汉字）→ 姓氏位限 D16 实证姓氏集（392 字）→
    名字位限 D16 实证字频（T2 尾字 ≥10；T3 两字均 ≥30）→ T3 追加「尾 2 字 ∈ T2 ∪ D16」证据 →
    去 D16/豁免表/保护表/业务词/占位名 → 双语料「独立成词片段」剔除。
    终态 **117201 条**（T2 66162 + T3 51039），与 D16 交集 **0**、与各保护表交集 **0**。
  - **匹配语义**（issue 约束②③）：窗口扫描 + **右边界非汉字** + **姓氏位防截断**
    （左邻为姓氏字则放弃，防 #56 同类残缺输出）+ 长度互斥（3 字优先）+ 复用既有守卫链。
    实测**无需语料特异裁剪**：宽松匹配在 1200 语料产生的 2 条新增命中（`关方`/`向真`）
    均被既有守卫链自然拦截（`关方` 四重、`向真` 由 boundary_split）。
  - **性能**：哈希查表 + 逐位扫描（alternation 正则实测 6.91s 不可行）；
    并为 G4 整词守卫引入**必要条件剪枝**（豁免蕴含「命中片段是某保护词的子串」），
    14.7 万个区间与未剪枝参考实现逐一比对**零差异**，总耗时 2.12s → **1.20s**
    （**低于词典层上线前 1.58s 基线**）。
  - **验收**：通用语料改动 **2/102**（姓名类 **0/102**）、真实业务语料误伤 **0/1200**、
    真名金标召回 **283/283 零劣化**、13 条孤立样本召回 **8/13 → 12/13**
    （新增张明/李雷/樊霖/韩韦盘渠；仍缺王小红——不在词表覆盖内）、
    `scripts/bench_metrics.py` **八项门禁全 PASS**。
  - **回归守卫**：新增 `tests/test_issue55_common_name_dict.py`（**24 项**全 PASS）；
    既有 3 处测试因口径变更更新（含 1 处 xfail 移除转正向断言）；
    全量回归 **269 passed / 1 skipped / 1 xfailed / 1 xpassed**，零失败，
    回归时长 360s → **253s**。
  - 归档见 `docs/Issue-055-通用人名词典层方案.md`。

## [Unreleased] - 2026-11-03（#50 回评关闭 + 遗留转正式追踪）

### 变更

- **上游 Issue #50 已关闭**（`closed_at = 2026-11-03T13:47:01Z`）：回评评论
  《§4.8 退出门槛已达成，规则A 退出主链路（2026-11-03 复核）》已发布（第 7 条评论）；
  提交 `b3aa5c6` 已推送 `origin/main`。
  **全库开放 issue 归零**（54 个历史 issue 全部 closed，开放 issue 0 项、开放 PR 0 项）。
- **收尾遗留转正式 issue 追踪**：
  - **#55 通用人名词典层** —— 词典层（非规则层），补齐「孤立 + 库外」短名缺口。
    根因：D16 全名库（7398 条）是**本项目语料内出现过的姓名**而非通用人名词典，
    抽查 86 个高频中文人名 **66 个（77%）不在库**。约束：独立成层、精确匹配（无笛卡尔积）、
    右边界非汉字、入库前过 102/1200 双语料零误伤校验。
  - **#56 D16 二字名层截断三字姓名** —— 「韩韦盘渠」→「韩XXX」，属 D16 2 字名层既有截断行为，
    与规则A 退出无因果关系。
- 门禁复跑（2026-11-03，`scripts/bench_metrics.py`）：**八项全 PASS**
  （recall 283/283、precision 99.9%、通用语料改动 2/102 且姓名类 0/102、
  真实语料误伤 0/1200、歧义 13/13、确定性/幂等 100%）；
  `tests/test_nc_name_region.py` 15 passed + 1 xfailed。

## [Unreleased] - 2026-11-02（#50 规则A 退出主链路 · §4.8 门槛达成）

### 变更（规则A 退出主链路）

**Issue #50 §4.8**：「只有当 N-C 区域 + D16 + L2 同构 的召回 ≥ 12/12，
且 102 条通用语料误伤 ≤ 5% 时，才允许把规则A 从主链路移除」——**两条件均已达成**。

规则A 家族按**证据强度**拆为两半（而非整体保留 / 整体退出）：

| 通道 | 判据 | 102 通用语料误伤 | 1200 真实语料误伤 | 处置 |
|---|---|---|---|---|
| **R2** 低危姓 + 名字位字频闸门 | 单姓 × 名字池笛卡尔积 | 8 | 34 | ❌ 退出主链路 |
| **R3** 高危姓 + 名字位字频闸门 | 单姓 × 名字池笛卡尔积 | 2 | 9 | ❌ 退出主链路 |
| **S1b 复姓精确层** | 47 复姓闭集 × 全池名字位 | 0 | 0 | ✅ 拆出保留 |
| **R3b 高危姓 + 单字名 + 职务后缀** | 右边界 lookahead | 0 | 0 | ✅ 拆出保留 |

- **配置**：`scripts/config.json` → `rule_a_enabled: false`、`compound_surname_enabled: true`
- **规则层**（`scripts/common_rules.py`）：新增 `_is_rule_a_enabled()` / `_is_compound_surname_enabled()`；
  `graded` 分支重构，R3b 移入独立 `elif` 常驻生效；新增 `_apply_nc_region_name_pass()`
  （N-C 区域内逐项判定回写 `XXX`，**调用点须前置于姓名规则组**）
- **N-C 层**（`scripts/name_region_detector.py`）：新增 `region_name_spans()`；
  新增 **ASCII 角标容错**（`_ANGLE_MARK_RE`），修复 PPT 排班表「领导：叶庄戚A/廖商滕B」
  形态的名单链断裂 → 该 2 处真实金标漏脱消除

### 修复

- **PPT「A/B 角标」名单链断裂**（`scripts/name_region_detector.py::_is_separator_gap`）：
  姓名右侧的 ASCII 角标字母（如「叶庄戚**A**/廖商滕**B**」）落在两个候选的间隔里，
  被判为非分隔符 → 名单链断裂 → 名单整段漏脱。修复后真名金标召回 **281/283 → 283/283**。

### 验收

| 指标 | 实测 |
|---|---|
| 真名金标保留率 | **283/283 = 100.0%** |
| 通用语料改动 | **2/102**（姓名类 **0/102**、非姓名类 2/102） |
| 真实语料误伤 | **0/1200** |
| 歧义集正确率 | **13/13 = 100%** |
| 确定性 / 幂等性 | **100% / 100%** |
| `scripts/bench_metrics.py` 门禁 | **8 项全 PASS** |
| 真实文档端到端（6 份 / 283 金标，规则A 开 vs 关） | **0 漏脱 vs 0 漏脱** → 规则A 对真实产物净召回贡献为 **0** |
| 全量回归 | **238 passed**（3 ERROR 为 pytest 临时目录 `FileExistsError` 环境问题，单独跑该文件 11 passed） |

### 口径变更（显式接受的已知边界）

- 「**孤立 + 无上下文锚点 + 不在 D16 精确库**」的 2 字名（如「王明」）不再被主链路全局脱敏；
  带上下文（`联系人：` / `组长：` / 名单段 / 职务后缀）时仍被覆盖，真实文档金标漏脱为 **0**。
  根因：D16 全名库是**本项目语料内出现过的姓名**而非通用人名词典
  （抽查 86 个高频中文人名，**66 个（77%）不在库**）——属**词典覆盖缺口**，
  不应用形态粗筛去补。后续立项建议：**通用人名词典层**（词典层非规则层）。
- 收紧版笛卡尔积替代方案（40 高频姓 × 名字位热字，630 组参数扫描）**实测否决**：
  虽在 102/1200 语料上达标，但误伤靠 `common_word_guards` / `standalone_exempt_words`
  词表兜底而非判据本身，「高效/高度/陈述/章程」类词在现有语料中几乎不存在，
  放行即在未见文本放大误伤。
- `tests/test_r15_zhaohui.py` H4-2 用例姓名探针由「王明」改为 D16 库内 3 字名「刘蒋」
  （与该用例注释原意「用3字姓名」一致，测试目的不变）；
  已知边界以 `xfail(strict=False)` 固化于 `tests/test_nc_name_region.py`
  （转 XPASS 即解除边界）。

## [Unreleased] - 2026-11-02（关闭评审：8 项待评审 issue 逐项核验 → 关闭 7 项，#50 保留开放）

### 修复（关闭评审前序基线复核：3 个历史遗留真实缺陷）

关闭评审必须建立在可信门禁之上，故本轮先做全量回归基线复核，定位并修复 **3 个真实生产缺陷**
（均为基线提交同样存在的历史遗留，非本轮引入）：

- **`_high_alt` 未绑定崩溃（`scripts/common_rules.py`）**：graded 姓名规则模式下，若 `_high_surnames`
  为空（未配置 `high_risk_surnames`，或闸门过滤后无交集），`_high_alt` 从未被赋值，而 R3b 通道在
  `if` 之外无条件引用它 → 抛 `UnboundLocalError`，**整条规则链崩溃、整链路零输出**。
  修复：`_high_alt` 兜底赋值 + R3b 通道加 `if _high_surnames:` 守卫（否则空姓氏组会退化为
  「任意单字 + 职务后缀」，造成大面积误伤）。
- **`reset_patterns()` 缓存重置不完整（`scripts/common_rules.py`）**：原实现只清 `_PATTERNS`，
  而十余个**配置派生缓存**（`_BIZ_GUARD_WORDS`、`_COMMON_WORD_GUARDS`、`_FULL_NAME_SET_CACHE`、
  `_NAME_POOL_CACHE`、`_TITLE_*`、`_STANDALONE_*`、`_SAFE_CUT_WORDS`、`_NAME_CHAR_FREQ_CACHE` 等）
  在配置切换后仍保留旧值 → 「切到假配置再切回真配置」后，真配置的保护词再也加载不到，业务词被整段误伤。
  修复：统一清空全部配置派生缓存，配置切换真正生效。
- **`AIKIT_CONFIG_PATH` 环境变量泄漏（`scripts/test_common_rules.py`）**：`_fake_config()` 通过环境变量
  指向临时配置，而 `_cleanup_config()` **从未被调用**（定义 1 处 / 调用 0 处）→ 环境变量永久泄漏到后续测试文件，
  使其读到残缺的假配置并大面积失败（该文件单独跑全绿、与 `tests/` 合跑全崩）。
  修复：新增 autouse fixture 统一复原环境变量、清理临时配置、并走公共重置入口 `reset_patterns()`。

**验收**：全量回归 **237 → 318 passed**。

### 变更（关闭评审结论）

对 8 项「待评审」issue 逐项核验预先声明的关闭口径，并发布回评评论：

| Issue | 关闭口径 | 实测 | 结论 |
|---|---|---|---|
| #49 | 姓名类误伤 ≤5%（分母恒 102） | **0/102（0%）** | ✅ 关闭 |
| #48 | 差异归因完成 + 缺陷已修 + 剩余差异已归类 | 三项全达成 | ✅ 关闭 |
| #51 | 真实语料零误伤 + 金标零劣化 + §4.1 收口 | **0/1200**、**283/283** | ✅ 关闭 |
| #52 | §四 8 条用例 + 真实语料 + 歧义 | **8/8**、**0/1200**、**13/13** | ✅ 关闭 |
| #53 | §3.1~§3.4 全量落地 + 歧义 + 通道互斥 | 全达成、**13/13** | ✅ 关闭 |
| #54 | D1 四项补齐 + 指标口径统一 + CI 门禁 | 全达成、门禁 **7 项全 PASS** | ✅ 关闭 |
| #33 | 三级备用转换链 + 守卫 + 安全断言 | 全达成（含「全链失败不得生成输出文件」） | ✅ 关闭 |
| #50 | §4.8：召回 ≥12/13 **且** 误伤 ≤5% | 召回 **7/13**（移除规则A 后可达召回）、误伤 **2/102 全类别 / 0/102 姓名类** | ❌ **不关闭** |

- **关闭 7 项**：`#33 #48 #49 #51 #52 #53 #54`（均已发布回评评论并置为 closed）。
- **#50 保持开放**：§4.8 两条件为「且」关系且**均未满足** → 规则A **必须继续保留主链路兜底位**，
  不得退出；回评评论已发布说明依据。
- 归档文档：`docs/关闭评审-2026-11-02.md`；`docs/贡献档案.md` 状态与统计已同步更新。

### 复核（关闭评审后二次核查：是否存在未关闭事项）

关闭评审发布后再次全量核查上游 issue、工作区任务清单与门禁：

- **上游 issue**：53 项中 52 项已关闭，**仅 #50 仍 OPEN**（§4.8 召回门槛未达成，规则A 保留兜底位）；无开放 PR；8 条回评评论均已发布。
- **任务清单**：84 项全部勾销完成（关闭评审时残留的 24 项 pending/in_progress 经逐条核验**均已实质完成**，仅状态未回填）。
- **文档与实现不一致 5 处，一并更正**：
  - #49 方案文档 **M2**「待实施」→「✅ 已落地」（实际键名 `name_rule_mode`，默认 `graded`；规则A 已分档为 R2/R3 + 双字频闸门）；
  - **M3**「待实施」→「⏸ 有意不启用」（R4 定位为区域内 L3 仲裁器，#50 门槛未达成故不接管主链路）；
  - **M6**「待实施」→「✅ 已落地」（银行/机构链规则均在姓名规则组之前的 pre 组，pre 36 条含 4 条银行/机构链规则、姓名组 14 条）；
  - **M7 / M8** 补注「仍未实施（可选项，非阻塞项）」；
  - 赵辉清单 **A.3 锚点** 更正：E4/E5 实际实现于 `scripts/redact_word.py`（`_wmf_text_spans` / `_emf_text_spans` / `_redact_record_split_words` / `_redact_emf_buffer`），`scripts/redact_emf.py` / `redact_wmf.py` 从未存在。
- **门禁复跑**：金标召回 283/283、姓名类误伤 0/102、真实语料 0/1200、歧义 13/13、精确率 99.9% / 确定性 100% / 幂等 100%；`bench_metrics.py` 8 项门禁全 PASS；全量回归 `tests/` 235 passed（3 项 ERROR 为 pytest 临时目录被沙箱代理拦截，非代码缺陷）+ `scripts/test_common_rules.py` 83 passed。
- **环境遗留**：`.git/*.lock` 6 个残留锁文件已清理，`git add`/`git fetch` 恢复可用；fetch 后本地 `main` 已与远端 `9cbce45` 对齐（原本地提交链留存于备份分支 `backup-local-20261102`）。
- **复核后仍未关闭**：#50 规则A 退出（需格式适配层单元格级判定）、#49 P2/P3 与分母口径待社区确认、#49 残余 A 类 12 条漏脱金标（建议按结构层立项）、M7/M8 配置化开关、`pytest_tmp` 与沙箱探针残留清理（需用户批准）。

## [Unreleased] - 2026-11-02（#52 职务与称谓式人名识别通道 + #51 §4.1 词边界收口 + #54 D1 裁决闭环标准化）

### 修复（#49 第三轮复评：逐条处置口径落地 + 分母口径定稿）

**背景**：#49 第三轮复评时通用语料仍有 8 条被改动（叶子/白天/白天鹅/端木郦别游麦皮/江苏卫视/欧元/宁波银行/甘肃银行），
且「误伤率分母是否剔除非姓名类条目」这一口径一直未定稿，导致每轮口径漂移。
本轮按复评裁决逐条处置，并把口径固化为**可对表的双指标**。

- **逐条处置口径（已落地）**：
  - 「叶子」「白天」「白天鹅」「欧元」「江苏卫视」→ **不做姓名脱敏**
    （「白天」「白天鹅」「欧元」「江苏卫视」入 `common_word_guards` 整词保护表）；
  - 「端木郦别游麦皮」→ **作为姓名必须脱敏**：进 D16 全名库（`full_name_list`）走精确全名层，
    整体脱敏为 `XXX`（不再残留尾字「涵」）；
  - 「宁波银行」「甘肃银行」→ 维持 `XX银行`（#53 机构名整体保护的**设计意图**，非姓名误伤）。
- **新增「通用词豁免表」`standalone_exempt_words`（真名优先语义）**：
  「叶子」不能直接进整词保护表——那会让「端木郦别游麦皮」一并被放过。故新增
  `_is_protected_by_standalone_exempt()`：**命中片段与豁免词区间相交、且该豁免词区间
  不被任何已知全名覆盖**时豁免。效果：
  「叶子」/「采购的叶子」/「小叶子」「老叶子」→ 豁免；「端木郦别游麦皮」→ 真名优先 → 脱敏。
  该守卫同时接入 **#52 职务/称谓通道**三形态（昵称形态「小叶」不再被切错）。
- **分母口径定稿（`scripts/bench_metrics.py`）**：
  - **分母恒为 102 条通用语料**，绝不因结果删样本（否则可通过删样本自证达标）；
  - **分子按类别拆分**并同时披露：
    `biz_misfire_name_class`（姓名类误伤，**#49 关闭口径**，门槛 ≤5 条即 ≤5%）、
    `biz_misfire_other_class`（非姓名类 = 机构名保护的设计意图，单列披露）、
    `biz_misfire`（全部类别）。
  - CI 门禁（`tests/benchmark/test_benchmark_gate.py`）与 `quality_validator --json` 同源共用。
- **语料修正留痕**：「端木郦别游麦皮」原被错放在负样本集（通用语料），经裁决确认为姓名后
  迁入 `TRUE_NAME_SAMPLES`，原位以同族通用词「叶子菜」补齐，**负样本分母恒为 102**。
- **验收**：新增 `tests/test_issue49_misfire_verdicts.py`（16 项）；
  **姓名类误伤 0/102（0%）**、全部改动 3/102（2.9%）、真实语料 0/1200、
  金标 283/283、歧义 13/13、确定性/幂等 100%；全量回归 **237 passed**。

### 改进（#52 职务/称谓形态识别通道：职务后缀 + 昵称 + 单字姓锚点）

**背景**：#52 原始诉求中「职务/称谓形态（刘主任/王总/小李/李工）与昵称前缀」长期未实现；
但这类形态**不能**全局粗筛——否则「总工/施工/分段/项总」等**姓 + 后缀业务词**会成片误伤
（#49 P0 核心教训）。本轮按 #52 §3.4 做成**区域化通道**。

- **三形态通道**（`scripts/common_rules.py` → `_apply_title_name_pass()`）：
  ① 姓 + 职务后缀（刘主任/王总/陈总/李工/张经理）② 昵称（小李/老李）
  ③ 单字姓 + 动词边界（会议由刘主持）。主链接于 `_apply_address_pass` 之后、`name_patterns` 之前。
- **区域化口径（§3.4）**：称谓形态只在角色锚点附近生效——左锚点（组织锚点字
  部/组/处/室/科/队/班/所/司/厂/园/院/行 + 请求动词 请/派/由/让/交/经/据/和/与/及/同）
  + 右锚点（职责动词 near 紧邻 / far 窗口 ≤6）。
- **保护词包含语义（§3.1 关键约束）**：`EXCLUDED_COMMON_WORDS` 与 `common_word_guards`
  **仅在「保护词 ⊇ 命中片段」时豁免**（span ⊆ phrase），**禁止反向豁免**
  （否则「主任」∈ EXCLUDED 会连带放过「刘主任」）；`config.json` 新增
  `title_suffix_names.skip_phrases` 走双向包含豁免，覆盖「支行长/副行长/总行长/分行长/
  施工/完工/加工/工休」等姓 + 后缀业务词。
- **D16 实证姓约束**：昵称/单字姓通道改用 `full_name_list`（7398 条）**首字集合（393 字）**
  而非姓氏池（415 字），从源头排除「老经」这类伪姓氏。
- **配置化**：`scripts/config.json` 新增 `title_suffix_names` 段（后缀表 / 昵称前缀 /
  组织锚点字集 / 左右锚点词 / 职责动词 near·far / 禁配后继字 / 修饰字 / 单字姓排除字 /
  skip_phrases），锚点词表扩充无需改代码。
- **验收**：`tests/test_issue52_title_name.py` **12 项**全通过（§四 8 条上游验收用例 +
  #51 §4.1 用例 + 业务词零误伤隔离断言 + 独立职务词保护 + 计数断言）；
  `tests/benchmark/ambig_cases.json` 新增 8 条（现共 13 条，准确率 13/13）；
  真实业务语料误伤 **0/1200**，通用语料误伤维持 **8/102**（未扩大），真名召回 12/12。

### 改进（#51 §4.1 匹配片段双侧词边界断言 + 最小匹配单元用例）

- **双侧词边界断言**：姓名/称谓类命中片段脱敏前强制检查左右边界，
  不允许「截半名」或「跨词命中」。
- **最小匹配单元用例**：单字姓/双字名/三字名/姓 + 称谓/昵称等最小单元，
  覆盖词首·词中·词尾·标点邻接四种位置。
- **上游 5 条 §4.1 用例入库**：4 条与上游期望完全一致；1 条「重要产品全流程测试」
  按**脱敏层口径保持原文**（上游期望的「（三）…」属 Agent 呈现层编号规范化，
  非脱敏规则职责，断言按「保持原文」并注明口径）。
- **幂等性修复**：姓名恢复段新增「命中片段属更长占位符连写（XXX/XXXX）」判定，
  避免二轮把 `地XXX和XXX持` 合并为 `地XXXXXX持`；姓名通道新增
  「命中片段含 ASCII 字母则不脱敏」守卫，落实 #50 §六「姓名形态须全为汉字」。

### 改进（#54 D1 裁决闭环标准化：剩余四项缺口补齐）

- **候选带 span + 通道标签**：`detect_gray_entities()` / `export_auto_gray_decisions()`
  新增 `span{start,end}` 与 `channel`（职务称谓/昵称形态/单字姓锚点/角色槽位/姓名规则/
  地址通道/日期规则/英文名/LLM/正则兜底/未知）；新增 `classify_hit_channel()` /
  `find_entity_span()`。
- **裁决记录归档**：`scripts/manifest.py` 新增 `decisions` 段 + `add_decision(s)`，
  markdown 增「⚖️ 裁决记录」章节；`scripts/redact_all.py` 新增 `write_redaction_manifest()`，
  在 `--agent-decisions` 与 `--auto-gray` 流程后自动落盘 `_manifest.json` / `_manifest.md`。
- **高频裁决 → 规则候选**：新增 `scripts/decision_mining.py`（`--decisions/--min-freq/--out`），
  产出 `guard_candidates` / `name_candidates` / `conflicts` / `inconsistent`；
  **只产候选、不自动改配置**，杜绝自反馈震荡。
- **指标口径统一**：新增 `scripts/bench_metrics.py` 作为**唯一指标与阈值来源**；
  `scripts/quality_validator.py --json` 与 CI 门禁 `tests/benchmark/test_benchmark_gate.py`
  同源（阈值常量直接 import 自指标源），杜绝「质检口径 ≠ 门禁口径」漂移。
- **验收**：`tests/test_issue54_d1_closure.py` **11 项**全绿（含**无 LLM Key 全流程可跑**）。

### 修复（受限环境下 docx 产物丢失）

- `_repack_docx()` 的原子替换（`os.replace`）在只读挂载/安全策略拦截 unlink 的环境下
  会失败并导致**整个 docx 无产出**；现降级为「直接复制内容」，
  保证内容已打包完毕时不丢失脱敏产物。

### 验证

- 全量回归：**221 项全部通过**（1 skipped / 1 xfailed / 1 xpassed）；
  此前因本机文件删除/子进程写权限受限而失败的 14 项（pytest 临时文件清理 12 项 + `.doc` 转换链 2 项）
  在权限恢复后全部转绿，确认均为环境性、非代码回归。
- 门禁指标 7 项全 PASS：recall 283/283、precision 99.4%、通用语料误伤 8/102、
  真实语料误伤 0/1200、歧义集 13/13、确定性/幂等 100%。

### 复评（#49 / #50 上游回评已发布）

- **#49**：误伤 52/102 → **8/102（7.8%）**（姓名类 6/102=5.9%），真名召回 12/12，
  真实语料 0/1200，金标 283/283，歧义 13/13，确定性/幂等 100%；
  **≤5% 门槛两种口径均未达 → #49 暂不关闭**，P0/M9/P1 已落地，P2/P3 待评审。
- **#50 §4.8**：区域化召回 6/12（未达 12/12）且误伤 7.8%（未达 ≤5%）
  → **规则A 保留主链路兜底位，不得退出**；#50 不满足关闭条件。

### 指标（单一指标源 `scripts/bench_metrics.py` 输出）

| 指标 | 值 | 门槛 | 判定 |
|---|---|---|---|
| gold_recall | 100%（283/283） | ≥85% | ✅ |
| biz_misfire | 8/102（7.8%） | ≤12 | ✅ |
| real_biz_misfire | 0/1200 | 0 | ✅ |
| ambiguity_accuracy | 13/13 | ≥60% | ✅ |
| precision | 99.39% | ≥95% | ✅ |
| determinism / idempotency | 100% / 100% | 100% | ✅ |

## [Unreleased] - 2026-11-01（Issue #51 真实业务语料零误伤收敛，贡献者：赵辉）

### 改进（真实业务语料零误伤：从 39 处 → 0 处）

**背景**：用真实业务长文本（公司 Agent 规划文档，178 份 → 1200 条行级片段）实测规则层，
发现 **39 处**业务词误伤。其中 12 处属**设计意图**（机构脱敏 ×4、日期脱敏 ×6、
占位真名 ×2），**27 处为真误伤**。逐阶段 diff 归因（`pre_patterns` → `name_patterns` →
address → english → role → anchor → plain_list → list_continuation）后，根因归为两类：

- **(a) 整词保护表缺词**：G4 `common_word_guards` 缺编排链路/灰区/待定清单/
  关键利益相关方/最终判断/决策/依据/自行解决/监管报送/设计转型/总经理/财务/审批人/
  超期/全量/报告生成/会议纪要 等真实整词；
- **(b) 守卫未覆盖全部通道**：G4/G7 只挂在姓名主通道与 role 通道，
  **anchor / plain_list / english** 三个通道无保护；英文通道无业务术语白名单；
  PRE19 短斜杠日期无上下文守卫。

本轮落地六项能力：

- **G4 整词保护表扩充与清洗**（`config.json` → `common_word_guards`）：
  剔除**人名占位词**（`张三`/`李四`——占位名需要脱敏，不能豁免）与**跨词碎片**
  （`关键路径上里`/`何建立有效的`/`包括董事会报`/`资深银行大型` 等 12 条）；
  补入 24 条经 D16 全名库 + 评测金标**双向互斥校验**的真实整词。
- **G4-c 重叠豁免（地址通道专用）**：地址通道的命中片段是「前缀 + 行政后缀」
  构成的地理单元（`含编排链路`+`路` → `XX路`），此时保护词与命中片段**相交**
  但并不完整覆盖它，「包含」语义失效。新增 `_is_overlapped_by_common_word_guard`，
  **仅**挂载于地址通道——真名安全由「保护表与真名库双向互斥」保证（相交不可能是真名）。
- **G7 跨词边界守卫接入 anchor / plain_list 两个通道**：`_anchor_repl` 与
  `_list_name_repl` 补接 `_is_protected_by_common_word_guard` /
  `_is_boundary_split_misfire`（「负责人：李四（总经理）」「成员：业务/财务/IT」
  「报告生成、会议纪要」不再被当成姓名）。
- **G9 英文术语白名单**（`config.json` → `english_term_whitelist`，36 条）：
  `Agent`/`Skill`/`Excel`/`Schema` 等产品术语由真实语料频次挖掘（≥2 次）产出，
  并**剔除常见英文人名**（Lisa/David/Wang/Lee 等）——真名优先。
- **G10 短斜杠日期上下文守卫**（PRE19）：裸 `M/D` 有两种明确标识——
  分子==分母（`10/10` 分数）、全角括号包裹（`（1/2）` 分节编号），判为非日期保留原文；
  真实短日期（`截止9/1上报`）仍正常脱敏为 `MM/DD`。
- **D16-P 占位名层**（`config.json` → `placeholder_names`）：`张三`/`李四`/`王五`/`赵六` 等
  占位人名在组织架构图里承担**真实人名语义位**（「主任：张三（CIO）」），
  属必须脱敏的语义位；但它们不在 D16 全名库、通用姓名规则也不覆盖 → 整体漏脱。
  独立成层（**不混入 `full_name_list`**——混入会被 2 字名层优先匹配，
  把真名「张三丰」截断成「XXX丰」），且置于姓名规则组**最末**：
  通用规则先整体脱敏「张三丰」，残留裸「张三」才由本层兜底。

### 验收（真实管线口径）

| 指标 | 整改前 | 整改后 |
|---|---|---|
| 真实业务语料误伤（1200 条） | 39 处（27 处真误伤） | **0** |
| 真名金标脱敏（283 条） | 283/283 | **283/283（零劣化）** |
| 通用业务语料误伤（FALSE_POSITIVE_CORPUS） | 8/102 | **8/102（零劣化）** |
| pytest tests/ | 122 passed | **171 passed**（+49） |
| 占位名（张三/李四）脱敏 | 漏脱 | **已脱敏** |

### 新增评测资产与门禁

- `tests/benchmark/` 入库：真实业务语料（1200 条）、真名金标（283 条 / 6 文档）、
  文档集、语料重建器与基准构建器；
- `tests/benchmark/test_benchmark_gate.py` 新增 **`test_real_biz_corpus_zero_misfire`**
  门禁——真实业务语料误伤上限 **0**（机构脱敏 / 日期脱敏 / 占位真名按设计意图豁免）；
- `tests/test_issue51_real_corpus_misfire.py` 新增 **43 项**回归守卫：
  29 条业务词零误伤断言、7 条占位名脱敏、3 条更长真名不被截断、
  4 条互斥性安全前提（保护表 vs 真名库双向互斥 / 占位名不入保护表 /
  占位名不入 `full_name_list` / 英文白名单不含英文人名）+ 短斜杠日期守卫。

### 工具

- `scripts/mine_boundary_pairs.py`（新增）：G7 边界对表挖掘器
  （2988 条，与 D16 全名库 + 金标双向互斥）；
- `scripts/mine_guard_words.py`（重写候选生成口径）：早期版本用「向两侧滑窗扩 0~3 字」
  枚举候选，产出大量**跨词碎片**（`关键路径上里`/`何建立有效的`）——根本不是词。
  现改为 **jieba 分词口径**：候选必须**完全分解为长度 ≥2 的词典词**
  （`编排链路`→编排|链路 合格；`包括董事会报`→包括|董事会|报 尾部悬挂单字 不合格）；
- `scripts/keep_audit.py`（新增输出，落实 Issue #51 §4.3「保护表自动进候选（闭环）」）：
  `--corpus` 模式除误脱统计外，另输出两节——
  ① **保护词命中频次**（`common_word_guards` 实际生效情况，便于发现形同虚设的词条）；
  ② **误伤候选清单**（未登记进保护表、但误伤频次 ≥ `--min-freq`（默认 3）的原文片段），
  由 `_replaced_fragments()` 做 diff 级归因（剔除占位符痕迹），人工复核后并入保护表即可闭环。
- `scripts/redact_all.py` + `scripts/redact_word.py`（修复 Issue #21 遗留回归，
  落实 Issue #54 D1「裁决闭环标准化」）：
  - **`redact_all.py` 对 .docx/.doc 路径必然崩溃**——`8bbf6cc`（Issues #18~#24 合入）
    把 `auto_gray` 传给各 handler，却**未给 `redact_word()` 加该参数**，
    导致 `redact_all.py input.docx`（无论是否带 `--auto-gray`）抛
    `TypeError: redact_word() got an unexpected keyword argument 'auto_gray'`，
    异常被 try/except 吞掉 → **主入口对 Word 文件零产出**。本轮补齐参数签名；
  - **`--auto-gray` flag 仍是「接收但不使用」**——本轮赋予其实质语义：
    灰区实体（置信度 < 0.75）由规则引擎**自动裁决为遮盖**，并把裁决结果落盘为
    `decisions_pending.json`（含 `auto_adjudicated` 标记），用于**合规留痕**
    与后续「高频裁决沉淀为规则候选」分析；`detect_gray_entities()` 新增 `quiet`
    参数避免自动模式下打印误导性的「请交给 Agent 评审」提示；
  - 留痕**不改变脱敏结果本身**（灰区仍照常遮盖），仅产出旁证文件。

## [Unreleased] - 2026-10-31（Issue #52 N-C 补漏通道与表格姓名列接线，贡献者：赵辉）

### 文档（上游贡献规则清单归档入库）

- 把此前未入库的《上游贡献规则清单-贡献者赵辉2026-10-08.md》（D/E/F/G/H 四批共 **38 项**贡献的
  **原始实证底稿**）移入 `docs/上游贡献规则清单-赵辉-2026-10-08.md` 并入库；
- 新增**附 A「已合入状态」**：逐项核实 38 项**已全部落地**（归并为 **#35~#44** 共 10 个已关闭 issue），
  列出各批次合入提交与代码落地锚点；对 §0.1「服务器基线」、§0.2「比对结论」加注**过时提示**
  （该节描述 2026-10-01 状态，「均未出现」结论已被后续合入推翻，保留作历史底稿）；
- 标注 §三「被否掉的方案」仍为**有效负面清单**，后续同类改造应先查阅。

### 改进（N-C 补漏通道：把 #50 的判定链接到真实管线）

**背景**：#50 把 N-C 区域检测层编码落地后，格式适配层仍有四类**结构化漏脱**——
真名确实在表里，但判定链没认出来。本轮把它们逐类接通，并补上一条**规则层结构性漏脱**通道。

- **D 级补漏通道（稀有字真名）**：业务词在全文**反复出现**、姓名基本**只出现一次**——
  这条文档级分布特征正好把「首字恰是姓氏」的常用词挡在 D 级之外。
  新增 `build_nc_doc_gram` / `set_nc_doc_gram` / `clear_nc_doc_gram` 与 `_nc_tier_d`；
  闸门为「2~3 字纯中文 + 姓首 + **文档级 gram 频次 < 8** + 非业务词」。
  **保守设计**：未注入文档级上下文时 **D 级整体不启用**（无低频判据则宁漏勿误伤）。
  接线点 `redact_ppt.py`：处理 slide 前注入全量 `<a:t>` 文本统计的 gram，`finally` 中清空防跨文档污染。
  实测新增遮盖 2 处（荆田田、彭鲁摇），**均为真名、零误伤**。
- **PPT 逻辑列展开（gridSpan / hMerge）**：按 `gridSpan` 累计逻辑起始列，
  `hMerge="1"` 续接单元格**不占新列**只映射到左侧锚点列；表头一个 `gridSpan="N"` 单元格 = 一个**列组**。
  修复「物理 `<a:tc>` 下标 ≠ 表头逻辑列」造成的**整片子列真名漏脱 18 处**（赵邳暴/赵邬盖/洪晁/吴甄/胡璐/朱侯/梁虞洑/任卢季）。
- **列组池化一致率**：一致率按**列组**统计而非单列，`--` 占位符与子表头不再稀释分母。
  「捞数需求方（对接人）」列确认率 0.375 → **0.75**，落入 relaxed 档命中。
- **全员姓名列通道**：表头**无**人角色词、但取值几乎全是姓名的列（≥3 值 / ≥90% 命中 / 2~3 字 / 表头 ≤12 字 / 不命中业务词）。
  修复 slide47「业务所属」列 6 处真名泄漏（陈柯/胡璐/唐雨晨/朱侯/杨城鑫/王滑郦牵头）。
- **行标签人角色通道**：首列是人角色标签时，该行按 A/C 级强证据脱敏；
  **三重闸门**（表头有人角色词 + 首列以人角色词**尾**收尾 + 该行确有姓名证据），
  避免「总行业务实施组」等组织标签误触发。修复 slide40/48「捞数执行人」行 4 处泄漏。
- **伪表头行排除**：候选表头行若「值形态像姓名」占比 ≥50% 则不作表头——
  否则行向结构里「捞数执行人」那一整行会被当表头跳过，反而制造新漏脱。
- **业务词前缀防护（同步修复既有回归）**：A 级最长前缀若命中业务词表 → **整个 token 不作姓名**
  （防「白名单用户」→ 遮「白名」）；B 级**不做中文前缀猜测**（防「渠道拓展」→ 遮「渠道」），
  只在「整体 2~3 字姓名」或「姓名 + 非中文括注」时启用。
- **列确认率口径修正**：`_nc_confirm_ratio` 分母只计**纯中文 token**
  （`--`、`CRS中提取`、含 ASCII 串不计入），占位符不再稀释确认率到阈值以下。

### 量化结果（真实管线口径；STD 仅作行为参考，不要求逐格一致）

| 指标 | 结果 |
|---|---|
| 目标 40 个真名在产物中残留（`i48_leakchk`） | **[] 零残留** |
| STD 遮盖处真名金标 1014 处全管线泄漏（`i58_leak_full`） | **6 处，全为金标片段 artefact** |
| SRC 中 A/C 级真名在 OUT 的残留（`i59_scan_all`） | 10 个，**全为检测器自身业务词假阳** |
| N-C 层位置级泄漏（`i57_verify`） | 55 → **28**（余项为 STD 自身误遮或 artefact） |
| 端到端计数分布（`i48_e2e2`） | 与改动前**逐项一致** |
| 通用语料误伤 | 9/102（**零变化**） |
| 12 条真名召回 | 5/12（**零变化**） |
| 824 金标保留率 | 791/824 = 96.0%（**零变化**） |
| 库外真名保留率 | 208/231 = 90.0%（**零变化**） |

> 规则层四项指标**逐项零变化**是**预期结果**——本轮改动全部作用在格式适配层（表格列判定），不改规则层语义。

### 门禁

- 新增 `tests/test_issue52_nc_d_level.py` **10 项**回归守卫：D 级覆盖稀有字真名 / D 级业务词零误伤 /
  无 doc-gram 时 D 级不启用 / 半脱敏修复 / 括注型人角色表头 / PPT gridSpan 列展开 /
  PPT 全员姓名列 / PPT 行标签通道 / 组织标签守卫 / 业务词前缀防护
- `pytest tests/`：**118 passed, 1 skipped, 1 xfailed, 1 xpassed**
- 附带修复 `common_rules.py` D15 段 `_counting_sub` 二元组解包缺陷（历史缺陷 `d40fc57` 起）——
  该异常发生在 `apply_redactions_counted` 末尾，会丢弃此前全部脱敏结果，
  调用方 `try/except` 兜住后**整页/整表零脱敏**（真实泄漏）

**关联文档**：`docs/Issue-052-N-C补漏通道与表格姓名列接线.md`

## [Unreleased] - 2026-10-26（Issue #49 P1：场景分层姓名规则，贡献者：赵辉）

### 改进（P1：场景分层姓名规则）

**核心结论**：字频单维度存在**结构性天花板**——实测三档闸门（`surname≥5/尾字≥12`、`surname≥0/尾字≥12`、`surname≥0/尾字≥3`）的通用语料误伤 12 / 20 / 30、难例误伤 675 / 888 / **1817**，**不存在**同时满足零漏脱与低误伤的参数点。根因是上下文信号与字频**弱相关**——被上下文救回的真名在字频维度上与业务词完全不可分。故不能一刀切收窄，必须**按场景分层**。

- **P1-A 四层场景分层**（`scripts/common_rules.py`）
  | 层 | 场景 | 证据来源 | 匹配范围 |
  |---|---|---|---|
  | S1 | 裸姓名（无上下文） | 字频 | 严闸门：姓氏位 + 尾字热/前字温 |
  | S2 | 名单块（顿号/逗号并列） | 列表一致性 | 块内全池 |
  | S3 | 强上下文（角色锚点/冒号/介词） | 上下文 | 全池 |
  | S4 | 名单块且块内无 D16 确认真名 | 纯结构一致性 | 块内全池 |
- **P1-B 量词语义修复**：名字位长度约束从「量词落在尾字类上」（`[温]{0,2}[热]{1,3}` → 名字位可长达 5 字、尾字判定失效）改为按长度显式展开（`_build_name_pos_class`）
- **P1-C S2/D16 执行顺序修复**：S2 的证据是「块内含 D16 已确认真名」，若排在 D16 之后则信号自我销毁（`戴侯呼、杨瑜` → `XXX、杨瑜`）；修复顺序后暴露第二缺陷——占位符 `XXX`（ASCII 字母）紧贴保留的 D16 名，使 D16 右边界 `(?![a-zA-Z0-9])` 失效，**金标保留率从 88.7% 掉到 63.7%**。最终解法：**块内各项统一替换**，与 D16 层执行顺序彻底解耦
- **P1-H 块正则捕获修复（关键）**：S2/S4 的块正则原写作 `(?:{sep}(?={item}))+`——用**前瞻**表达「分隔符 + 项」。但前瞻不消耗文本，捕获组 `block` 实际只含「**第一项 + 分隔符**」，整块并未被捕获。后果是两条规则赖以成立的证据同时失效：S2「块内含 D16 确认真名」退化为「该单项是否在 D16」、S4「块内每一项都符合严格形态」退化为「该单项符合即可」。实测症状：`叶庄戚/廖商滕/张季巫/马娟` 中块只捕获到 `张季巫/`，反而是 D16 确认真名的张季巫漏脱。修正为真正捕获整块后，金标 95.0% → **96.2%**、库外 85.7% → **90.0%**，误伤零新增
- **P1-I D16 左边界按长度分层**：原左边界 `(?<![a-zA-Z0-9])` 把「ASCII/数字 + 姓名」整类拦掉，而真实文档此类形态极常见（表格里姓名紧贴系统代号/人数）：`IDATA-BDS崔谌`/`FB-APPSVR卫海啸`/`研发组11谭葛薛`/`OF-BANK赵乐品`——多条**库内确认真名**漏脱。但不能无差别放宽（会让「组黄温姜」这类紧跟汉字的库内名漏脱，实测多漏 8 个）。最终分层：**2 字名**（1990 条，短、易与常用词碰撞）保持严格边界；**3 字及以上**（5407 条）放宽为 `(?<![\u4e00-\u9fa5])`。实测金标 +2pt，**零新增误伤、零新增漏脱**
- **P1-D D16 右边界修复**：原 `(?![a-zA-Z0-9])` 把「雷姬褚4.3业务准备」这类「名字+数字」整类拦掉，119 份文档中导致 **60/824 条金标漏脱**；改为只排除 ASCII 字母、允许数字跟随（库内 15 条带字母后缀的条目如 `谢温訾` 已按长名优先整体匹配）
- **P1-E D16 库污染过滤**：新增 `_D16_NON_NAME_ENTRIES = {"姓名"}`——库中混入字段标签导致「请填写姓名」→「请填写XXX」；以显式清单过滤而非改数据文件，上游修正后可自动恢复
- **P1-F R3b 右边界通道**：高危姓 + 单字名 + 「职位/职责后缀」（`负责`/`副组长`/`牵头`…）→ 修复「樊霖负责」「樊霖副组长」型漏脱。**不能整体放宽**——实测「高危姓+单字热字名」在通用语料中命中 11 处（宁波/孔明/孟子/石家庄…），且「樊霖」在 D16 中不存在（姓+名对共现为 0）无法用名单证据区分；右边界通道实测 **0 命中**
- **P1-G 配置项**（`scripts/config.json`）：新增 `name_rule_mode`（`graded` 默认 / `strict` 回退）、`name_gate_min_freq`（12）、`name_gate_warm_freq`（3）、`name_surname_min_freq`（5）

### 量化结果（119 份真实文档 + 102 条通用语料 + 12 条真名样本；**完整生产链路**口径）

| 指标 | M9 基线 | P1 终版 |
|---|---|---|
| 通用语料误伤 | 52/102 | **9/102**（修复 43 条，零新增；9% < 10% 达标） |
| 12 条真名召回 | 7/12 | 5/12 |
| 824 条金标保留率 | 824/824 = 100% | **791/824 = 96.0%** |
| 库外真名保留率 | 231/231 = 100% | **208/231 = 90.0%** |

> 口径修正：此前记录的「M9 误伤 10/102」是**规则链口径**；完整链路下 M9 实为 **52/102**——M9 的无差别全池匹配既零漏脱，也误伤过半通用语料。P1 的实际收益是**误伤 -43 条**，代价是 33 条金标漏脱（已逐条归因，见 Issue 文档 §四.5）。

**阈值网格搜索**（45 组：sur∈{0,1,2,3,5} × hot∈{8,12,16} × warm∈{2,3,5}）：在「误伤 ≤10/102」约束下 `sur=5 / hot=12 / warm=3` 取得最优金标（95.3%）与库外覆盖（89.6%），维持现值不变。

### 门禁

- `tests/test_name_false_positive.py` 新增 **8 项**回归守卫：D16 允许数字跟随 / 名单块顿号保留且整块脱敏 / 业务词并列不误伤 / D16 字段标签不入人名层 / 默认走 graded 模式 / **块正则真正捕获整块** / **3 字及以上库内名允许 ASCII 前缀** / **2 字库内名保持严格左边界**
- `test_false_positive_corpus` 由 xfail 转为 **XPASS**（整改完成度验收信号）
- 残余误伤 9 条逐条确认：`单元`/`叶子`/`白天`/`白天鹅`/`端木郦别游麦皮`/`宁波银行`/`江苏卫视`/`甘肃银行`/`欧元`
- 残余漏脱 33 条按成因分三类归因（A 表格粘连 12 / B 高危姓+单字名 9 / C 库内名紧跟汉字 12），三个候选补充方案（R3c 放宽高危姓单字名 / 夹心证据 / 数字包围）**均已实测否决**并记录理由

---

## [Unreleased] - 2026-10-25（Issue #49）

### 修复（#49 M9：`name_pool` 标点类污染，贡献者：赵辉）

- **M9-A 数据修复**：`scripts/config.json` 的 `name_pool` 移除 `、`（顿号）与 `/`（斜杠）两个标点字符，1285 → **1283** 字；`surname_pool` / `full_name_list` 零改动
- **M9-B 载入期结构性防护**：`scripts/common_rules.py` 新增 `_is_name_pool_pollution()` / `_clean_name_pool()`，在载入期统一清洗字池（剔除 Unicode `P*`/`S*` 类别 + ASCII 非字母数字 + 正则元字符，保留汉字与占位符大写字母）；规则层 5 处消费点（`common_rules` ×3、`r4_name_scoring` ×1、`redact_iterative_compare` ×1）全部改用清洗后的池——**根治**「下次扩池再污染」
- **M9-C 名单整段吞并修复**：顿号混入字池导致规则A 把「李思远、」识别为 4 字姓名，进而吞掉后续「负责需求梳理」。修复后：`项目组成员如下：李思远、周慧敏、王根利负责需求梳理与方案设计` → `项目组成员如下：XXX、XXX、XXX负责需求梳理与方案设计`（逐项脱敏、顿号保留）
- **M9-D 附带修复（既有缺陷，非 M9 引入）**：空 `name_pool` 会让名字字符类退化为 `[]`——Python `re` 把 `]` 当作字符类首字符，字符类一路吞到下一个 `]`，撑破正则分组编号（3 组 → 1 组），`_conj_repl` 调用 `m.group(2)` 抛 `IndexError: no such group`。现统一为 `_get_name_pool_chars()` 入口（清洗 → 空则回退内置兜底池，带缓存）+ `_build_name_char_class()`（元字符 `]` `^` `-` `\` `[` 转义）。正常配置下输出**逐字节不变**

### 门禁

- `tests/test_name_false_positive.py` 新增 6 项回归守卫：数据层无污染 / 清洗器行为 / 规则层实际用池已清洗 / 名单吞并不回滚 / 空池兜底不抛 `IndexError` / 字符类元字符转义
- 66 份真实文档（md/docx/xlsx/pptx）M9 前后全量逐字符比对：差异全为误伤修复，D16 全名库残留 0、名单内真名残留 0
- 量化指标：通用语料误伤 52/102（51.0%）、真名召回 12/12 —— 与 M9 前**一致**（M9 是根因修复，非降误伤主力；降误伤待 #49 P1 分级改造）
- 全量测试 138 passed / 2 failed（既有问题，与本次无关）/ 3 errors（pytest 沙箱权限）
- 性能：清洗 0.41ms（载入期一次，带缓存）；全文脱敏 6000 字 173ms（M9 前 173ms），无退化

---

## [1.4.0] - 2026-XX-XX（Issue #17）

### 改进（R4 层：分词边界 + 上下文评分，Issue #17，AIKit 自动实施）

- **R4-A jieba 分词底座**：纯 Python 中文分词（离线零依赖），替代枚举池的两段匹配；
  `pip install jieba`；`scripts/r4_name_scoring.py` 延迟加载，不影响无依赖环境
- **R4-B 上下文评分引擎**：6 特征加权评分——姓氏命中（0.55）+ 名字常用度（0.10）
  + 周围角色词（0.20）+ 密度信号（0.15）+ 排除词冲突（-0.25）+ 数字比例（-0.10）；
  双阈值：高置信≥0.75 直接脱敏，中置信 0.50~0.75 LLM 二次确认，低置信<0.50 保留
- **R4-C 配置化三档**：`config.json` 新增 `name_mode`（enum/r4/both）与 `r4.*` 参数；
  CLI 参数 `--name-mode` 覆盖默认值；`enum` 模式保持 v1.3.10 行为不变
- **R4-D jieba 非依赖**：jieba 不可用时自动降级，不阻断正常脱敏流程
- **R4-E 非姓名词过滤**：姓氏开头 2/4 字黑名单（项目/成立/建设/开展等）跳过；
  角色关键词自身（组长/成员等）跳过；姓氏开头判定确保 role_feature 仅对强姓名候选生效

### 门禁

- `tests/test_r4_name_scoring.py` 全量通过（10 个场景：特征函数/阈值分类/基本脱敏/密度场景/计数/配置化/调试工具）

---

## [1.3.9] - 2026-09-28（待发布）

### 改进（响应 贡献者档案 #15，贡献者：赵辉）

- **R-⑳ C1 EMF/WMF 矢量图内嵌文字字节级等长脱敏**：上游 `redact_word.py` 对 `.emf/.wmf` 显式标记"人工检查"；本地方案解析记录流，UTF-16LE（EMF ExtTextOutW）与 GBK（WMF）双编码字节级等长 X 替换，城市/省份/项目代号/银行代码/年份均打掉；柳州/QRCB/农芯 8 份文档附件图标名全部转正；附页码"1/3"与两位式日期"M/D"保护断言
- **R-㉑ C2 嵌入附件（OLE Package）递归脱敏 + 等长写回**：`word/embeddings/oleObject*.bin` / `ppt/embeddings/*` → olefile 定位 `package` 流 → 按内容分派 docx/pptx/xlsx 引擎递归脱敏 → 等长写回（ZIP 注释+填充条目补齐）；柳州 6 个 + QRCB 2 个 + QRCB 章程 1 个 + 桂林 3 个内嵌附件零残留；legacy 二进制 .xls（非 zip package）声明不处理并标记人工检查
- **R-㉒ C3 银行 Logo 删除模式（delete/mosaic 双策略）**：新增 `--logo-mode=delete|mosaic`；删除模式 = 删图形元素（`<p:pic>`/`<w:drawing>`）→ 删 rels 条目 → 孤儿媒体清扫（含 `.wdp/.svg` 伴生层）；判定口径扩为文件名/母版层引用（slideLayouts/Masters/notesMasters/handoutMasters）/OCR 品牌命中/启发式四层；实证用户确认删除效果优于打码（封面/页眉不留糊块、马赛克对大色块无效）
- **R-㉓ C4 通用银行名兜底误伤防护体系**：上游裸正则 `[\u4e00-\u9fa5]{2,6}银行`（R3）存在误伤；新增泛称表 `BANK_GENERIC_KEEP`（人民银行/商业银行/各农商银行/开户银行…30+）、集合表述 `(全省|全辖|辖内|各级|各)(农商|农村商业|农信|农合)(银行|行)`、业务系统/业态词 `(微信|视频|远程|电话|手机|网上|直销|数字|智慧|云…)银行`（实证桂林"微信银行/远程视频银行"是业务系统名）、部门后缀守卫 `_DEPT_SUFFIX`、"的银行"口号守卫 `(?<!的)`（实证农芯末页"一农民致富的银行"被 OCR 误打码）、占位符自保护 `X{1,10}银行` 防二次击中
- **R-㉔ C5 银行代码缩写表**：`QRCB/JRCB/HTB/LZB/GRLB/GXLB` + `(?<![A-Za-z0-9])…(?![A-Za-z0-9])` 边界（`\b` 让 `QRCB_` 漏脱）；另需 `[A-Za-z]{2,6}银行` 正则覆盖 `LZ银行` 形态
- **R-㉕ C6 拉丁银行全称**：`_LATIN_FULL_BANK_RE`，`Bank of China` / `China Construction Bank` 等，正文与图片 OCR 判定共用
- **R-㉖ C7 项目代号脱敏**：显式词表（秦领/农芯）→ XX；数字型仅 `数字紧邻"工程/项目"` 时触发（811工程→XX工程）；严禁裸匹配——`811` 裸匹配击中日期碎片 `11/18 11/19` 与书签 `_Toc28111`；`[中文]{2,4}工程` 误伤"混沌工程"
- **R-㉗ C8 机构/网点名通用脱敏 `org_unit_pass`**：不依赖 `bank_names` 配置，按后缀泛化（分行/支行/村行/村镇银行/信用社/分理处/营业部…），`昆明分行→XX分行`；"归属列"取值收集后全文联动（实证：重空清单"归属"列 → 物品名"北流网银Usbkey"也脱）；取值剥离后缀变体
- **R-㉘ C9 表头驱动列脱敏**：表头命中 `变更人/修改人/审核人/修订人` 等 14 列 → 整列人名脱敏；支持多行表头并集、跳过纯数字表头；上游 `core.xml` 仅处理文档属性，表内修订记录列覆盖不到
- **R-㉙ C10 角色槽位姓名三件套**：前缀扩展 `成员：/组员：/XX组：`（"核心业务组：蔡元龙"形态）；常用词精确排除表；token 完整性断言 `(?![\u4e00-\u9fa5\d])`——"天阳宏业7人"不误伤；调整记录句式 `将XX、YY加入/调入/调整至(某组)` 无角色前缀也可脱
- **R-㉚ C11 图片 OCR 行分类智能打码**：`_classify_line` 行分类（角色前缀子区/纯姓名行/logo 锁定组合）替代整块遮盖；保留"组长："字样、不误伤"厂商项目经理"职务短语、流程图字段标签；logo 判定命中用纯色填充（周边众数取色）而非马赛克
- **R-㉛ C12 日期脱敏口径差异**：上游全掩码 `YYYY年MM月DD日`；本地按用户需求**仅脱年**（2026年08月08日→YYYY年08月08日，月日保留可用性更好）+ 两位年份区间处理（`25/9/1--25/10/17 → XX/09/01--XX/10/17`）；建议做成 `DATE_MODE=full|year-only` 配置项（待社区讨论）
- **R-㉜ C13 工程化配套（可选）**：等长写回/ZIP 补齐工具函数 `_zip_pad_to_exact`、`residual_audit` 残留审计 + `keep_audit` 误伤审计双脚本、`app.xml <Company>` localname 命名空间兼容

### 门禁（待实施）
- R-⑳~R-㉜ 门禁矩阵待建立；建议按 R-⓪ 格式补测试

## [1.3.8] - 2026-09-15

### 修复（响应 Issue #14，贡献者：陈黎）
- **R-⑰ name_pool 剔除「银」**：根因一——「姓氏字+银」被姓名规则判为 2 字人名
  （`高郦倪行`→`XXX行`）。剔除后 2 字场景全部转正；基线五份语料 1361 处命中
  零新增/零消失（逐字足迹为零），真实姓名回归不受影响
- **R-⑱ XX 恢复段机构后缀守卫**：根因二（Issue 未定位到的真实主犯）——尾部
  XX 恢复段把「姓氏字+XX+机构字」误并为姓名（银行白名单已正确产出
  `关于XX银行`，恢复段又将 `于XX银` 误并致 `关XXX行`）。实测波及面不止
  「银」：`和XX中心对接`→`XXX心对接`、`李XX学校`→`XXX校` 同理可复现。
  现 XX 后以机构/单位后缀（银行/支行/分行/营业部/分理处/公司/中心/学校/
  学院/大学/医院/集团/研究院）开头时跳过合并；行政后缀（镇/村/路/县等）
  不纳入，`黄XX镇→XXX` 既有修复场景保持
- **R-⑲ 「成立」加入常用词保护**：附带发现——`自示例甲银行成立`→`自XX银行XXX`
  （成(姓)+立(名池)误判），加入 EXCLUDED_COMMON_WORDS 后转正
- 对 Issue 建议①（规则前置）的评估：前提不成立——银行规则本就先于姓名规则
  执行，主犯是其后的恢复段；建议②（右边界负查域）有 R-F 回溯降级教训，不采纳

### 门禁
- 复现矩阵 16 条 + 附带发现 1 条全部转正；恢复段对照 10 条（含
  `黄XX镇→XXX` 不回归）；真实姓名回归（周麦/谭菁岩/樊霖/方宫）通过；
  基线五份语料 1361 处命中零新增/零消失；端到端落盘验证 docx/xlsx/pptx/doc
  四格式通过（含 soffice 转换 .doc 链路）

## [1.3.7] - 2026-09-14

### 修复（响应 Issue #13，贡献者：陈黎）
- **R-⑬ 文件名脱敏统一（问题一）**：抽公共 `redact_filename_stem()`（规则脱敏 +
  8 位日期戳 → YYYYMMDD），`redact_word/excel/ppt/image` 单文件 CLI 与批量入口
  `pipeline.py` 统一走同一实现——此前 CLI 默认输出名保留"示例甲银行"等敏感词，
  属元数据泄漏（正文已脱敏、文件名仍留客户名）。用户显式传 output_path 时不改写
- **R-⑭ 字符池系统性补全（问题二）**：`name_pool` 317→379、`surname_pool`
  237→414。**逐字足迹评估**：对 257 个候选字逐个在五份基线语料上度量"新增命中"，
  保留零足迹字 236 个 + 足迹为真实姓名 2 个（岩/贺）；剔除 14 个不可控字
  （之/以/发/和/时/行/从/公/利/别/司/池/能/计）。实测：王苌巫/王張束全遮，
  联合门禁净增 2 处均为真实姓名（周麦/谭菁岩），误伤归零、漏检不增
- **R-⑮ 无区号 7–8 位本地号码（问题三）**：新增 `_apply_local_phone_pass`——
  数字边界 + 前置 12 字窗口电话关键词（电话/联系方式/座机/分机/内线/传真/
  号码）限定，排除工号/编号/账号/金额/年度/期间等，日期形态（20xxMMDD）与
  门牌号（后接"号"）跳过。`电话：87517381` → `0XX-XXXXXXXX`
- **R-⑯ 支行名收集加固（问题四）**：①可跨后缀（支行/分行/营业部/分理处）
  收集上限 5→8；②"社区支行"的"社区"并入遮盖段（`锦艺新时代社区支行`→`XX支行`）；
  ③网点后缀场景允许停用字后补 1 字（`会展支行`→`XX支行`）；④单字行政后缀
  后紧跟网点后缀时跳过，避免"区"先行吞并前缀致网点名漏检
- 新增 `营业部`/`分理处` 为地址后缀（网点名统一处理）

### 门禁（G1–G6）
- G2 Issue #13 四项复现全部通过；G3 五份基线漏检不增（净增 2 处均为真实姓名）、
  误检归零；G4 常用词回归集 30 例保持原文；G5 `.doc` 跨卷端到端 + CLI 默认
  文件名脱敏端到端（`XX银行…_脱敏.docx` / `…-YYYYMMDD_脱敏.xlsx`）通过

## [1.3.6] - 2026-09-13

### 修复（响应 Issue #12，贡献者：陈黎）
- R-⑫ `.doc` 产物落盘改 `shutil.move`：`os.replace` 为原子 rename 语义，
  跨文件系统必败（Windows WinError 17 / POSIX EXDEV）——tempdir 与输出
  路径不同卷时 .doc 全量失败且转换+脱敏成果丢弃；shutil.move 同盘走
  rename 零拷贝、跨盘自动 copy2+remove
- Logo 黑图替换（页眉/页脚确定性遮盖路径）统一 `shutil.move`（防漂移）；
  `_repack_docx` 同目录原子替换保留 `os.replace`
- 门禁新增跨卷端到端用例：macOS RAM disk 独立卷作为输出目标

### 门禁
- 跨卷：RAM disk 输出 `.doc` 端到端通过，产物可读、零残字符、占位符正确
- 同卷回归：.doc 端到端 + Logo 遮盖路径正常；xlsx/docx/pptx 基线复跑零回归

## [1.3.5] - 2026-09-13

### 修复（响应 Issue #11，贡献者：陈黎）
- R-⑪ `_find_converter` 跨平台兼容：上移 `common_rules.find_libreoffice()`
  公共实现（word/ppt 通道共用）——`shutil.which` 替代外部 `which` 命令
  （Windows 原生/Alpine 等 minimal 镜像无 which 时旧版抛未捕获
  FileNotFoundError 直接崩溃，R-④ 安全降级无法触达），补充常见安装路径
  兜底（Windows/macOS/Linux）与 `SOFFICE_PATH` 环境变量覆盖
- 连带修复（P0）：`.doc` 分支自 v1.3.2（a6aab58）起 `os.replace` 落盘逻辑
  丢失，产物滞留 `/tmp/_tmp_*.docx`、声明的输出路径从未生成——门禁 G5
  实测坐实后恢复落盘（转换+脱敏成功即落盘，含零命中场景）
- 连带加固：LibreOffice 转换改用独立用户 profile
  （`-env:UserInstallation`），规避 GUI 实例占用/系统 profile 损坏导致的
  偶发 `DeploymentException` 转换失败（本机实测复现，3/3 稳定通过）

### 门禁
- 函数级：默认命中 / SOFFICE_PATH 覆盖 / 无 LibreOffice 返回 None（降级可触发）/
  兜底路径命中 / 双通道委托
- `.doc` 端到端 3/3 通过且产物落盘正确；xlsx/docx/pptx 基线复跑零回归；
  全产物零 `\2` 残留、xlsx 可重开

## [1.3.4] - 2026-09-13

### 流程（响应贡献者排名需求）
- 社区规范新增**提交者署名**机制：
  - Issue 模板（缺陷报告 / 改进建议）增加"提交者署名"必填项
  - 《社区运行模式》第五章第 3 步补充署名规则（格式/回溯标注/未署名处理）
  - 新增第十一章"贡献档案（提交者署名）"，明确署名入口、档案维护、排名口径
  - 附录 A 清单模板头部增加 `编制人` 字段
  - 新增 `docs/贡献档案.md`：Issues #2–#10 贡献记录（署名待成员认领回填）
- 社区规范补充**无 GitHub 账户成员提交流程**（离线直交）：
  - 成员离线提交清单（含 `编制人` 署名）→ 维护者直接评估整改，**不代开 Issue**，清单文档即跟踪载体
  - **贡献统计以清单 `编制人` 署名为主口径**，离线提交与 GitHub Issue 直提计分效力相同
  - 权限红线：token 仅维护者持有；禁止创建公共共享账户或分发 token（违反 GitHub ToS、无法追责、与署名机制冲突）

## [1.3.3] - 2026-09-13

响应成员 Issue #10（v1.3.2 复测反馈）的整改发布。

### Fixed
- **PPTX 跨 run 漏脱敏（R-⑥，Issue #10-A，P0，结构性）**：新增 `<a:p>` 段落级通道——PPT 与 Word 一样把一句话拆进多个 `<a:t>` run（封面 `'2017'+'年'+'3'+'月'`、"…、黎"+"萍、方"+"培培、"），per-run 处理全部漏检且产生"干黎→XXX"连带误伤。现段落级拼接脱敏后用 SequenceMatcher 差异区间回写各 run（工具 `redistribute_paragraph` 上移至 common_rules 供 DOCX/PPTX 共用）；幻灯片/布局/母版/备注四类 XML 全部接入，整文件级通道保留兜底（占位符幂等）
- **罕见姓氏/名字池缺口（R-⑦，Issue #10-A）**：surname_pool 补 申/黎/范（申学清/黎萍/范娜），name_pool 补 宝/香/莎（刘宝香/刘樊贾）；"黎明"入排除词（"申请"经核验不受影响——"请"不在名字池）
- **英文人名漏脱敏（R-⑧，Issue #10-A）**：新增角色上下文英文人名规则——段落含 组长/成员/经理/负责人/联系人 等角色词时，段内 `[A-Z][a-z]{2,}` 独立词遮蔽（"业务组长：…（Lisa）"命中）；不做无差别英文遮蔽，UAT/POS 等术语不受影响
- **XLSX 二字姓名误伤（R-⑨，Issue #10-B，P2，结构性）**：新增前向双字组合守卫——二字姓名命中首字与前一字构成常用组合（交易/资金/消费/历史/收支/存单/记账 等）时保留原文，一次性覆盖 易明(交易明细)/金周(资金周转)/费成(消费成功)/单正(存单)/史明(历史明细) 等 12 类误伤；仅作用于 2 字命中，避免"王葛劳+行"类误保护。**否决成员"姓名匹配两侧须为非汉字"建议**（"联系人张三"类真实姓名前为汉字，会造成 P0 漏脱）
- **排除词残余补充（R-⑩）**：时不用、部支一七、部提七、金进行（前向守卫覆盖不到的组合）

### Verified
- 启动会 pptx：Lisa/申学清/黎萍/方宫/刘宝香/刘樊贾/范娜/2017年3月 全部遮蔽，"骨干"等常用词零误伤
- 尖刀 xlsx：成员 6 例误伤场景全部归零，真实姓名遮蔽无回退
- 五份基线全量复跑通过；英文规则/二字守卫/历史修复点回归通过；PPTX 重新打包后 python-pptx 可正常打开
- Issue #10-C 判定为标准版人工口径差异（空格断词批量替换），G2 以真实敏感信息零残留为准，不改码

## [1.3.2] - 2026-09-12

响应成员 Issue #6/#7/#8/#9 的整改发布（4 条建议经实测全部属实）。

### Fixed
- **日期范围 `\2` 残字符（Issue #8，P0）**：v1.2.3 计数重构把字符串替换以 callable 形式传给 `pattern.sub`，callable 返回值不再展开反向引用——三类日期范围规则（中文"年月日至"/斜杠/横杠）的替换串中 `\2`（指代"至"分隔符）以字面量落盘（如 `YYYY年MM月DD日\2YYYY年MM月DD日`），暴露范围结构。现字符串替换统一经 `m.expand()` 展开后再落盘（纯文本替换串恒等，零副作用）
- **罕见姓氏漏脱敏（Issue #7，P0）**：surname_pool 缺 栗/亓/邱，name_pool 缺 瑛/南/一，致"栗志芳/龚畲晁/李岑瞿/马甘庄/支呼栾"等 6 类姓名完全漏脱、"X瑛"部分残留。现补充姓氏 11 字（栗亓邱邝覃仝逄郜逯芮綦）、名字用字 3 字（瑛南一）；`一` 字场景依赖既有常用词保护（第一/万一/单一等已入表）
- **姓名误伤（Issue #6，P2）**：章/练/时/易 等姓氏字与常用词撞字（章程→"管理XXX维护"、演练方案→"演XXX案"、和业务→"测试组XXX务团队"）。基线语料全量提取姓名命中片段逐一核查后，EXCLUDED_COMMON_WORDS 补充 章程/演练方案/和业务/交易一部/时业务。经核验此为规则层通病而非 Excel 特有
- **.doc 假脱敏泄漏路径（Issue #9）**：环境无 LibreOffice 时 `.doc` 此前仅告警并复制原文件充当输出——输出名带"脱敏"但内容未脱敏，属潜在 P0 泄漏。现改为**报错终止、不生成任何输出文件**，并强制列入人工检查清单（含安装指引与"按未脱敏文件管理"提示）

### Docs
- README / 项目实施手册：补 .doc 处理的 LibreOffice 依赖说明（含 Windows 安装指引）与 v1.3.2 安全策略变更说明

### Verified
- Issue #8 复现用例：三类日期范围全部正确展开（`YYYY年MM月DD日至YYYY年MM月DD日` 等）
- Issue #7 六个漏脱姓名全部整体遮蔽；Issue #6 三例误伤归零且 10 例真实姓名遮蔽不回退
- 五份基线文档复跑门禁：全输出零 `\2`/`\1` 残留（详见发布说明）

## [1.3.1] - 2026-09-12

响应成员 Issue #5（姓名紧邻数字时部分残留）的整改发布，含连带发现的两类存量漏脱敏。

### Fixed
- **姓名部分匹配（Issue #5）**：全部 6 条姓名规则（A/复姓A/B/C-1/C/D/E）的贪婪量词与右边界 `(?![a-zA-Z0-9])` 组合，在姓名后紧跟数字/字母时回溯降级为部分匹配——"方宫0371"→"XXX培0371"（残留"培"）。**经基线复核此为存量缺陷而非 v1.3.0 回归**（bdc4661 同样复现，成员的回归论断有误）；现移除右边界，姓名整体匹配
- **`\b` 词边界漏脱敏（连带发现，同类排查）**：Python 中汉字与数字均为 `\w`，"汉字+数字"直连处 `\b` 不成立——"手机13812345678"、"身份证110101..." **此前完全漏脱敏**；身份证/手机号/IP/MAC 规则的 `\b` 全部替换为数字感知边界（`(?<!\d)` 类），CJK 直连场景现已命中
- **无分隔紧凑固话（Issue #5 矩阵）**：新增 `0\d{9,11}` 规则（如"方宫037185519208"），前后数字边界防止误吞身份证/账号片段

### Verified
- Issue #5 完整矩阵 9 例通过；姓名回归 9 例、误伤回归 8 例、新旧一致性 16 例通过
- 比对基线：PMO 0/3、差异分析 5/7、UAT3 2/6、尖刀内容 31/276 持平；郑州 pptx 误检 +1、福建 误检 +17——经逐例核查为**标准版自身未脱敏的"姓名+数字"场景**（如"梁張毛39A56"旧代码残留"丹"字，现整体脱敏），属合规性提升

## [1.3.0] - 2026-09-12

响应成员 Issue #3（Word 五处漏脱敏）/#4（项目分行误伤）的整改发布，含行为口径变化。

### Fixed
- **跨 run 漏脱敏（R-A，结构性）**：regex 兜底从 per-run 升级为**段落级**——Word 常把一句话拆进多个 run（拼写检查/字体切换），"2015年4月|3日"、跨 run 邮箱/分行名此前全部漏检。整段跑规则后用 SequenceMatcher 差异区间精确回写各 run，未变更 run 格式保留（`_redistribute_paragraph`）
- **分行/支行名漏检（R-B）**：地址通道回溯时"乡/路/街/巷/弄/道/村"此前被误判为硬边界，"新乡分行""金水路支行"整段处理也漏检；现对支行/分行后缀作为地名成分收集
- **"项目分行"误伤（R-B，Issue #4）**：地址通道把"项目/产品/工程"收为地名前缀导致"大集中项目分行→大集中XX分行"；新增前缀词守卫
- **"中牟县支行"漏检（存量）**：回溯停在停用词"中"（为"其中"保留）致前缀仅1字被保护跳过；跨行政后缀场景下"中"为县名首字时并入
- **docProps 泄露（R-C）**：补齐 app.xml（`<Company>` 字段泄露银行名）/ custom.xml（自定义属性）处理；footnotes/endnotes 经核查已由 w:t 遍历覆盖
- **LLM 兜底阻断问题**：regex 兜底此前跳过 LLM 已修改节点，导致同段落剩余部分失去跨 run 上下文；现段落级统一处理（占位符幂等已验证）

### Changed
- **固话口径（R-D，社区决策）**：由"0XX-保留后8位"改为**全遮**（0XX-XXXXXXXX），消除号码反查风险；历史等长替换约束随段落级回写取消

### Verified
- Issue #3 全部场景复测通过（漏1/3/5 跨run、漏1 分行名、漏4 属性区）
- 误伤回归 10 例、漏检回归 6 例、一致性 22 例通过
- UAT3 比对基线持平（2/6）、差异分析持平（5/7）；真实文档敏感词零残留

## [1.2.3] - 2026-09-12

响应成员 Issue #2 的整改发布（社区运行模式首个完整闭环）。

### Fixed
- **Excel 计数恒为 0**（Issue #2，成员报告）：`redact_excel.py` 的 `_process_xml_file` 此前无条件 `return {}`，共享字符串/工作表/批注/页眉页脚/文档属性 5 条路径计数全部丢失；现返回分类计数并全路径接入
- **openpyxl 产物中文漏脱敏**（巡检新发现）：openpyxl 等工具生成的 xlsx 把中文写成 `&#NNNNN;` 数字实体，规则层在 XML 源码上无法识别汉字——中文姓名/中文日期全部漏脱敏；现脱敏前解码 CJK 区段实体（Excel/WPS 原生文件不受影响，属健壮性修复）

### Changed
- **PPT 计数升级**：从"按文件数"（`{"XML文件": 1}`）升级为"按脱敏处数"分类计数，布局/母版路径接入，与 word/pdf 口径一致
- `common_rules.py` 新增 `apply_redactions_counted(text) -> (str, dict)`：三阶段（前置规则/地址通道/姓名规则）逐处计数，按占位符类别归类（姓名/日期/银行名/邮箱/固话/地址等）；`apply_redactions` 重构为其兼容包装，行为不变（15 例一致性回归通过）

### Verified
- xlsx 端到端：17 处计数与实际替换对齐，敏感词零残留（含 openpyxl 实体场景 8 处姓名）
- word 通道回归：UAT3 文档 7 处，与 v1.2.2 一致

## [1.2.2] - 2026-09-06

基于《redact_docx_v2改进项清单》评估意见的整改发布（commit bddc90b）。

### Fixed（R1-R3）
- **R1 姓名误伤治理**：姓名规则接入常用词覆盖保护（`_name_guard_sub`）——此前 `EXCLUDED_COMMON_WORDS` 定义了但从未使用；扩充 50+ 实测误伤宿主词。"说明书→说XXX" 类误伤消除（实测误伤率 90% → 0）
- **R2 日期漏脱敏（重要）**：修复斜杠/横杠日期尾部 `$` 锚点 bug——正文中日期此前**永不命中**；修复"2020年5月→YYYY/MM/DD月"残字；新增无年份短日期 X月X日、M/D 规则
- **R3 银行名兜底**：新增通用模式 `[汉字]{2,6}银行`，白名单外银行名（如宁夏银行）不再被姓名规则截胡为"宁XXX行"

### Added（R6-R7）
- **R6**：页眉/页脚 `.rels` 引用图片确定性全图遮盖，不再依赖尺寸启发式
- **R7**：静默失败治理——遮盖失败、EMF/WMF 矢量图显式列入人工检查清单并计数汇报

### Verified
- 误伤 8 例消除、姓名脱敏回归 5 例、日期 7 例、银行名 3 例通过
- 端到端 UAT3 docx 敏感词零残留；比对基线持平（2/6）

## [1.2.1] - 2026-09-05

- fix Word XML node offset + enable fixed phone redact + contact name rule（64a3cf8）
- 完善姓名脱敏规则，修复多字姓名/地址通道误伤/XML上下文边界等问题（bdc4661）

## [1.2.0] - 2026-09-05

- 比对工具上下文指纹对齐重构，消除对齐噪声（939f17a）
- extract_text_from_xml 重复提取修复；OLE2 .doc LibreOffice 转换通道
- 地址回溯式脱敏通道（24 类后缀）、输出文件名脱敏、技能包规范化结构
