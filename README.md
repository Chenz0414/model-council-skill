# Model Council · 多模型讨论

让 Codex、Claude Code 和 Antigravity 对同一个问题先独立判断，再围绕会改变决定的分歧交换证据。用一个 `$council` 入口就能指定三方讨论、两方合作，或只请一家复核。

> **可以直接这样问**
>
> 三方讨论一下。甲方案成交更多，乙方案退款更少。如果只看扣掉退款和渠道费后留下的钱，该选哪个？什么条件一变，你会改选？

## 快速安装

**在 Codex 里，把下面这句话发给它。**

```text
请用 $skill-installer 安装 https://github.com/Chenz0414/model-council-skill/tree/main/skills/council 里的 council 技能。装好后只检查本机可用的 CLI，告诉我哪些可以参加。不要登录、改账号或发起真实讨论。
```

也可以[下载 ZIP](https://github.com/Chenz0414/model-council-skill/archive/refs/heads/main.zip)，解压后把整个 [`skills/council`](skills/council) 目录复制到客户端的技能目录。Codex 通常是 `~/.codex/skills/council`，Claude Code 通常是 `~/.claude/skills/council`。目标位置应直接包含 `SKILL.md`、`agents/` 和 `scripts/`。已安装同名技能时先核对来源，避免覆盖自己的版本。

安装后新开一个会话，输入 `$council`。若列表还未刷新，重新启动客户端。其他支持 Agent Skills 的客户端需能执行本地 Python 和外部命令，具体加载方式以对应客户端为准。

## 需要准备什么

只准备你要邀请的参与者。比如在 Codex 中说“你和 Claude 讨论一下”，当前 Codex 可以直接参与，只需额外准备 Claude Code。想让三家全部独立作答，就需要三个 CLI 都能在本机运行。

| 参与者 | 可执行命令 | 使用条件 |
|---|---|---|
| Codex | `codex` | 支持 `exec`、JSON 输出和会话续接，已登录 |
| Claude Code | `claude` | 已通过 Claude 订阅登录，支持 `auth status --json`、`--safe-mode`、`--tools`、`--session-id` 和 `--resume` |
| Google Antigravity | `agy` | 已登录，支持非交互提问、计划模式和 `--conversation` |

调用脚本仅依赖 Python 3.9+ 标准库。适用于 macOS、Linux 或 WSL 的 Bash 环境。真实三方调用在 macOS 验证，其他环境尚未实测。各模型客户端需另行安装和登录，仓库不提供账号、模型或额度。客户端版本、地区及套餐可能影响可用性。

## 日常使用

| 你想做的事 | 直接这样说 |
|---|---|
| 做决定 | “三方讨论一下这个方案，最后给我建议和改选的条件。” |
| 只听意见 | “先分别听三家的意见，列出共识和分歧，先别追问。” |
| 定向复核 | “只请 Claude 帮我找这条规则的漏洞。” |
| 两方讨论 | “你和反重力一起看看，哪里最容易被用户误解？” |
| 发散思路 | “三方头脑风暴，给出不同路线、各自的前提和最大代价。” |

主持人保留你的原话、必要前文和例外，分清已定规则与猜测，先分别收取答案。能查证的事实先查，再把真正影响选择的争点和原句交给各方。只要首评就停，有必要才继续。三份答复引用同一份材料时，只算一个事实来源。

## 跑一遍例子

下面的命令从本仓库根目录执行。先做环境检查，这一步不提交问题。只查其中一家时，把 `--only` 后的名单换成对应命令名。

```bash
TOOL=skills/council/scripts/council.py
python3 "$TOOL" check --only codex,claude,agy
```

找不到命令时，先检查终端能否运行相应 CLI。也可以用环境变量 `COUNCIL_CODEX_BIN`、`COUNCIL_CLAUDE_BIN`、`COUNCIL_AGY_BIN` 指定自己已安装的可信可执行文件绝对路径。Claude 使用当前配置目录或用户指定的 `CLAUDE_CONFIG_DIR`，不自动改走 Anthropic API Key。检查通过只代表通过可做的预检，反重力账号与额度要在实际调用时才能确认。

**以下命令会把虚构题目发送给指定服务并消耗各自额度。** 仅在已准备好并愿意发起讨论时运行。示例完全使用命令行，直接收取三份独立答案。只有两家时，把首轮名单改成可用的两家。

```bash
umask 077
RUN="$(mktemp -d "${TMPDIR:-/tmp}/council.XXXXXXXX")"
python3 "$TOOL" ask --run "$RUN" --only codex,claude,agy --prompt-file examples/question.md
python3 "$TOOL" bundle --run "$RUN"
printf '首轮答案保存在 %s/round1/匿名汇总.md\n' "$RUN"
```

阅读首轮回复，确认参与者与问题无误。然后在同一个终端继续。

```bash
python3 "$TOOL" reply --run "$RUN" --prompt-file examples/follow-up.md
python3 "$TOOL" bundle --run "$RUN"
printf '第二轮答案保存在 %s/round2/匿名汇总.md\n' "$RUN"
```

| 虚构题目 | 可核对的计算结果 |
|---|---|
| [第一轮，甲多成交两单](examples/question.md) | 甲留下 840 元，乙留下 850 元。乙多 10 元 |
| [第二轮，纠正一条重复退款](examples/follow-up.md) | 甲变为 940 元，乙仍为 850 元。甲多 90 元。有人建议退渠道费，原规则尚未改动 |

脚本保存共同输入、各席原文、匿名稿与状态。由主持人阅读、比对和给出建议。想先隐藏来源时，先看匿名稿，比对后再读 `mapping.json`。文风、答复内容或调用回执仍可能透露来源。

## 隐私、额度和失败处理

- 选择哪几家，就会把问题和提供的上下文交给哪几家服务。只提交允许分享的材料。请勿发送密钥、未经授权的客户信息或完整私密聊天。Antigravity 的文本参数可能出现在本地进程列表中。
- CLI 会沿用自己的登录、配置和服务条款。Codex 使用只读沙箱，Claude 使用空工具集，Antigravity 使用计划模式。它们无法保证所有插件、环境信息和系统访问都被隔离。建议使用独立目录和脱敏文本。
- 运行目录内有问题、回复、会话编号等敏感内容，请保存在仓库之外。各 CLI 也可能保留自己的历史。删除运行目录不会删除各服务的记录。
- 调用失败时先看逐家状态。退出码 0 表示所请求的调用成功，3 表示部分成功，1 表示无可用结果，2 表示输入有误。遇到额度、计费、登录、超时或送达不明时不要反复重试。确认会话丢失时，Codex 或反重力可能重发该席已参与的历史内容。Claude 续接前校验订阅身份。
- 想了解主持人如何准备材料、匿名比较和处理分歧，可以直接读 [SKILL.md](skills/council/SKILL.md)。

## 本地测试

```bash
python3 -B -m unittest discover -s tests -v
```

离线测试使用模拟命令行返回，不调用真实模型。覆盖指定参与者、共同输入、会话续接、拒绝错误身份、额度不足、部分缺席和匿名汇总等情况。

本仓库暂未附开源许可证。
