# Parallel Codex Runner

[English](README.md) · 简体中文 · [快速开始](#快速开始) · [macOS](apps/macos/README.md) · [Android](apps/android/README.md) · [参与开发](CONTRIBUTING.md)

**给出一个问题，得到几份独立的回答。并排读完，挑一份继续。**

PCR 把同一个需求交给多个 Codex Agent。你可以让它们分别拟一份学习计划、分析同一份材料、起草不同风格的文案，或在各自的工作区里修改代码。每条分支都保留对话和文件，方便回看。

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="apps/macos/Documentation/answers-zh-dark.png">
  <img src="apps/macos/Documentation/answers-zh-light.png" alt="macOS 对话区。右侧列出八份阅读计划，正文展示第二份综合回答和推荐理由，下方保留待发送的追问。">
</picture>

*macOS 示例对话。右侧按名称或摘要筛选，用“对比”并排阅读两份回答。比较时可以交换左右位置，续问草稿会保留。*

<details>
<summary>查看候选回答与综合回答的并排对比</summary>

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="apps/macos/Documentation/compare-zh-dark.png">
  <img src="apps/macos/Documentation/compare-zh-light.png" alt="同一问题下并排展示两份阅读计划。两栏都能独立切换 Agent、复制和引用。">
</picture>

两侧可以独立滚动。交换左右后，每份回答仍停在刚才读到的位置。点击引用，可以带着这份回答回到原对话继续问。

</details>

## 从哪里开始

| 你想做什么 | 入口 |
| --- | --- |
| 查看多份回答、引用其中一段再追问 | [macOS 应用](apps/macos/README.md) |
| 从脚本启动一次任务 | [命令行模式](#一次性命令行模式)，先用 `--no-sync-back` 预览 |
| 从手机继续电脑上的任务 | [Android 应用](apps/android/README.md) 和 [远程服务](remote/README.zh-CN.md) |

默认启动 4 个独立 Agent，再由 2 个综合 Agent 分别吸收成功回答中的优点。可以用 `--synthesis-agents 0` 跳过综合。默认的[模型评审](#推荐机制)会解释推荐依据，也可能暂不推荐。多份回答、综合和评审都会增加模型用量。

> [!IMPORTANT]
> 在终端中直接运行 `pcr`，由你选择要采用的结果。命令行带上问题时，PCR 默认会把推荐结果的文件改动写回原目录。首次体验建议在空目录中使用下方带 `--no-sync-back` 的示例。

## 快速开始

### 运行要求

- Python 3.10 或更高版本
- 已安装并完成认证、可以通过 `codex` 调用的 [Codex CLI](https://github.com/openai/codex)
- Git，用于创建相互隔离的本地 Git 仓库
- 推荐使用 macOS 或 Linux，以获得完整的进程控制能力

### 安装和第一次提问

在源码根目录执行以下命令。虚拟环境会把这次安装与系统 Python 分开。

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install .
pcr --help
codex --version
```

先用临时目录试试两份独立回答。这个示例会调用模型并消耗额度。`--no-sync-back` 只控制 PCR 的文件回写，Agent 仍能按它获得的权限使用工具。

```bash
pcr "为每天只有十分钟的人拟一周阅读计划，说明漏掉一天后怎么办。" \
  --workspace "$(mktemp -d)" -n 2 --synthesis-agents 0 --no-sync-back
```

本地服务入口是 `pcrd`。要使用图形界面，请继续阅读 [macOS 构建和连接说明](apps/macos/README.md) 或 [Android 构建说明](apps/android/README.md)。准备修改源码时，按[开发指南](CONTRIBUTING.md)安装测试依赖。

### 启动 TUI

进入你希望 Codex 修改的项目，然后运行 PCR：

```bash
cd /path/to/project
pcr
```

在底部输入框中直接输入需求并按 `Enter`：

```text
修复失败的测试，说明根本原因，并补充回归测试。
```

提交后，PCR 会依次完成这些事情：

1. 估算本轮需要的临时磁盘空间；
2. 为每个 Agent 创建独立工作区；
3. 在所有工作区中运行同一个需求；
4. 实时显示每个 Agent 的对话和命令活动；
5. 根据配置启动相互隔离的 Agent 审核并综合候选结果；
6. 推荐一个成功结果，同时把最终选择权留给你。

需要先调整下一轮数量和并发数时，可以输入：

```text
/numofagents 8
/maxparallel 4
/synthesis 3
```

TUI 顶部的配置项也可以直接修改。

PCR 会为每个 workspace 独立记住这些 TUI 配置，包括 Agent 数量、综合 Agent
数量、执行模式、并发数、嵌套 Agent 限制、推荐策略、模型、effort、Fast 模式、
排队提问等待时间、是否回写、是否保留工作区以及当前选择的 resume 会话。配置保存在
用户的 PCR 状态目录中，不会写入项目本身；如果启动命令显式传入这些选项，则以命令行
选项为准。

## 远程客户端（实验阶段）

两个原生客户端现在都是顶层应用：

- [`apps/macos/`](apps/macos/) 是 SwiftUI 编写的 **Parallel Codex** Mac 应用；
- [`apps/android/`](apps/android/) 是 Kotlin / Compose 编写的 **Parallel Codex** Android 应用。

Python Mac 守护进程位于 `src/parallel_codex_runner_core/remote/`，共享协议、中继服务
与部署配置位于 `remote/`。配对后的手机可以切换多台 Mac、浏览 Mac 当前账户有权
访问的任意目录、管理多个 Workspace、启动 PCR 任务并选择 Agent。路径、Prompt
与响应只在 Android 和 Mac 之间解密，项目文件不会上传到中继服务。仍与有效
Mac 保持配对的手机还可以通过私有更新通道安装已签名的新版本；服务端不开放
APK 公网目录，下载必须经过登录校验和绑定设备的短时单次票据。

这部分目前是开发阶段代码，并不是已上线的托管服务。对公网开放前，必须完成
[远程安全说明](remote/SECURITY.md) 中的发布要求。安装方式与各端说明从
[PCR Remote 指南](remote/README.zh-CN.md) 开始。

## 使用 TUI

### 查看 Agent 正在做什么

Detail 区域只在有实际内容时出现。用户需求、Codex 回复、推理内容以及命令开始/结束状态都会按照真实发生顺序追加显示。为了避免界面卡顿，完整的命令输出不会塞进 Detail，但仍会记录在本轮运行产物中。

输入框为空时：

- 按 `Left` 或 `Right` 切换 Agent；
- 使用鼠标滚轮上下查看内容；
- 拖动鼠标选择文字，再按 `Ctrl-C` 复制。

Agent 完成后，标题会显示运行时间和 reasoning token 信息。当前推荐的 Agent 会带有 `★` 标记和动态彩色边框。

### 选择要保留的分支

一个常用的检查流程是：

1. 在已完成的 Agent 之间切换；
2. 对看起来不错的候选运行 `/diff`；
3. 使用 `/reject` 排除明显不合适的结果；
4. 将界面停留在你希望保留的成功 Agent 上；
5. 输入下一轮需求，或者运行 `/accept`。

`RECOMMEND_BY` 只负责给出建议，不会覆盖你的明确选择。终端界面中，继续对话、主动采用、退出或切换恢复来源，按相应操作的规则处理当前显示的成功 Agent。macOS 客户端是独立查看界面：关闭窗口、退出、更新或浏览结果都不等于确认采用，不会因此同步成果或停止其他 Agent；下次打开仍保留候选及其原采用状态，可以继续比较并选择其他 Agent。详见 [macOS 客户端约定](apps/macos/README.md#closing-the-client)。

不必等所有 Agent 全部完成。如果某个 Agent 已经给出了满意结果，你可以直接从它继续；PCR 会停止其余任务、同步当前分支，再以它的工作区和 Codex 会话为基础开始下一轮。

### 增加综合阶段

PCR 默认启动 2 个综合 Agent。可以直接修改顶部的 `SYNTHESIS_AGENTS`，也可以在提交下一条需求前调整：

```text
/synthesis 3
/synthesis off
/synthesismodel gpt-5.6-sol
/synthesiseffort ultra
/synthesisfast off
```

第一阶段的候选全部结束后，PCR 会在干净的原始工作区副本中启动 3 个相互独立的综合 Agent。它们会获得所有成功候选工作区和最终回复的路径，并被明确要求只参考、不修改这些来源。如果本轮从已有 Codex 会话继续，综合 Agent 会与第一阶段候选及 `/more` 一样继承本轮开始前的会话。用户原始需求仍作为 Codex 记录中的用户消息；PCR 会先解析该工作区当前生效的 developer instructions，再在其后追加审核与整合流程，保留用户已有配置。对于代码修改任务，综合 Agent 会比较实际实现，在自己的工作区中整合兼容的优点并运行验证；对于回答型任务，它会消除候选回答中的冲突，给出一份完整答案。

第一阶段候选仍在运行时，`SYNTHESIS_AGENTS`、`SYNTHESIS_MODEL`、`SYNTHESIS_EFFORT` 和 `SYNTHESIS_FAST` 都可以继续修改，最新值会作用于当前这一轮。综合阶段开始时，PCR 会原子锁定这组配置，避免界面看似修改成功、后台却仍使用旧值。模型、推理强度和 Fast 的可选项分别与 `MODEL`、`EFFORT` 和 `FAST` 一致。综合模型默认采用 Codex 配置，推理强度和 Fast 默认使用 `auto`；它们不会再隐式复制候选阶段的设置。

模型评审会一起比较两个阶段的有效成果。只有旧版 Token 和耗时选项优先考虑综合结果。这只影响推荐，不限制你的选择：两个阶段中的任意成功 Agent 都可以继续对话或最终采用。`/more <n>` 共享同一本轮开始前的对话基线，但功能仍然不同：它只增加普通候选，不负责审核已有结果。在第一阶段仍开放时追加的 `/more` 候选和候选重试，会直接加入本阶段并在综合前完成；如果请求发出时综合已经开始，PCR 会停止已经过期的综合 Agent，先完成新增候选，再基于完整的成功候选集合重新综合。

如果已安装的 Codex CLI 无法安全解析或注入 developer instructions，PCR 会把综合阶段标记为失败并保留第一阶段的成功候选，而不会悄悄改变消息角色。

### 控制 Codex 嵌套 Agent

PCR 的候选 Agent 与 Codex 自己创建的 Subagent 是两层不同的并行。嵌套 Agent 默认关闭，避免 4 个 PCR 候选在没有明确选择的情况下继续扩张成更多模型线程。

高级用户可以在顶部栏目中启用，也可以输入：

```text
/subagents on
/subagentslimit 8
```

`SUBAGENTS_LIMIT` 对每个 PCR Agent 分别生效，只计算它创建的嵌套 Agent，不包含该 Agent 自己的根线程。同一候选内部的嵌套 Agent 会共享这个候选的工作区。较大的限制可能有利于拆分大型任务，但也会迅速放大 Token、CPU、内存和速率限制压力。

### 审查和控制候选

| 命令 | 作用 |
| --- | --- |
| `/diff` | 显示或隐藏当前 Agent 的完整文件差异。 |
| `/accept` | 立即采用当前显示的成功 Agent。 |
| `/reject` | 将当前 Agent 移出推荐范围。 |
| `/kill [agent]` | 停止正在运行的 Agent；排队中的 Agent 仍会正常启动。 |
| `/retry [agent]` | 在全新工作区重跑失败或被停止的 Agent。 |
| `/more <n>` | 为当前问题增加更多候选。 |
| `/queue [n]` | 打开后续提问队列编辑器，并可直接定位到第 `n` 条。 |
| `/followupdelay <seconds>` | 设置排队提问自动开始前的确认时间。 |
| `/synthesis <n\|off>` | 设置尚未开始的综合阶段 Agent 数量。 |

### 管理排队中的后续提问

存在排队提问时，输入 `/queue` 即可打开编辑器。你可以从列表中选择一条提问，修改完整内容，使用箭头按钮调整执行顺序，或者将其移除。`APPLY` 会一次性应用修改；`CANCEL` 或 `Esc` 会放弃本次修改。编辑器打开时自动续接会暂停；关闭后，如果队列已经可以执行，会重新给出完整的确认时间。

顶部的 `FOLLOW_UP_DELAY` 控制这段确认时间，单位为秒，默认值为 `60`。Agent
运行期间或倒计时进行中都可以直接修改；也可以输入 `/followupdelay 15`，或在启动时
传入 `--follow-up-delay 15`。设置为 `0` 时，排队提问不再等待。确认期间切换 Agent
会从当前显示的 Agent 重新开始完整倒计时。

### 继续以前的 Codex 对话

打开 Resume 选择列表：

```text
/resume
```

可以按编号选择、加载最近一次对话，或清除选择：

```text
/resume 1
/resume latest
/resume clear
```

选中后，PCR 会先把历史对话加载到 Detail，再为每个 Agent 准备一份互相隔离的会话副本。最终只有被采用分支对应的会话会回到真实 Codex 环境。

### 使用输入历史

光标位于输入框第一行或最后一行时，按 `Up` 或 `Down` 可以浏览当前工作区和会话的历史需求。修改某条历史需求后，修改后的文本会成为最新草稿，行为与常见命令行历史一致。

### 退出

输入 `/exit`，或者在输入框为空时按 `Ctrl-C`。PCR 会立即停止仍在运行的 Agent，并执行与正常结束相同的分支确认和工作区清理。

`Ctrl-C` 会根据当前状态执行不同操作：

1. 有文本选区时复制选区；
2. 否则，输入框非空时清空输入；
3. 否则停止任务、清理并退出。

## 一次性命令行模式

不需要交互检查时，可以直接把需求写在命令行中：

```bash
pcr "修复不稳定测试并补充回归测试"
```

一次性模式默认运行 4 个候选和 2 个综合 Agent。有推荐结果时，PCR 将它同步到原始工作区，然后清理临时工作区。评审未能选出结果时，PCR 保留候选工作区，原始工作区保持不变。

常见用法：

```bash
# 运行 10 个候选，但最多同时运行 3 个
pcr "实现数据迁移" -n 10 --max-parallel 3

# 每次只运行一个候选
pcr "重构解析器" -n 4 --serial

# 先运行 6 个候选，再运行 2 个相互隔离的综合 Agent
pcr "实现数据迁移" -n 6 --synthesis-agents 2

# 允许每个 PCR Agent 最多创建 8 个 Codex 嵌套 Agent
pcr "审核整个服务" --subagents --subagents-limit 8

# 只检查结果，不修改原始工作区
pcr "调查这个问题" --no-sync-back --keep-workspaces

# 指定其他工作区，或从文件读取较长需求
pcr "更新项目文档" --workspace /path/to/project
pcr --prompt-file /tmp/prompt.txt -n 8
```

> [!NOTE]
> 下文所述的大型任务确认在 TUI 中提供。一次性模式会直接开始运行，因此处理大项目时，请将 `--runs-dir` 放在空间充足的文件系统中。

## 工作区与回写

PCR 会在目标工作区外创建本轮运行目录。系统盘中的项目统一保存到
`~/.codex_parallel_runs`；其他磁盘中的项目保存到该磁盘挂载根目录下的
`.codex_parallel_runs`。`--runs-dir` 可以覆盖这个默认位置。

```text
.codex_parallel_runs/<timestamp>/
    workspaces/
        agent_001/
        agent_002/
        ...
    meta/
        agent_001/
        agent_002/
        ...
```

每个 Agent 都有自己的工作目录和临时 `CODEX_HOME`。

### 远端环境

工作区隔离约束针对本机项目文件，不禁止用户授权的远端任务。每个候选和综合 Agent 都可以使用已有的 SSH 访问、远端命令和文件传输，在任务授权的主机与项目范围内修改代码、运行实验。不需要额外开启 PCR 模式；远端访问控制和项目自身的限制仍然有效。

远端以用户的项目结构为准，不再强制套用 PCR 时间戳和 Agent 编号目录。新方案使用用户指定或项目约定的方案文件夹，已有方案原位继续；只有实际并发写冲突时才建立必要的命名副本或 worktree，通过已有调度器或锁协调。仍有会话或作业依赖的旧执行目录不得为统一格式而搬动。

整理、移动、删除或部署操作针对真实授权目标，先核对路径、权限与在用引用。同一共享操作只有用户明确指定的执行者可以实际执行；未指定时由候选 Agent 1 执行，其他候选与综合只检查或提出建议。取得锁不代表可以重复已完成的操作，必须先核对已有完成记录；归属或完成状态不清楚时不得修改。这是注入给 Agent 的执行指引，不是操作系统沙箱，也不是任意 SSH 命令的强制去重网关。

远端任务和文件不属于本机回写与候选清理范围。采用或放弃一个候选，不会自动采用、停止或回退它在远端的工作。Agent 应在本机工作区与最终回复中记录远端主机、工作目录、任务标识和产物路径，便于核验。

### 原始工作区是 Git 仓库

PCR 会为每个 Agent 创建 detached 本地克隆，并把原始工作区当前的文件和索引状态镜像进去。每个克隆都有独立的 Git 配置、refs、分支、标签、stash、索引、对象目录和 reflog；PCR 还会移除指向原始仓库的 Git remote。在同一文件系统中，Git 会用硬链接复用不可变的已提交对象，避免重复占用其存储空间；如果无法这样做，PCR 会回退到完整本地克隆。因此，已提交文件、暂存和未暂存修改、删除内容以及未跟踪文件都可以保留，而普通的 Agent Git 命令不会直接修改原始仓库的管理数据。

采用某个 Agent 时，PCR 会先做一致性检查，把该 Agent 的 `HEAD` 和索引需要的对象导入原始仓库，再应用它的文件、索引和 `HEAD`。如果 Agent 创建了提交，原始工作区当前分支可能会前进到该提交；Agent 独有的分支、标签、stash、reflog 和本地 Git 配置不会回写。如果运行期间原始分支发生了不兼容变化，PCR 会拒绝回写，避免覆盖新的工作。

### 原始工作区不是 Git 仓库

PCR 会创建保留软链接的完整目录副本。回写能够同步删除操作：如果最终 Agent 删除了一个文件，原始工作区中的对应文件也会删除。

### 清理与保留

正常采用结果或退出后，PCR 会删除普通候选与综合 Agent 的工作区；启用 `--keep-workspaces` 时除外。运行日志、元数据和可恢复的会话状态会继续保留在本轮目录中。

只想查看运行结果、不希望修改原始工作区时，请使用 `--no-sync-back`。

## 推荐机制

默认使用 `--recommend-by model`。PCR 新开一个只读的 Codex 会话，把用户原来的要求、各份最终答复和工作区里的文字改动交给模型。追问时也会附上可读取的前文。材料会打乱顺序，用临时编号代替 Agent 身份，不附上耗时、Token 数或综合阶段信息。模型选出一份，用用户的语言简短说出理由。例如，科研和分析看证据能否支撑结论，写作看是否合题、符合读者需要，编程看改动能否解决问题，日常问答看答案是否准确、好用。

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="apps/macos/Documentation/review-dark.png">
  <img src="apps/macos/Documentation/review-light.png" width="460" alt="macOS 评审示例。推荐 Agent 1，因为它按两组实际人数算出总购买率 11%，也解释了为什么不能直接平均。可切换到推荐、重新评审或收起理由。">
</picture>

- 评审会额外调用当前配置的模型服务，可能产生费用。长答复、长差异会截取首尾。小型 Word、演示文稿和表格（DOCX、PPTX、XLSX）可提取正文或单元格内容，图片、其他二进制内容和常见凭证文件会省略。界面会提示材料有省略。评审不会运行测试，也无法核实没读到的内容。
- 只有一份有效成果时直接标明，不调用模型。没有可选成果时不推荐。如果都不合格，或材料不足以判断，模型可以说明原因，暂不推荐（`undecided`）。这和调用失败（`failed`）都会保留手选、重评的入口。一次性命令行遇到这两种情况会保留候选工作区，不回写，以状态码 2 退出。
- 评审期间可以先读结果或手动选择。macOS 和 Android 可展开理由、切换到推荐 Agent 或重新评审。终端界面用 `/review show` 查看已有结论，用 `/review` 重新比较。排除或恢复候选会更新推荐。重新评审会消耗模型额度，不会重跑 Agent。
- 全部 Agent 完成后沿用原有排队倒计时。自动续接在发送时优先采用已到达的评审结果，尚无推荐时使用第一份可续接的有效成果。用户手选的来源优先。晚到的评审不会触发重发。
- `summary.json` 的 `recommendation` 保存状态、候选数、选择、理由及省略标记。可显式选择 `reasoning_tokens` 或 `duration`。旧版 v1 保存的 Token 设置会升级为 `model`，只影响以后的运行，已经入队的消息保留原设置。

各份成果均分 96,000 个字符的材料额度。超过 512 KiB 的单个文件只记录变动，内容会省略。评审超过 45 秒，或平均每份材料不足 256 个字符时，可以手动选择或重试。这些限制只针对评审。

可运行 `PYTHONPATH=src python scripts/recommendation-smoke.py --live` 检查当前模型。脚本只用自带的五组样例，会实际调用五次模型，可能产生费用。每组都让较差的答案拥有更多 Token 和更长耗时。编程样例的两份最终答复完全相同，差别在代码文件里。

TUI 还会汇总 reasoning token 的正向增量。间隔种类过多时，只保留贡献最大的 4 项，其余合并到 `other`。

## 存储与安全

### 大型任务存储检查

TUI 创建工作区之前，PCR 会估算以下内容的总大小：

- 所有候选工作区副本；
- 复制的 Codex 状态与 Resume 数据；
- 每个 Agent 的元数据和运行预留空间。

估算超过 5 GiB 时，PCR 会询问是否继续。选择继续后，它会先检查目标文件系统的剩余空间；选择取消则不会创建工作区，也不会把本次需求写入历史。

### 安全说明

> [!CAUTION]
> 工作区隔离只能避免 Agent 修改同一个工作树。它不是容器、虚拟机或操作系统级沙箱。

- 当 Codex CLI 支持时，PCR 会请求 Full Access/绕过审批模式。
- Agent 仍然共享宿主机、网络、Codex 账户和配额。同一文件系统中的 Git 克隆可能用硬链接复用不可变的已提交对象，但可写对象和全部 Git 管理数据都彼此独立。
- 执行所需的配置与凭据会复制到 Agent 的临时目录，并在运行后清除；用于恢复对话的状态会保留在元数据中。
- Codex 嵌套 Agent 默认关闭。启用后，同一候选内的 Subagent 会共享该候选工作区，并可能成倍增加资源消耗。
- 回写包括文件删除，也可能包括最终 Agent 的提交和索引状态。
- 普通文件复制会排除 `.git`、`.codex_parallel_runs` 和 `.codex_parallel_meta`。

请只在你信任的仓库中运行可信需求。推送或发布结果前，仍应检查 `git status`、`git diff` 和最终采用的提交。

## 完整参考

<details>
<summary><strong>CLI 参数</strong></summary>

| 参数 | 说明 |
| --- | --- |
| `-n, --num-agents` | 候选数量，默认 `4`。 |
| `--synthesis-agents` | 候选完成后启动的隔离审核与综合 Agent 数量，默认 `2`；设为 `0` 可关闭。 |
| `--follow-up-delay` | 排队提问从当前 Agent 自动开始前的 TUI 确认时间，默认 `60` 秒；设为 `0` 可立即开始。 |
| `--max-parallel` | Codex 最大并发进程数。 |
| `--subagents`、`--no-subagents` | 启用或禁用 Codex 嵌套 Agent，默认禁用。 |
| `--subagents-limit` | 启用后每个 PCR Agent 最多创建的嵌套 Agent 数量，默认 `8`。 |
| `--serial` | 每次只运行一个候选。 |
| `--recommend-by` | 可选 `model`（默认）、`reasoning_tokens` 或 `duration`。 |
| `--prompt-file` | 从 UTF-8 文件读取需求。 |
| `--workspace` | 目标工作区，默认为当前目录。 |
| `--runs-dir` | 运行数据目录，必须位于工作区之外。 |
| `--codex-bin` | Codex 可执行文件，默认为 `codex`。 |
| `--model` | 指定 Codex 模型。 |
| `--effort` | 选择当前模型支持的推理强度。 |
| `--fast`、`--no-fast` | 强制使用 Fast 或 Standard；不传时继承 Codex 配置，并显示为 `AUTO (FAST)`、`AUTO (STANDARD)` 或其他已配置档位。Fast 仅对支持的模型生效，并会更快消耗 credits。 |
| `--synthesis-model` | 仅供综合 Agent 使用的模型；省略或使用 `default` 时采用 Codex 配置。 |
| `--synthesis-effort` | 仅供综合 Agent 使用的推理强度；省略或使用 `auto` 时采用该模型默认值。 |
| `--synthesis-fast`、`--no-synthesis-fast` | 强制综合 Agent 使用 Fast 或 Standard；省略时采用 Codex 配置的服务档位。 |
| `--resume` | 交互选择可恢复的 Codex 会话。 |
| `--resume-session-id` | 恢复指定会话 ID。 |
| `--resume-include-non-interactive` | 在选择器中包含 `codex exec` 会话。 |
| `--no-sync-back` | 不修改原始工作区。 |
| `--keep-workspaces` | 运行后保留候选工作区。 |

</details>

<details>
<summary><strong>全部 TUI 命令</strong></summary>

| 命令 | 说明 |
| --- | --- |
| `/help` | 显示所有 TUI 命令。 |
| `/status`、`/config` | 显示当前运行配置。 |
| `/accept` | 采用当前显示的成功 Agent。 |
| `/reject` | 将当前 Agent 排除在推荐范围外。 |
| `/retry [agent]` | 重跑失败或被停止的 Agent。 |
| `/more <n>` | 为当前问题增加候选。 |
| `/queue [n]` | 编辑、移除或调整排队提问的顺序，并可定位到第 `n` 条。 |
| `/followupdelay <seconds>` | 设置排队提问的确认时间；设为 `0` 可立即开始。 |
| `/synthesis <n\|off>` | 设置尚未开始的综合阶段 Agent 数量。 |
| `/diff` | 显示或隐藏当前 Agent 的完整 Patch。 |
| `/kill [agent]` | 停止正在运行的 Agent。 |
| `/numofagents <n>` | 设置下一轮 Agent 数量。 |
| `/maxparallel <n\|auto>` | 设置或清除并发限制。 |
| `/subagents <on\|off>` | 为下一轮启用或禁用 Codex 嵌套 Agent。 |
| `/subagentslimit <n>` | 设置每个 PCR Agent 的嵌套 Agent 数量限制。 |
| `/serial` | 串行运行 Agent。 |
| `/parallel` | 并行运行 Agent。 |
| `/recommendby <model\|duration\|reasoning_tokens>` | 设置推荐方式。 |
| `/review show` | 查看完整理由，有推荐时切换到该 Agent。 |
| `/review` | 让模型重新比较当前成果。 |
| `/model <name\|clear>` | 设置或清除模型。 |
| `/effort <auto\|level>` | 选择模型支持的推理强度。 |
| `/fast <on\|off\|auto>` | 选择 Fast、Standard 或继承 Codex 配置；`auto` 会在括号中显示继承的档位。 |
| `/synthesismodel <name\|default>` | 在综合阶段开始前设置其模型。 |
| `/synthesiseffort <auto\|level>` | 在综合阶段开始前设置其推理强度。 |
| `/synthesisfast <auto\|on\|off>` | 在综合阶段开始前设置其 Fast 模式。 |
| `/workspace <path>` | 切换目标工作区。 |
| `/runsdir <path\|clear>` | 设置或重置运行数据目录。 |
| `/codexbin <path>` | 设置 Codex 可执行文件。 |
| `/syncback <on\|off>` | 启用或禁用回写。 |
| `/keepworkspaces <on\|off>` | 启用或禁用候选工作区保留。 |
| `/promptfile <path>` | 读取并运行 UTF-8 需求文件。 |
| `/resumeinclude <on\|off>` | 包含或排除非交互会话。 |
| `/resume` | 显示可恢复的会话。 |
| `/resume <n\|session>` | 按列表编号或会话 ID 加载。 |
| `/resume latest` | 加载最近的可恢复会话。 |
| `/resume clear` | 下一轮不使用历史会话。 |
| `/clear` | 在不会丢失运行结果时清空 Detail。 |
| `/exit` | 停止活跃 Agent、清理并退出。 |

</details>

<details>
<summary><strong>键盘与鼠标</strong></summary>

| 输入 | 操作 |
| --- | --- |
| `Enter` | 提交需求或 Slash Command。 |
| `Shift-Enter` 或 `Ctrl-J` | 插入换行。 |
| 输入为空时 `Left` / `Right` | 切换 Agent。 |
| 位于首行/末行时 `Up` / `Down` | 浏览输入历史。 |
| 鼠标滚轮 | 滚动 Detail。 |
| 鼠标拖动 | 选择文字。 |
| `Ctrl-C` | 根据上下文复制、清空输入或退出。 |

</details>

## 运行产物

运行记录默认保存在 `.codex_parallel_runs/<timestamp>/` 中。

| 路径 | 内容 |
| --- | --- |
| `prompt.txt` | 发送给普通候选和综合 Agent 的原始需求。 |
| `synthesis_context.md` | 原始需求，以及成功候选工作区和回复文件的路径。 |
| `synthesis_instructions.txt` | 注入第二阶段综合 Agent 的内部 developer instructions。 |
| `summary.json` | 配置、结果、推荐、回写与清理状态。 |
| `BEST_AGENT.txt` | 本轮记录的推荐 Agent。 |
| `BEST_CODEX_SESSION.txt` | 可用时记录推荐 Agent 的 Codex 会话 ID。 |
| `FINAL_RESULT_WORKSPACE.txt` | 回写后的原始工作区路径。 |
| `reasoning_tokens.tsv` | 每个 Agent 的 token 总量与增量分布。 |
| `meta/agent_*/stdout.log` | 捕获的 Codex stdout。 |
| `meta/agent_*/stderr.log` | 捕获的 Codex stderr。 |
| `meta/agent_*/final_message.md` | Agent 最终回复。 |
| `meta/agent_*/codex_home/` | 可恢复的私有 Codex 状态。 |
| `retry_history/agent_*/` | 被后续重试替代的历史元数据。 |

## 开发

从源码根目录创建并激活虚拟环境后，使用以下命令。pytest 会在收集测试前隔离用户目录和账户变量，同时运行 pytest 和 unittest 两种测试。可以在 `python -m pytest` 后追加单个文件路径。

```bash
python -m pip install -e '.[dev]'
python scripts/generate_conversation_protocol.py --check
python -m pytest
```

[架构说明](ARCHITECTURE.md)追踪一条消息从提交到显示的过程。[开发指南](CONTRIBUTING.md)介绍客户端构建、离线实测和打包验证。安装包只在重新安装后更新。编辑源码不会替换正在运行的 Worker，已有任务仍使用启动时加载的实现。

在 macOS 上，`python scripts/test-macos-navigation.py` 用独立的临时服务实测工作区和 Agent 切换、断线重连、提问、续问和排队。回答来自本地模拟服务，全程无需模型账号。用 `python scripts/benchmark-read-paths.py --samples 9` 可单独比较长回答合并、分页、搜索和日志预览的速度。

<details>
<summary><strong>项目结构</strong></summary>

| 路径 | 职责 |
| --- | --- |
| `src/` | 可安装的 Python 运行时与 CLI 源码。 |
| `src/parallel_codex_runner.py` | 包入口与兼容导入。 |
| `src/parallel_codex_runner_core/app.py` | CLI 编排、Agent 执行、结果汇总与会话提升。 |
| `src/parallel_codex_runner_core/native_history.py` | 根据原生索引查找会话，合并重复事件并保留消息标识。 |
| `src/parallel_codex_runner_core/runtime_pinning.py` | 后台 Worker 与守护进程的模块预加载和 reload 保护。 |
| `src/parallel_codex_runner_core/synthesis.py` | 第二阶段上下文生成。 |
| `src/parallel_codex_runner_core/recommendation.py` | 独立比较成果并给出推荐理由。 |
| `src/parallel_codex_runner_core/workspace.py` | 空间估算、隔离 Git 克隆、复制、清理与回写。 |
| `src/parallel_codex_runner_core/codex_cli.py` | Codex 能力检测与命令构造。 |
| `src/parallel_codex_runner_core/codex_models.py` | 模型缓存与兼容 Effort 选择。 |
| `src/parallel_codex_runner_core/prompt_history.py` | 持久化输入历史。 |
| `src/parallel_codex_runner_core/workspace_config.py` | 按 workspace 持久化配置。 |
| `src/parallel_codex_runner_core/diffing.py` | 支持删除操作的工作区 Diff。 |
| `src/parallel_codex_runner_core/models.py` | 共享的运行和会话数据模型。 |
| `src/parallel_codex_runner_core/plugin_runtime.py` | 原生客户端共用的任务控制器。 |
| `src/parallel_codex_runner_core/plugin/` | 持久化状态、事件索引、长期 Worker IPC、存储/查询/恢复/结果模块与产物校验。 |
| `src/parallel_codex_runner_core/remote/` | 本地 `pcrd` 守护进程、IPC/事件推送、中继桥接与领域命令处理（`remote/handlers/`）。 |
| `apps/macos/` | 原生 SwiftUI / WebKit Mac 控制中心（零外部 SwiftPM 依赖）。 |
| `apps/android/` | 原生 Kotlin / Compose Android 客户端。 |
| `remote/` | 共享通信协议、中继服务、部署模板和远程功能文档。 |
| `tests/` | 回归测试。 |

</details>

## 参与贡献

提交问题或改动前，请阅读[贡献指南](CONTRIBUTING.md)。涉及账户、隐私或设备访问的问题，请按[安全说明](SECURITY.md)私下报告。

## 许可证

PCR 使用 [MIT License](LICENSE)。

macOS 应用包含 [Orca](apps/macos/OrcaConversation/LICENSE-Orca) 和 [Geist](apps/macos/OrcaConversation/OFL-Geist.txt)。打包时会一并收录对话渲染组件的许可声明。
