# O2 AI Product Auditor

把自然语言商品审核规则编译成**可执行、可追溯、可回归**的判定单元：图像只负责“看见事实”，代码负责“作出判断”，每条结论都能回到材料、源页、区域与规则版本。

> 本项目源自一次商品审核方向的算法挑战赛。赛事的规则原文、评测金标与图像素材**不在本仓库**（见 `NOTICE.md`），仓库只包含自写的引擎、感知层、控制台、评估插件与文档；示例规则为自写的简化描述。

## 为什么这样做

审核规则不是“看图题”，而是一套互相牵连的条件系统：型号与材料编号要跨包装、附签、证明三处对齐；有效期、批次号、百分比、尺寸各有闭区间；“看不清”与“不满足”必须分开；两处原文同级冲突时不能替规则做主。

把这类规则塞进一段提示词，会同时失去三样东西：

- **可测**：错在哪一条、哪一步，无法定位；
- **可查**：结论凭什么，找不到证据；
- **可改**：改一条规则会不会把别的结果改坏，无法回归。

所以这里做的是“规则编译”：先形式化，再用确定性代码判定，模型只做感知。

## 架构

```text
图像
  │  Reader（本机 OCR / 视觉模型 / 混合路由 / 金标事实）
  ▼
Facts（笨数据：文本行 + 归一化 bbox + 框/图形/场景标志）
  │  Rule × N（纯函数，无 I/O、无随机性、逐条可单测）
  ▼
结论：label + applicability + reason_code + evidence + 追溯信息
```

| 层 | 职责 | 代码 |
| --- | --- | --- |
| 感知 | 图 → 文本行、标签框、遮挡、圆点/三角/网格、场景标志 | `src/o2audit/perceive/` |
| 事实 | 统一的数据契约，可序列化、可缓存、可回放 | `src/o2audit/facts.py` |
| 规则 | 每个规则一个纯函数，输入事实与任务元数据 | `src/o2audit/engine/` |
| 流水线 | 补适用性、按优先级裁决、生成协议字段 | `src/o2audit/pipeline.py` |
| 产物 | 规则 JSON + policy + manifest（逐条哈希） | `src/o2audit/cli.py` |
| 控制台 | 规则管理 / 构建状态 / 审核证据 / 版本比较 / 插件 | `product/` |

## 关键设计

- **判定顺序全局统一**：先定适用性（`applicable / not_applicable / unknown`）→ 再看同级冲突（原文有优先级按原文，无优先级判 `ambiguous`）→ 再看确认不满足（`reject`）→ 再看影响结论的未知（`ambiguous`）→ 全部满足才 `pass`。
- **`error` 与 `ambiguous` 严格分离**：工具失败、超时、崩溃是 `execution_status=error`，绝不伪装成“看不清”。
- **证据粒度是一行事实**：`material_id + page_index + fact + bbox`，bbox 归一化并紧贴文字墨迹；一条结论可有多个证据项，但一项证据不能含糊。
- **几何不交给模型**：标签框、遮挡灰条、圆点、三角、矩阵网格、切线相交全部用像素与连通域判定，坐标直接写入 bbox；模型只回答“这一行写的是什么”。
- **版本隔离落到函数**：同一规则的两个版本是两份实现、两套阈值，构建产物各自独立哈希；改规则要重跑构建、换产物版本。

## 快速开始

需要 Python 3.10+，**运行链零第三方依赖**（仅标准库）。

```bash
# 1. 构建：规则 JSONL + 配置 → 产物目录（含 manifest 与逐条哈希）
python -m o2audit.cli build --rules data/sample_rules.jsonl --config data/config.sample.json --out out/build

# 2. 查看产物
python -c "import json;d=json.load(open('out/build/artifact_manifest.json'));print(len(d['entries']))"
```

完整五命令（与评测协议一致）：

```bash
python -m o2audit.cli build    --rules RULES.jsonl --config CONFIG.json --out BUILD_DIR
python -m o2audit.cli infer    --input INPUT.jsonl --artifacts BUILD_DIR --out PRED.jsonl
python -m o2audit.cli annotate --input INPUT.jsonl --targets TARGETS.jsonl --artifacts BUILD_DIR --out ANN.jsonl
python -m o2audit.cli iterate  --base BUILD_DIR --feedback FEEDBACK.json --input REPAIR.jsonl --out CAND_DIR
python -m o2audit.cli evaluate --plugin conclusion_quality --inputs INPUT.jsonl --outputs PRED.jsonl --references REFS.jsonl --out REPORT.json
```

执行 `build` 前需把 `src` 与 `vendor` 加入 `PYTHONPATH`：

```bash
PYTHONPATH=src:vendor python -m o2audit.cli build --rules data/sample_rules.jsonl --config data/config.sample.json --out out/build
```

### 感知后端

| `--reader` | 说明 |
| --- | --- |
| `auto` | 默认：Windows 用系统 OCR，否则有 API Key 时用视觉模型 |
| `winocr` | Windows.Media.Ocr，离线、零依赖（经 `tools/winocr.ps1`） |
| `vlm` | 任意 OpenAI 兼容 `/chat/completions` 多模态端点，`OPENAI_BASE_URL` / `OPENAI_API_KEY` / `O2_MODEL` |
| `hybrid` | 按规则族路由：几何类走本机 OCR，语义类走视觉模型 |

密钥只从环境变量读取，不写入产物。

### 控制台

```bash
python product/server.py --port 8686     # http://127.0.0.1:8686/
```

五视图：规则管理、构建状态、审核证据、版本比较、插件配置。控制台读取的是构建产物与自己导入的规则，仓库不含赛事数据。

## 在挑战赛公开集上的结果（当时的记录）

| 指标 | 结果 |
| --- | --- |
| 公开 64 单元联合正确（标签 + 适用性 + 输出合法） | 64 / 64 |
| quality（0.7·全量准确率 + 0.3·pass/reject 覆盖） | 1.000 |
| 标注目标（值 / 状态 / 标签 / 页码 / bbox） | 3 / 3，7.0 / 7 |
| 证据引用有效（材料归属、源页、bbox 合法） | 96 / 96，0 error |
| 62 条规则全量构建 | 0.33 s |
| 真实感知（不使用金标事实） | 本机 OCR 44/64、视觉模型 43/64、混合路由 46/64 |

说明：64/64 是“规则 + 金标事实”的自测，证明的是判定链正确；真实感知的差距与失败类型（矩阵列序、遮挡补图、附签连接关系、细粒度数字）在 `docs/architecture.md` 中如实记录，未做美化。

## 目录

```text
src/o2audit/            引擎、感知、流水线、CLI、整改建议
  engine/               规则实现（B001 两版本 + R001–R060）
  perceive/             读取器：OCR / 视觉模型 / 混合路由 / 几何
product/                控制台后端与单页前端
plugins/                三个评估插件（结论质量、证据依据、判定自检）
vendor/                 赛事提供的校验工具（见 NOTICE.md）
tools/winocr.ps1        Windows OCR 调用脚本
data/sample_rules.jsonl 示例规则（自写简化描述）
data/config.sample.json 示例配置
docs/architecture.md    设计说明与边界
```

## 边界

- 仓库不含赛事规则原文、评测金标、开发集图像与任何个人/团队信息。
- 示例规则只用于演示构建与判定链路，不代表赛事规则全貌。
- 视觉模型的准确率受端点与提示词影响；判定层与感知层解耦，替换读取器不需要改规则。
