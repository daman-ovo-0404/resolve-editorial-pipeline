# resolve-editorial-pipeline

[![License: MITNC-1.0](https://img.shields.io/badge/License-MITNC--1.0-red.svg)](LICENSE)

把多机位实拍素材和叙事脚本，做成**达芬奇（DaVinci Resolve）原生可编辑时间线**——把多机位只读索引、声明式建线、多轮反馈沉淀出的剪辑与包装标准、以及分层导出质检串成一套本地工作流。

`resolve-editorial-pipeline`（短命令：`rep`）既是一个本地 Python CLI，也自带可直接装进 Codex、Claude Code、Cursor、Cindy 的 [AI Agent Skill](skill/resolve-editorial-pipeline/SKILL.md)。它和 [batch-shorts-pipeline](https://github.com/daman-ovo-0404/batch-shorts-pipeline)（FFmpeg 批量冲榜短视频）正好互补：一个管**批量快出**，这套管**强叙事、多机位、多轮精剪的达芬奇原生工程**。

[English](README.md) · [终版剪辑与包装标准](skill/resolve-editorial-pipeline/references/02-editorial-craft-standards.md) · [达芬奇建线契约](skill/resolve-editorial-pipeline/references/03-resolve-plan-and-build.md) · [反馈修订与分层验收](skill/resolve-editorial-pipeline/references/04-revision-loop-and-qa.md)

---

## 为什么做这套工作流

市面上包装 DaVinci Resolve MCP 的工具不少，大多只暴露了“动一下播放头、读个属性”的零散接口。真拿 AI 搭档去剪一支多机位实拍叙事片、连着改十几轮反馈时，卡住你的往往不是调不通接口，而是这三件事：

- **多机位素材盘一上来就很乱**：59.94 帧 A 机、29.97 帧 B 机、`.LRF` 代理文件、双单声道相同音轨、带静音通道的录机 WAV 全混在一起。直接全扫既会被代理污染检索，又会拿重复或静音声道白烧转写时间。
- **Resolve Scripting API 的暗坑极多**：混合帧率 `endFrame` 是排除末端的；非零相机掉帧时间码（Drop-Frame TC）会让普通帧号接口舍入错 1 帧；音频非零入点会被 SDK 量化偏约 96 个样本；静帧追加无视请求时长；`timeline.duplicate()` 还会静默切走当前时间线指针。
- **AI 初剪难看，通常不是语法错，而是审美和剪辑习惯错**：人物定格糊一块大黑板挡住现场；画面上的评论还没看完，人物就急着开口回应；画面已经做了大字包装，下面还叠一层普通字幕；没听原声就凭 Whisper 波形空隙擅自重剪配音；缺实拍素材时拿相似空镜硬凑事实。

`resolve-editorial-pipeline` 把“该由代码死守的工程护栏”和“经过多轮反馈验证的终版剪辑标准”拆开落地：

- **多机位只读盘点与增量联合检索（`rep intake` / `index` / `search`）**：`.LRF` 代理只核验关联、不进向量检索；所有音轨按声道拆成 16 kHz PCM，自动跳过纯数字静音、合并逐样本一致的重复声道；生成带时间码的联系表和离线 `review.html`；后续补拍素材单独建库，和主库联合检索，绝不覆写旧索引。
- **离线先验、再进达芬奇建线（`rep validate-plan` / `build-timeline`）**：不连 Resolve 就能离线校验文件、混合帧率有理数算术（`59.94 -> 29.97`）、48 kHz 零入点预裁 WAV、透明包装 Alpha 通道、同轨重叠与显式留空占位（`placeholder`）。真正执行时永远建一条**全新唯一时间线**，不碰旧线和工程全局设置，建完逐轨逐项回读，保存并自动导出带 SHA-256 的 `.drp` 备份。
- **把“反馈后才变好”的终版标准前置写进第一版**：内置 Skill 把实拍叙事片最容易翻车的点直接写成开工准则——信息阅读时窗、真实步骤动作链、保留现场的精细分层人物定格、相机实拍与图文包装严格分轨防抖/套 LUT、字幕独立属性隔离（白字留阴影、黑字关柔化阴影防发虚）、默认保留确认原声、以及录屏隐私脱敏。
- **分层导出质检（`rep audit-export`）**：自动跑完整 FFmpeg `-xerror` 解码、帧数核对、EBU R128 响度/真峰值、黑帧检测与原声对比，同时明确把“技术解码通过”和“1× 原速人工听看 / 审核通过 / 正式发布”彻底分开。

```mermaid
flowchart LR
  Script[已有脚本 / 准稿版本] --> Plan[JSON 剪辑计划 + 终版剪辑标准]
  Raw[只读多机位原片] --> Intake[rep intake<br/>代理关联 + 声道去重 + 联系表]
  Intake --> Index[可选：rep index / search<br/>画面/对白分开索引与补库联查]
  Intake --> Plan
  Index --> Plan

  Plan --> Validate[rep validate-plan<br/>离线帧算术与素材校验]
  Validate --> Build[rep build-timeline --execute<br/>新建达芬奇时间线 + DRP 备份]
  Build --> Revise[Resolve / Fusion / AE 多轮反馈修订]
  Revise --> Audit[rep audit-export<br/>全解码 + 响度 + 原声核验]
```

---

## 工作流起点与输入

这套工作流从 **「已有脚本 + 已拍完的多机位原片」** 切入，刻意不做拍摄前的选题脑暴、创意发散或拍摄通告单。

开工前准备 4 样东西即可：

1. **只读多机位原片根目录（`--source`）**：相机原片（`.mp4`、`.mov`、`.mxf` 等）、可选 `.LRF` 代理、独立录机音频和图片（如果素材分批拷盘，可附带记录文件列表和 SHA-256 的 `--manifest`）。
2. **已有脚本 / 准稿（标明版本）**：用来拆解叙事节点、回原片核实每个镜头到底拍到了什么、并把缺素材的位置显式标为留空占位。
3. **交付规格**：目标画幅、时间线帧率（默认按 4K `30000/1001` / `29.97 fps` 校准）与起始时间码。
4. **可选的 `packaging_spec`（品牌/包装规范）**：如果项目需要角标、尾版、安全区或合规小字，在开工前挂入你自己的规范文件（仓库本身不内置任何品牌资产）。

落到命令行层面，第一步 `rep intake` 必填的只有 `--source` 和一个位于原片目录之外的 `--output`。

---

## 一分钟离线跑通示例（无需打开达芬奇）

本地装好 **Python 3.10+** 和 **FFmpeg / FFprobe**（`PATH` 可调用）。基础安装只依赖 `Pillow`，不下载任何模型权重。

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install .

# 1. 内存自检：不连 Resolve，直接验证混合帧率、掉帧 TC、零入点 WAV 与防重叠规则
rep validate-plan --self-test

# 2. 用 FFmpeg 合成一套多机位演示素材（59.94/29.97、.LRF 代理、Alpha 包装与 48k WAV）
python examples/sample-multicam/make_demo.py demo
cd demo

# 3. 只读盘点：关联代理、跳过静音通道、去重双单声道、生成联系表与 review.html
rep intake --source footage --output runs/intake --full-decode

# 4. 离线校验 plan.json（核查混合帧率算术、透明通道、WAV 声道与授权留空占位）
rep validate-plan --plan plan.json --report runs/dryrun.json

# 5. 对视频文件做一次完整解码、响度与黑帧技术质检
rep audit-export footage/CameraA/shot_01_5994.mp4 --detect-black --report runs/qa.json
```

打开 `demo/runs/intake/review.html` 就能直接浏览抽帧联系表；打开 `demo/runs/dryrun.json` 能看到精确算好的 `59.94 -> 29.97` 源帧区间（时间线 60 帧精确对应 120 个源帧）。

当你本机打开了对应的 DaVinci Resolve 工程，把同一份 `plan.json` 直接落成原生可编辑时间线：

```sh
rep build-timeline \
  --plan plan.json \
  --report runs/build.json \
  --backup-dir backups \
  --execute
```

---

## 六个核心命令

完整参数运行 `rep <命令> --help` 查看。

| 命令 | 做什么 | 主要产物 |
| :--- | :--- | :--- |
| `rep intake` | 只读扫描多机位原片，关联 `.LRF` 代理，拆多声道 PCM 去重与静音过滤，出联系表和可选 ASR | `source_catalog.json`、`contact_sheets/`、`dialogue_all.csv`、`review.html` |
| `rep index` | 通过本地多模态或 OpenAI 兼容 HTTP 向量服务，把抽帧与对白编成可校验向量库 | `vectors.npy`、`metadata.json`、`complete.json`（含 SHA-256） |
| `rep search` | 联合检索一个或多个不可变索引库（例如主拍库 + 补拍库），按画面或对白分开排序 | 标准输出 JSON 候选清单 |
| `rep validate-plan` | 离线校验达芬奇声明式剪辑计划（`--self-test` 跑内存契约自检，全程不导入 Resolve） | 离线校验报告 JSON |
| `rep build-timeline` | 在当前达芬奇工程里新建唯一时间线、配轨、设 Alpha/Marker、全轨回读、保存并导出 `.drp` | 建线回读报告 JSON + 带 SHA-256 的 `.drp` 备份 |
| `rep audit-export` | 对导出成片做全流解码、精确帧数、EBU R128 响度、黑帧扫描及与基线文件的音频比对 | `qa-audit.json`（带显式分层验收边界） |

### 可选依赖（按需安装）

```sh
python -m pip install '.[semantic]'  # numpy（用于 rep index / rep search）
python -m pip install '.[faster]'    # faster-whisper 本地转写
python -m pip install '.[mlx]'       # Apple Silicon MLX 本地转写
```

---

## 配合 AI Agent 使用（安装 Skill）

仓库内置了完整的 Agent Skill（`skill/resolve-editorial-pipeline/`），包含总控 `SKILL.md` 和四份按阶段按需读取的参考文档（多机位索引、**终版剪辑与包装标准**、达芬奇建线契约、反馈修订与分层验收）。

```sh
# Codex / Cindy（全局安装，所有剪辑伙伴和会话都能直接调）
mkdir -p ~/.agents/skills && cp -R skill/resolve-editorial-pipeline ~/.agents/skills/

# Claude Code（项目级）
mkdir -p .claude/skills && cp -R skill/resolve-editorial-pipeline .claude/skills/

# Cursor（项目级）
mkdir -p .cursor/skills && cp -R skill/resolve-editorial-pipeline .cursor/skills/
```

新开一个会话后直接说：

> “用 `resolve-editorial-pipeline` 先只读盘点 `./raw_footage`，按终版剪辑标准出一条叙事剪辑计划，离线校验通过后再进达芬奇建线。”

---

## 明确不做什么

- **不替你盲剪**：抽帧、机器转写和向量检索只用来找候选；动作起止、连续性和画面能支持什么事实，必须回源片核实。
- **不把未校准版本当成已验证**：`endFrame` 排除末端与相机 `Start TC` 读回基于 DaVinci Resolve `20.3` + `29.97 fps`（`1×`/`2×` 源帧率比）实测校准；换到其他版本或帧率比时，会先拦截提示做单镜校准小样，确认后加 `--allow-uncalibrated` 再跑。
- **不绑定任何公司视觉规范**：仓库不含任何品牌角标、字体或合规小字；具体项目把自己的 `packaging_spec` 挂进来即可。
- **技术校验不等于人工审片通过**：`rep audit-export` 只能证明视频完整解码、没丢帧、没误动音轨；交付和发布前仍必须 1× 原速从头到尾看听一遍。

---

## 开发与测试

```sh
python -m pip install -e '.[test]'
python -m pytest -q
```

测试会在临时目录用 FFmpeg 真实生成多机位素材（59.94/29.97、`.LRF` 代理、双单声道相同 PCM、静音通道、ProRes 4444 透明包装、48 kHz WAV），起一个本地 Mock 向量服务验证主库+补拍库联合检索，通过内存 Resolve SDK Mock 跑完建线全流程与异常回滚保护，并验证导出质检与防覆盖护栏。

---

## 许可证

本版本采用 [MITNC-1.0](LICENSE)。此前按 MIT 发布的版本仍按原许可证使用；第三方材料沿用各自的许可。
