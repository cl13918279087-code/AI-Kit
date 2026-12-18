# doc-redact-project

> 金融文档智能脱敏工具包 — 支持 Word / Excel / PPT / PDF / 图片批量脱敏

[![Python >= 3.9](https://img.shields.io/badge/Python-%3E%3D%203.9-blue)](https://www.python.org/)
[![License MIT](https://img.shields.io/badge/License-MIT-green)](LICENSE)

## 技能元信息

| 字段 | 值 |
|------|-----|
| name（唯一标识 key） | `doc-redact` |
| display_name | 文档脱敏 |
| description | 文档脱敏技能包：对 Word/PPT/Excel/PDF/图片中的敏感信息做遮盖与匿名化，产出可审计脱敏清单 |
| author | hui.zhao18 |
| department | BUCON |
| Version（对外发布标识） | V1.6.2 |
| Usage_scope | 云端本地都能使用 |
| version（内网装载 semver） | 1.6.2 |
| license | MIT |

> 完整文件头见 `SKILL.md` frontmatter。`Version` 与 `version` 并列：
> 前者为对外发布标识，后者为内网 Agent 做升级/回滚判定用的 semver。

## 功能特性

| 格式 | 支持类型 | 核心能力 |
|------|---------|---------|
| **Word** | .docx / .doc | XML 级别直写，100% 保留样式；正文/表格/页眉页脚/批注/文本框 |
| **Excel** | .xlsx / .xls | OOXML 直写，保留公式；共享字符串/单元格/批注 |
| **PPT** | .pptx / .ppt | XML 直写，幻灯片/备注/母版/媒体文件名 |
| **PDF** | 文本型 + 扫描版 | PyMuPDF 坐标遮盖；OCR 扫描版自动转图片处理 |
| **图片** | png/jpg/bmp/gif/webp/tiff | OCR 坐标定位 + OpenCV 启发式 Logo 检测 |

### 核心脱敏能力

| 类别 | 替换结果 | 示例 |
|------|---------|------|
| 人员姓名 | `XXX` | `张三` → `XXX`（三规则体系：姓氏+名字汉字 + 冒号后姓名 + 冒号后单字名） |
| 银行名称 | `XX银行` | `示例丁银行` → `XX银行` |
| 分行/支行 | `XX分行` / `XX支行` | `福州三山支行` → `XX支行`（保留后缀） |
| 日期（中文） | `YYYY年MM月DD日` | `2022年3月31日` → `YYYY年MM月DD日` |
| 日期（斜杠） | `YYYY/MM/DD` | `2022-03-31` → `2022/03/31` |
| 邮箱 | `XXXXX@XXXXX` | `zhangsan@bank.com` |
| 身份证号 | `XXXXXXXXXXXXXXXXXX` | `310101199001011234` |
| 银行卡号 | **不脱敏**（标准版口径） | `622202**** **** 0123` → 保持原文。如需脱敏：`config.json` 置 `enable_bank_card: true` |
| 手机号 | `XXXXXXXXXXX` | `138****5678` |
| IP 地址 | `X.X.X.X` | `192.168.1.1` |
| 密码 | `******` | `密码123456` → `密码******` |

> ⚠️ 以下类型**默认禁用**（误脱敏风险高）：**银行卡号（BANK_CARD）**——纯数字长串易误伤账号/订单号，故整段规则不启用。
> 与标准版口径一致：**银行账号/银行卡号不在脱敏范围内**，输出文档中保持原文。
> `REDACTION_LABELS` 中的 `"BANK_CARD"` 条目已同步移除（避免统计口径出现永不命中的类目）；
> 开启 `enable_bank_card` 后该标签会自动回到生效标签表（`active_redaction_labels()`）。
>
> **如需脱敏银行卡号**：把 `scripts/config.json` 的 `enable_bank_card` 置为 `true`
> （默认 `false`）。开启后仅脱敏「账号/账户/卡号/银行卡/借记卡/信用卡」等**关键词后**的
> 16-19 位数字，**无上下文的裸数字长串仍不脱敏**（避免误伤订单号/流水号）。
>
> 固定电话与组织名**当前为启用**状态（与 `common_rules._build_patterns()` 实际生效规则一致）：
> · 固定电话 → `0XX-XXXXXXXX`（R-D 社区决策「全遮」，防号码反查个体）
> · 组织名 ORG → `XXXX`（后缀由 `config.json` 的 `org_suffixes` 驱动，默认非空）
> 如需关闭，请修改 `scripts/config.json` 或调整 `common_rules._build_patterns()`。

## 核心架构

```
输入文档
  │
  ▼
┌──────────────────────────────────────────┐
│  pipeline.py  — 统一入口 + 批量并行        │
│  支持断点续传 / 进度条 / 类型过滤          │
└───────────────┬──────────────────────────┘
                │
    ┌───────────┼───────────┐
    ▼           ▼           ▼
 entity_      common_      manifest
 detector     rules         (报告生成)
 (LLM层)      (Regex层)
    │           │
    ▼           ▼
 内网推理网关  链式正则替换
 (Agent侧LLM)  (邮箱/手机/身份证/银行名...)
```

> 📌 **LLM 归属口径**：本技能包**不自带、不托管**任何 LLM 服务与凭据。LLM 通道默认关闭，
> 实体识别仅**复用 Agent 侧已有的 LLM 调用能力**；若由 Agent 直接执行脱敏脚本，
> 则由 Agent 自行决定是否注入上下文，本包不外呼、不存储 API Key。
> 详见 `docs/内网部署指南.md` §5。

**姓名检测三规则体系：**

```
Rule A: (?<![a-zA-Z0-9])(?:姓氏)[名字汉字]{1,2}(?![a-zA-Z0-9]...)
  └─ 通用场景，前后非 ASCII/数字，防止中文词内部误判

Rule B: (?<=[\u4e00-\u9fa5\uff1a])(?:姓氏)[名字汉字]{2}(?![a-zA-Z0-9])
  └─ "总行支持人员：董楼郇"等场景，左边界含全角冒号

Rule C: (?<=：)(?:姓氏)[名字汉字]{1}(?![a-zA-Z0-9])
  └─ "组长：樊霖副组长"等场景，姓氏后的第1个名字汉字在角色词上下文中
```

## 安装

```bash
# 克隆项目
git clone https://github.com/cl13918279087-code/AI-Kit.git
cd AI-Kit/doc-redact-project

# 安装依赖（运行时 + 测试）
pip install -r requirements.txt -r requirements-dev.txt

# macOS 安装 tesseract（OCR 依赖）
brew install tesseract tesseract-lang

# 装载后自检（内网投产必做）
python3 scripts/doctor.py
```

> ⚠️ **LLM 凭据**：本包**默认不使用任何 API Key**（`llm.enabled = false`）。
> 若内网启用 LLM 通道，请在 `scripts/config.json` 的 `llm.api_key` 填写**内网推理网关**
> 的凭据，或由 Agent 侧注入环境变量；`base_url` **必须**指向内网端点，否则被出网守卫拒绝。

> 📦 **企业内网部署**：请看 [企业内网部署](#企业内网部署) 章节与 `docs/内网部署指南.md`。

## 快速开始

### 单文件脱敏

```bash
python3 pipeline.py ./sample.docx -o ./output
```

### 批量脱敏（指定类型）

```bash
python3 pipeline.py ./docs -t word,excel,pdf -o ./output --workers 4
```

### 批量脱敏（全部类型）

```bash
python3 pipeline.py ./docs -t all -o ./output --workers 5
```

### 断点续传

```bash
python3 pipeline.py ./docs -t all -o ./output --resume
```

### 覆盖已存在输出

```bash
python3 pipeline.py ./docs -t all -o ./output --overwrite
```

## 配置文件

编辑 `config.json` 自定义规则：

```json
{
  "llm": {
    "enabled": false,
    "provider": "openai-compatible",
    "model": "内网推理网关模型名",
    "base_url": "http://llm-gateway.intranet.corp/v1",
    "api_key": "***",
    "allowed_hosts": ["llm-gateway.intranet.corp"],
    "require_private_network": true,
    "timeout": 300,
    "pre_redact_before_llm": true
  },
  "replacement": {
    "NAME": "XXX",
    "BANK": "XX银行"
  },
  "bank_names": [
    "中国工商银行",
    "中国农业银行"
  ],
  "name_pool": "伟强志建华文静宇轩...",
  "surname_pool": "王李张刘陈杨赵黄周吴...",
  "batch": {
    "max_workers": 5
  }
}
```

> ⚠️ **重要**：`llm_client.py` 的 HTTP timeout 控制在 `config.json` 的 `timeout` 字段，**不是** `openclaw.json` 的 `timeoutSeconds`。

> 🔒 **重要（合规）**：LLM 通道**默认关闭**且**无公网默认端点**。启用前须确认三点：
> ① `base_url` 指向企业**内网**推理网关（或已加入 `allowed_hosts` 白名单）；
> ② 送 LLM 前已启用 `pre_redact_before_llm`（身份证/银行卡/手机/固话/邮箱等唯一标识，以及账号/证件号/住址/证件影像引用做等长掩码）；
> ③ 运行后检查 manifest 的 `llm_audit` 段留痕。
> 出网守卫判定：`scripts/llm_egress.py`，详见 `docs/技术架构文档.md` §6.2–6.4。

**Agent 直处理模式的端点自检**（内网部署必做）：

```bash
# 校验 Agent 实际使用的 LLM 端点（只读，不发任何请求）
python3 scripts/endpoint_check.py --base-url http://llm-gateway.intranet.corp/v1
# 机器可读（供内网合规扫描）
python3 scripts/endpoint_check.py --base-url http://llm-gateway.intranet.corp/v1 --json
```

退出码：`0` 全部合规 / `2` 存在不合规端点 / `3` 参数或配置错误。判定口径与脚本侧
出网守卫**同源**（复用 `llm_egress.check_egress`）。详见 `docs/技术架构文档.md` §6.3.1。

## 企业内网部署

面向「内网 OpenClaw 类 Agent 装载本技能包」场景的完整交付链路。

### 1. 构建分发包（交付物）

仓库 ≠ 可交付物。构建脚本产出**最小运行集**：

```bash
python3 scripts/build_package.py
# 产出 dist/doc-redact-1.6.2.zip
#      dist/doc-redact-1.6.2.zip.sha256      （完整性摘要）
#      dist/doc-redact-1.6.2.manifest.json  （逐文件 SHA256 + 依赖声明 + 依赖锁定摘要 + 构建环境）
```

打包时自动剥离 `tests/`、`docs/`、`.github/`、`scripts/mine_*.py` 等开发资产，
并**剥离 `config.json` 中的内联真实人名库**；若未配置 `full_name_list_file`，
构建会**直接失败**（拒绝交付「看着干净但能力残缺」的包）。

> **Issue #91**：Release 流水线还会在发布时额外产出
> `doc-redact-*.zip.sig`（GPG 分离签名）与 `doc-redact-*.sbom.json`
> （CycloneDX 1.5 依赖清单），使发布物可自证「由谁构建、装了哪些依赖」。

> **Issue #99**：Release 说明不再手写固定文本，而是由
> `scripts/verify_release_assets.py` 按**本次构建的实际产物**生成，
> 并在发布前做**双向一致性校验**：
> - 说明承诺了产物没有的资产 → FAIL；
> - 产物有而说明未登记 → FAIL；
> - 校验命令引用了不存在的文件 → FAIL（命令不可执行）。
>
> `.sig` 是**条件性产物**：仅当仓库 Secret `RELEASE_GPG_PRIVATE_KEY`
> 已配置时才产出。**未产出签名时，说明会据实写明「本次发布未产出 GPG
> 分离签名」，校验命令也不带 `--sig`** —— 内网侧据此只能校验
> 「传输未损坏」（sha256），**无法确认构建者身份**，需自行评估是否接受。
>
> 版本语义为**双轨**：`version`（分发包版本，取自 `SKILL.md`）与
> `ruleset_version`（规则集语义版本，取自 `scripts/config.json`）
> **独立演进、不必相等**；包内 `manifest.json` 的 `version_semantics`
> 字段与 `BUILD_INFO.json` 的 `package_version` 均已注明这一点。

### 2. 内网侧安装与自检

```bash
# 装载前完整校验（验签 + 摘要 + 包内逐文件哈希 + lock 一致性 + SBOM）
python3 scripts/verify_release.py \
  --package doc-redact-1.6.2.zip \
  --sha256  doc-redact-1.6.2.zip.sha256 \
  --sig     doc-redact-1.6.2.zip.sig \
  --public-key release-public.asc \
  --sbom    doc-redact-1.6.2.sbom.json \
  --lock    requirements.lock.txt
# 退出码非 0 → 禁止装载

unzip doc-redact-1.6.2.zip -d /opt/agent-skills/doc-redact

# 离线安装（内网无公网 pip）—— 推荐按锁定文件安装，强制哈希校验
pip install --no-index --find-links=/opt/wheelhouse --require-hashes \
  -r requirements.lock.txt

# 装载后体检（内网投产门禁）
cd /opt/agent-skills/doc-redact && python3 scripts/doctor.py
```

`doctor.py` 覆盖八组检查：Python 版本、必需/可选 Python 包、外部二进制、
包内必需文件、LLM 端点合规、开发者本机路径残留、临时区与数据生命周期、
**依赖锁定一致性**（Issue #91）。

| 退出码 | 含义 | 处置 |
|--------|------|------|
| `0` | 全部通过 | 可投产 |
| `1` | 必装项缺失 / 端点不合规 | **禁止投产**，按 `hint` 补齐 |
| `2` | 仅告警项（如 OCR/LibreOffice 缺失） | 可运行，须确认降级影响面 |
| `3` | 自检无法执行 | 排查运行环境 |

常用参数：`--json`（机器可读，供内网合规扫描）、`--strict`（告警升级为失败）、
`--base-url`（校验实际使用的 LLM 端点）。

### 3. 外部二进制（不在 Python 包体系内，须运维离线安装）

| 组件 | 用途 | 缺失影响 |
|------|------|---------|
| `tesseract` + `chi_sim` | 图片 OCR | 图片脱敏不可用 |
| `soffice` / LibreOffice | `.doc` → `.docx` 转换 | `.doc` 报错终止（防假脱敏） |

非标准路径可用 `SOFFICE_PATH` 指定；Windows 下 `tesseract` 路径由脚本自动探测。

### 4. 人名库外置口径（内网数据不出包）

配置项 `full_name_list_file` 指向行分隔的人名清单文件，**优先级高于**内联库；
也可用环境变量 `AIKIT_FULL_NAME_LIST` 直接指定文件路径，或用 `AIKIT_DATA_ROOT`
指定数据根目录。语义为 **内联 ∪ 外置**（外置优先、去重保序），外置文件缺失时
**静默回退**到内联库（不报错、不中断）。

### 5. LLM 端点合规

内网启用 LLM 通道时，`base_url` 必须为内网地址并加入 `allowed_hosts`；
判定口径与出网守卫**同源**（`scripts/llm_egress.py`），可用
`python3 scripts/endpoint_check.py --base-url <URL>` 独立校验。

### 6. 临时目录与数据生命周期（Issue #90）

脱敏过程会把文档**解包到临时目录**再处理——该目录在解包瞬间含有
**尚未脱敏的明文**。内网部署必须按下表配置，否则等保/数据安全评估中
「敏感数据临时存储未加密、无生命周期管理、权限过宽」是常见扣分项。

| 项 | 默认行为 | 内网要求 |
|---|---|---|
| 临时目录位置 | 系统 `TMPDIR` | **指向加密卷**（FileVault / LUKS / 加密分区） |
| 临时目录权限 | `0700` | 保持 |
| 产出件 / 清单权限 | `0600` | 保持（同机其他账户不可读） |
| 异常残留 | 启动时自动回收 | 保持（属主进程已死或超 24h 的目录） |
| 原件销毁 | 默认**关闭** | 高敏场景显式加 `--shred-input` |

配置加密临时目录（以 Linux LUKS 卷为例）：

```bash
# 1) 准备加密卷并挂载到受控路径
sudo mkdir -p /mnt/secure_tmp && sudo mount /dev/mapper/secure /mnt/secure_tmp

# 2) 指向该目录（务必 0700）
export TMPDIR=/mnt/secure_tmp
chmod 700 /mnt/secure_tmp

# 3) 装载后自检会报出「临时区加密」一项的判定结果
python3 scripts/doctor.py
```

`doctor.py` 的 **G. 临时区与生命周期** 组会报出四项：临时目录可写性、
目录权限、是否加密卷、历史残留目录数。加密卷判定为 best-effort：
Linux 读 `/proc/mounts` 的挂载选项，macOS 查 `diskutil info` 的 FileVault 状态，
无法自动判定时给出手工确认提示（不误报为「已加密」）。

进程被 `kill -9` / OOM / 断电时临时目录来不及删除——**下次启动会自动回收**
（目录内记录了属主进程 PID，属主已死即判定为残留并清理）。

```bash
# 高敏场景：产出成功后覆写并删除原件（不可逆，需显式请求）
python3 scripts/redact_all.py 机密文档.docx --output 脱敏件.docx --shred-input
```

### 7. 依赖锁定与供应链可信度（Issue #91）

`requirements*.txt` 只有范围约束（如 `lxml>=4.9,<6`）。内网 PyPI 镜像在
不同时间同步不同版本 → **同一份代码在不同机器上装出不同的依赖组合**，
且这种差异从包里**看不出来**。三档 lock 把它固定下来：

```bash
# 必装（内网投产核心）—— 强制按锁定版本 + 哈希校验安装
pip install --require-hashes -r requirements.lock.txt

# 可选（按需补装 .doc 转换 / Excel / PDF / OCR / Logo 检测 / 分词）
pip install --require-hashes -r requirements-optional.lock.txt

# 开发/测试（内网投产不需要）
pip install --require-hashes -r requirements-dev.lock.txt

# 刷新 lock（需公网；CI 用 pip-compile 交叉校验）
python3 scripts/gen_requirements_lock.py --profile required  --out requirements.lock.txt
python3 scripts/gen_requirements_lock.py --source requirements.txt \
        --source requirements-optional.txt \
        --out requirements-optional.lock.txt
python3 scripts/gen_requirements_lock.py --profile dev --out requirements-dev.lock.txt

# 交叉校验：与 pip-compile 的 pin 逐条比对，不一致即失败
python3 scripts/gen_requirements_lock.py --check
```

| 产物 | 作用 |
|---|---|
| `requirements.lock.txt` | 必装档版本 pin + 每个制品的 sha256（随包分发） |
| `requirements-optional.lock.txt` | 可选档 lock |
| `requirements-dev.lock.txt` | 开发档 lock |
| `manifest.json` 的 `requirements_lock_sha256` | 记录 lock 摘要，装载前可核对 |
| `manifest.json` 的 `build_env` | 记录构建时的 Python 版本与依赖版本 |
| `doc-redact-*.sbom.json` | CycloneDX 1.5 SBOM（组件 + purl + 哈希），供 trivy / grype / 内网合规扫描器消费 |
| `doc-redact-*.zip.sig` | GPG 分离签名，证明构建者身份 |

> 三档 lock 之所以分开：三份声明的安装语义不同（必装=缺失即崩 /
> 可选=缺失只降级 / 开发=内网不需要），合成一份会迫使内网把 pytest
> 等开发依赖装进生产环境。三档中**共享的包版本必须一致**（CI 校验）。

`doctor.py` 的 **H. 供应链** 组会逐包比对「本机实际装的版本」与「lock 承诺的 pins」——
**必装项不一致报 FAIL（禁止投产）**，可选项不一致报 WARN；lock 缺失报 WARN。
发布流水线在打包后先跑一次 `verify_release.py`，**篡改包会被拦下（退出码非 0）**，
不通过则不发布。

## OpenClaw Skill 使用

将 `SKILL.md` 复制到 OpenClaw skills 目录，即可通过对话调用：

```
帮我脱敏 ~/Documents/银行报告.docx
批量脱敏 ~/Projects/docs 目录下的所有 Word 文档
生成脱敏报告
```

## 输出文件

```
output/
├── 银行报告_脱敏.docx      # 脱敏后的文档
├── 银行报告_脱敏.docx_manifest.json  # 详细清单（JSON）
├── 演示文稿_脱敏.pptx
├── 脱敏报告_20260813_143022.md  # Markdown 汇总报告
└── .redact_state.json     # 断点续传状态（--resume 时生成）
```

### 清单密级（Issue #85）

清单**密级等同原件**，默认不落任何原文，落盘权限强制 `0600`。JSON 与 Markdown
两个出口口径一致，可通过 `--manifest-level` 显式指定：

| 档位 | 命令 | 清单内容 | 适用场景 |
|------|------|----------|----------|
| `summary` | `--manifest-level summary` | 仅统计（类别计数 / 总量 / 降级条数），无实体明细 | 可对外共享 |
| `masked` | 默认（不传参数） | 实体原文遮罩 + `sha256` 前 8 位指纹；上下文只留指纹 | **默认**，随脱敏件归档 |
| `full` | `--manifest-level full` | 落**明文原文** | 仅受控区，须显式指定 |

```bash
# 默认：清单为 masked 档，输出目录 grep 原始敏感值无命中
python3 scripts/redact_all.py input.docx --output ./output

# 受控区显式落明文（终端会打印密级提示）
python3 scripts/redact_all.py input.docx --output ./output --manifest-level full
```

> `full` 档会打印 `[密级] 清单将落明文原文（full 档）` 提示；非法取值直接以退出码 1 终止。

### 规则追溯与配置拆分（Issue #92）

每份清单都携带**追溯三元组**，回答"这份报告是谁、用哪版规则、什么配置产出的"：

```json
"ruleset_version": "1.6.0",
"config_sha256": "（64 位配置指纹）",
"git_commit": "（产出该报告的提交 SHA）"
```

- `ruleset_version` —— 写在 `scripts/config.json` 顶层，规则行为变更时递增；
- `config_sha256` —— **合并后**配置的规范化 sha256（键排序后计算，
  与文件拆分方式无关），同一份配置在任何机器上恒定；
- `git_commit` —— 优先取包内 `BUILD_INFO.json`（构建期注入），
  其次环境变量 `AIKIT_BUILD_COMMIT`，再次开发态 `git rev-parse HEAD`。

配置按**规则域**拆分到 `scripts/rules/`，`config.json` 只留通用配置：

| 规则域文件 | 内容 |
|------------|------|
| `scripts/rules/name.json` | 姓名类：百家姓 / 名字池 / 全量名单 / 频率闸门 / 整词豁免表 |
| `scripts/rules/id_card.json` | 证件类：身份证等标识占位符 |
| `scripts/rules/contact.json` | 联系类：手机 / 固话 / 邮箱 / IP / MAC |
| `scripts/rules/organization.json` | 机构类：机构后缀 / 机构名规则 / 地名规则 / 银行名单 |
| `scripts/rules/date.json` | 日期类：日期占位符与格式族 |

加载时由 `scripts/config_loader.py` 合并（`config.json` 为基础，`rules/` 覆盖），
并按 `scripts/config_schema.json` 校验——**非法配置在启动阶段即失败**，
不会拖到某份文档跑批时才暴露：

```bash
# 配置自查与追溯三元组
python3 scripts/config_loader.py --check
python3 scripts/config_loader.py --fingerprint
```

> `config.json` 顶层现含 `schema_version`（配置结构版本）与 `ruleset_version`
> （规则集语义版本）。**规则文件变更必须同时改 CHANGELOG** —— CI 的
> `ruleset` 作业会强制这一点，否则追溯字段只对"记得写 changelog 的人"成立。

### 质量指标（八项门禁，含口径来源与复跑时间）（Issue #94）

> 指标值与门槛**一律取自 `scripts/bench_metrics.py`**（唯一阈值源），
> 下表由 `python3 scripts/tools/metrics_table.py` 自动生成——
> **不要手改**，改了下次生成即被覆盖。

| 指标 | 口径来源 | 门槛 | 当前实测 | 复跑时间 |
|------|---------|------|---------|---------|
| 真名金标脱敏率（`gold_recall`） | 文本级 | ≥ 0.85 | 100.00% | 2026-12-12 |
| 通用业务语料改动条数（`biz_misfire`） | 文本级 | ≤ 12（披露） | 2 | 2026-12-12 |
| 其中姓名类误伤（`biz_misfire_name_class`） | 文本级 | ≤ 5 | 0 | 2026-12-12 |
| 真实业务语料误伤（`real_biz_misfire`） | 文本级 | = 0 | 0 | 2026-12-12 |
| 语义歧义集正确率（`ambiguity`） | 文本级 | ≥ 0.60 | 100.00% | 2026-12-12 |
| 精确率（阴性保持原文）（`precision`） | 文本级 | ≥ 0.95 | 99.85% | 2026-12-12 |
| 确定性（同输入同输出）（`determinism`） | 门禁 | = 1.0 | 100.00% | 2026-12-12 |
| 幂等性（二次不新改动）（`idempotency`） | 门禁 | = 1.0 | 100.00% | 2026-12-12 |

- **口径来源**：「文本级」= 字符级 / 片段级比对（规则层，bench_metrics 口径）；
  「门禁」= CI `gate` 作业直接判定项（确定性 / 幂等性）。
- **复跑时间**：上表数字的实测日期。**过期不代表失效，但代表"当时如此"**——
  审计时应以复跑时间判断结论时效，而不是默认取最新。
- **产物级指标**（逐份产物的残留率 / 清单完整性等）目前**未随本表复跑**，
  仍以 `docs/测试报告-技能包.md` 的历史记录为准，引用时须注明该口径。

### 资源保护：zip bomb 防护、文件大小上限、并发分档（Issue #94）

**① 压缩包资源保护（解压前体检）**

`redact_word` / `redact_excel` / `redact_ppt` 处理 OOXML 时不再直接
`extractall`，而是先做体检，**任一项越界即拒绝（不产生任何磁盘写入）**：

| 检查项 | 默认阈值 | 配置键（`config.json` 的 `zip_guard`） |
|--------|---------|-----------------------------------|
| 条目数 | 50,000 | `max_entries` |
| 单条目解压体积 | 512 MB | `max_entry_size`（字节） |
| 总解压体积 | 2 GB | `max_total_size`（字节） |
| 压缩比 | 200:1 | `max_ratio` |

另含**条目路径越界**复查（纵深防御，不依赖上游库的消毒行为）。

**② 输入文件大小上限（拒绝整个文件，不做部分处理）**

```bash
# 单次运行（单位：MB，支持 50 / 50MB / 1GB 写法）
python3 scripts/redact_all.py --batch a.docx b.docx --max-file-size 100
python3 scripts/pipeline.py ./docs -o ./output --max-file-size 100
```

超限文件**整体拒绝**并给出明确错误（不产出半成品）；上限也可写在
`config.json` 的 `max_file_size`（单位 MB，`0` = 不限制）。
`--max-file-size` 通过环境变量传给子进程，批处理同样生效。

**③ 批处理并发分档（内存预算）**

批处理按文件大小分档限并发，避免"一批大文件 × 满并行"打满内存：

| 档位 | 文件大小 | 并行度 |
|------|---------|--------|
| 小文件 | < 50 MB | `--workers`（默认 5） |
| 大文件 | 50 MB ~ 200 MB | ≤ 2 |
| 超大文件 | ≥ 200 MB | 1（串行） |

## 退出码与降级产物

「降级但产物仍生成」是典型的**静默失真**（如 `.doc` 经备用转换器转换后表格结构丢失）。
本项目把降级事件在审计链三处同时呈现，退出码语义明确：

| 退出码 | 含义 | 处置 |
|--------|------|------|
| `0` | 全部成功且无降级 | 正常归档 |
| `1` | 存在**失败**文件（**无产物**） | 必须立即介入排查 |
| `2` | 无失败但存在**降级产物**（产物已生成，保真度下降） | 须人工复核后归档 |

- manifest 新增 `degradations` 段（`count` + `items`），Markdown 清单含「⚠️ 降级产物」章节；
- 批量报告含「⚠️ 降级产物清单（需人工复核）」章节；
- 降级台账登记内容**只含组件名、级别、原因与复核提示，不含任何文档原文**。

详见 `docs/技术架构文档.md` §8.4。

## CI 门禁

`.github/workflows/ci.yml` 提供三层强制卡口（`push` / `pull_request` on `main`）：

| 层 | 内容 |
|----|------|
| `lint` | `compileall` 语法编译 + 全仓 JSON 合法性校验 |
| `unit` | `pytest tests/`（先不含 benchmark，再完整） |
| `gate` | `python scripts/bench_metrics.py` — **八项指标门禁，唯一阈值源** |
| `install-check` | 构建分发包 → SHA256 校验 → 解压到干净目录 → 任意 CWD 跑 `doctor.py` → **真实 docx 脱敏冒烟** |
| `static` | ruff / mypy / **裸 except 增量门禁**（Issue #93） |
| `coverage` | **核心模块覆盖率门槛**（Issue #93） |
| `impact` | 规则/配置变更必须附 **八项指标前后对比**（Issue #93） |

依赖安装一律按 `requirements.txt` + `requirements-dev.txt` 执行（依赖声明唯一来源），
CI 内不手写包名清单。

门禁阈值全部取自 `scripts/bench_metrics.py`（与 `quality_validator.py` 同源），
workflow 内不硬编码任何阈值数字，避免两处口径漂移。

### 工程门禁：静态检查 / 覆盖率 / 变更影响面（Issue #93）

> **为什么加这道门禁**：此前 CI 的 `lint` job 只做 `python -m compileall`
> （语法编译），仓库内**没有任何**静态检查配置、没有覆盖率阈值。
> 后果是：空指针 / 未定义变量 / 类型错配只能靠测试偶遇；「新增代码无测试」
> 也能合并；裸 `except` 泛滥使「未处理」与「无需处理」在外部不可区分
> （fail-open 的土壤）。

| 门禁 | 口径 | 存量如何处理 |
|------|------|--------------|
| 裸 `except` | AST 扫描 `except Exception` / `BaseException` / 裸 `except:` | 存量记入基线豁免；**新增未标注即 CI 失败** |
| ruff | `E,F,W,B,UP,S,BLE` 规则集（`pyproject.toml`） | 存量违规记入基线豁免；**新增违规即 CI 失败** |
| mypy | 渐进式：`common_rules` / `pipeline` / `manifest`，`strict=false` | 存量类型错误记入基线豁免；**新增即 CI 失败** |
| 覆盖率 | 核心四模块（`common_rules` / `pipeline` / `redact_word` / `manifest`） | 阈值为实测基线，**只进不退** |
| 变更影响面 | 改动 `common_rules.py` / `config.json` / `rules/` | 必须同批次更新 `docs/quality/impact_report.md`，填齐八项指标前后对比 |

**基线差分（ratchet）口径说明**：仓库有约 200 处裸 `except`、`common_rules.py`
8,592 行。若直接把 ruff `BLE001` / mypy 设为阻断项，第一次跑就是几百条历史违规
→ 门禁当天被「注释掉」，比没有门禁更糟。故采用：

- 存量违规 → 记入 `quality/baselines/*.json`，**豁免但可见**；
- **新增**违规 → CI 失败（Issue #93 验收标准第一条）；
- 存量修复后基线自动收缩（只进不退）。

**裸 `except` 的「逐条标注」通道**：确需兜底时，在源码内联标注三要素即可放行
（这是 Issue #93 建议 3 的落地形式）：

```python
except Exception:  # aikit-bare-except: 预期=OSError 兜底=跳过该部件 降级=是
```

其中「降级=是」表示该分支已登记进 `manifest.degradations`（有降级必有留痕）。

**本地复跑**：

```bash
# 安装门禁工具链（ruff / mypy / pytest-cov）
pip install -r requirements-dev.txt

# 逐项门禁
python3 scripts/tools/quality_gate.py bare-except      # 裸 except 增量门禁
python3 scripts/tools/quality_gate.py ruff --strict    # ruff 增量门禁
python3 scripts/tools/quality_gate.py mypy --strict    # mypy 增量门禁
python3 scripts/tools/quality_gate.py coverage         # 覆盖率门槛
python3 scripts/tools/quality_gate.py impact           # 变更影响面门禁

# 存量违规被修复后，收缩基线（只进不退）
python3 scripts/tools/quality_gate.py bare-except --update
```

**矢量图 fail-open 治理**：`_redact_wmf_buffer` / `_redact_emf_buffer` 解析失败时
**不再静默返回原缓冲区**（那会让「图里的文字没被处理」与「图里没有文字」外部
不可区分），改为抛 `MetafileParseError` → 登记人工检查 + `metafile_parse` 降级事件
→ 进入 `manifest.degradations` 与批量报告，退出码如实反映「未脱敏」。

## 项目结构

```
doc-redact-project/
├── SKILL.md             # Agent 技能包注册入口（YAML frontmatter）
├── LICENSE              # MIT + 第三方组件许可说明
├── requirements.txt     # 运行时依赖（唯一来源）
├── requirements-dev.txt # 开发/测试依赖（含 ruff / mypy / pytest-cov）
├── pyproject.toml       # 工程工具配置（ruff / mypy / pytest / coverage）
├── quality/             # 质量门禁配置（基线 + 覆盖率阈值）
│   ├── baselines/       # ruff / mypy / 裸 except 的存量基线（ratchet 口径）
│   └── coverage_thresholds.json
├── docs/quality/        # 变更影响面报告（八项指标前后对比）
├── .github/workflows/   # CI 流水线（lint / static / coverage / impact /
│                        #   unit / gate / install-check / lock / ruleset）
├── scripts/
│   ├── config.json      # 全局配置（LLM / 规则 / 批处理参数）
│   ├── pipeline.py      # 统一入口 / 批量处理 / 断点续传
│   ├── common_rules.py  # 统一脱敏规则（所有脚本共享）
│   ├── entity_detector.py  # LLM 增强检测层 + 送 LLM 前最小化预脱敏
│   ├── llm_client.py    # 多模型 LLM 客户端
│   ├── llm_egress.py    # LLM 出网端点守卫（内网投产合规）
│   ├── llm_premask.py   # 送 LLM 前预脱敏 CLI（等长掩码）
│   ├── endpoint_check.py # Agent 端点合规自检 CLI
│   ├── degradation.py   # 降级事件台账（审计链三处呈现）
│   ├── manifest.py      # 脱敏清单与报告生成
│   ├── prompts.py       # LLM Prompt 模板
│   ├── doctor.py        # 装载后安装自检（六组检查 / 退出码门禁）
│   ├── build_package.py # 分发包构建（zip + sha256 + manifest）
│   ├── redact_word.py   # Word 脱敏
│   ├── redact_excel.py  # Excel 脱敏
│   ├── redact_ppt.py    # PPT 脱敏
│   ├── redact_pdf.py    # PDF 脱敏
│   └── redact_image.py  # 图片脱敏
├── references/          # 脱敏规则与规格说明（随包交付）
├── docs/                # 项目文档（不随分发包交付）
│   ├── 技术架构文档.md
│   ├── 项目实施手册.md
│   └── 内网部署指南.md  # 内网投产部署手册
├── tests/               # 单元测试
└── README.md
```

## 已知限制（交付前必读）

| 限制项 | 当前行为 | 如需覆盖 |
|---|---|---|
| **银行卡号 / 银行账号**：最终产物**不脱敏**（标准版口径） | 16-19 位纯数字长串在输出文档中保持原文；仅「送 LLM 前」做等长掩码（出网前遮罩、产物保留） | `scripts/config.json` 置 `enable_bank_card: true`；开启后仅脱敏「账号/账户/卡号/银行卡/借记卡/信用卡」等关键词后的 16-19 位数字，**无上下文的裸数字长串仍不脱敏** |
| 送 LLM 前的等长掩码仅覆盖唯一标识 | 身份证 / 银行卡 / 手机 / 固话 / 邮箱 | 扩掩码面需改 `entity_detector.pre_redact_for_llm` |
| 银行 Logo 检测依赖启发式规则 | 颜色均匀度 / 边缘密度判定，可能漏检 | 人工复查，或按 `SKILL.md` §六 的策略调整 |

> **口径追溯（#46）**：#46「补充 G2 红线敏感信息脱敏规则（手机号/身份证/银行卡号）」以
> 「银行卡号需脱敏」立案并关闭；随后 #84「改进 1」按「与标准版口径统一（方案 b）」移除了
> 银行卡号规则与 `REDACTION_LABELS["BANK_CARD"]` 条目，但**未在 #46 留下口径变更说明**。
> 本节即 #98 的补记：**当前口径 = 最终产物不脱敏银行卡号**；若客户以 #46 为验收依据，
> 请按上表启用 `enable_bank_card`，而非按 #46 原文判定能力缺失。

## 常见问题

**Q: tesseract 未找到？**
```bash
# macOS
brew install tesseract tesseract-lang
# Linux
sudo apt install tesseract-ocr tesseract-ocr-chi-sim
# Windows: 下载 https://github.com/UB-Mannheim/tesseract/wiki
```

**Q: LLM 调用失败？**
先确认 `scripts/config.json` 中 `llm.enabled` 是否为 `true`（默认 `false`）、
`base_url` 是否指向内网端点、`api_key` 是否正确。公网端点会被出网守卫直接拒绝。
若由 Agent 直接执行脚本，LLM 能力由 Agent 侧提供，本包不管理凭据。

**Q: .doc 文件无法处理？**
需要安装 LibreOffice：
```bash
# macOS
brew install --cask libreoffice
# Linux
sudo apt install libreoffice
```
Windows 用户也可从 https://www.libreoffice.org/ 下载安装。

> **v1.3.2 起安全策略变更**：环境未安装 LibreOffice 时，`.doc` 文件将**直接报错终止、不生成任何输出文件**（旧版本仅告警）。这是为了防止"输出文件名带'脱敏'但内容未脱敏"的假脱敏泄漏。也可先在 Word/WPS 中将文件**另存为 .docx** 再处理。出现该报错时，原文件须按未脱敏文件管理。

**Q: 脱敏后格式丢失？**
Word/Excel/PPT 脚本直接操作 XML，不会调用 python-docx/pptx 的保存方法，格式完整保留。

**Q: OpenClaw 任务运行时被中断？**
桌面应用配置中设置 `agents.defaults.timeoutSeconds: 300`（5分钟），防止长任务被中断。

## License

MIT License（见 `LICENSE`，含第三方组件与数据许可说明）

---

## 修订记录（与 GitHub 下载版本的差异）

| 项目 | GitHub v1.0.0 | 本地 v1.2.0 | 说明 |
|------|-------------|------------|------|
| 姓名检测 | 单规则（硬编码字池） | 三规则（Rule A + Rule B + Rule C）| Rule C 支持"组长：樊霖副组长"等角色词+单字名场景 |
| name_pool | 119 字，含误脱敏字 | 154 字，干净版 | 移除 `行/为/业/务/支` 等常见字 |
| 分行/支行后缀 | 无保留 | `_branch_repl` 保留后缀 | `长汀支行` → `XX支行` |
| DATE 后处理 | 无 | Post-processing 纠正 | `应为YYYY年MM月DD日` → `应为XXXX年XX月XX日` |
| 密码脱敏 | 无 | 新增模式 | `密码456456` → `******` |
| IP 地址脱敏 | 无 | 新增模式 | `192.168.x.x` → `X.X.X.X` |
| LLM timeout | 120s | 300s | 防止大文档超时 |
| 固定电话 | 启用 | 启用（全遮 `0XX-XXXXXXXX`）| R-D 社区决策，防号码反查 |
| 组织名 ORG | 启用 | 启用（`org_suffixes` 驱动）| 按后缀精确匹配 |
| 银行卡号 | 启用 | 禁用 | 误脱敏风险高（易误伤账号/订单号）|
| 技术文档 | v1.0.0 | v1.2.0 新增Rule C + Issue 13.5/13.6/13.7 | Word XML腐败修复、DOC转换比对、XXX模糊匹配 |
| 实施手册 | v1.0.0 | v1.2.0 新增Rule C说明 + 修订记录 | 三规则体系说明 |
| Word XML处理 | 潜在文本堆积bug | v1.2.0 修复 | LLM+regex双加工问题导致w:t节点文本错位 |
| DOC比对 | 基础解码（乱码） | LibreOffice转换+模糊匹配 | Issue 13.6/13.7 修复 |
| XXX比对 | 精确位置set匹配 | 上下文签名模糊匹配 | 对文本结构变化更鲁棒 |
