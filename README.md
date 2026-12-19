# Model Council · 多模型讨论

**Codex、Claude Code 和 Antigravity（反重力）都可以主持。** 在常用的客户端安装 `council`，就能组织三方讨论、两方合作，或只请一家复核。主持端需要能在本机终端运行 Python 和外部命令。只有普通网页聊天、没有本机终端权限时，无法直接运行。

> **可以直接这样问**
>
> 用 council 组织三方讨论。每单收 100 元，渠道费 5 元，退款时渠道费不退。甲成交 12 单、全退 3 单，乙成交 10 单、全退 1 单。哪个方案留下的钱更多？什么条件一变，你会改选？

## 谁来主持

主持端自己也参加时，先单独记下初判和最有力的反对理由，再把同一份材料发给受邀方，首轮不附初判。**不用再调用主持端自己的命令行工具（CLI）。**

| 在哪里发起三方讨论 | 另外邀请谁 | `council.py` 的检查参数 |
|---|---|---|
| Codex | Claude Code、Antigravity | `check --only claude,agy` |
| Claude Code | Codex、Antigravity | `check --only codex,agy` |
| Antigravity | Codex、Claude Code | `check --only codex,claude` |

只检查要邀请的 CLI。例如，在 Codex 里说“你和 Claude 讨论一下”，按默认路径安装后，检查这一家就够了。

```bash
python3 ~/.codex/skills/council/scripts/council.py check --only claude
```

如果希望三家都从空白对话开始，可以让主持端只做比对，三家都用 CLI 新开会话作答。

> **验证范围**　macOS 上已实测三个 CLI 真实作答并接续到第二轮，也用 Codex 主持过讨论。Claude Code 和 Antigravity 主持的场景仅做过脚本名单模拟，尚未在这两个客户端里跑完主持流程。

## 快速安装

**在 Codex 里，把下面这句话发给它。**

```text
请用 $skill-installer 安装 https://github.com/Chenz0414/model-council-skill/tree/main/skills/council 里的 council 技能。装好后只检查本机可用的 CLI，告诉我哪些可以参加。不要登录、改账号或发起真实讨论。
```

**三端都可以[下载 ZIP](https://github.com/Chenz0414/model-council-skill/archive/refs/heads/main.zip) 手动安装。** 解压后，把整个 [`skills/council`](skills/council) 目录复制到主持端对应的位置。下表是复制后的最终路径，目录里应直接包含 `SKILL.md`、`agents/` 和 `scripts/`。已有同名技能时先核对来源，避免覆盖自己的版本。

| 主持端 | 本机安装位置 | 新会话里可以这样说 |
|---|---|---|
| Codex | `~/.codex/skills/council/` | “`$council` 请 Claude 和反重力一起评估这个方案。” |
| [Claude Code](https://code.claude.com/docs/en/skills) | `~/.claude/skills/council/` | “用 council 请 Codex 和反重力一起找出这个方案的风险。” |
| [Antigravity](https://antigravity.google/docs/skills/)（App 和 CLI 共用） | `~/.gemini/config/skills/council/` | “用 council 请 Codex 和 Claude 一起比较这两个方案。” |

Antigravity 只给当前项目安装时，放在项目根目录下的 `.agents/skills/council/`。`~/.gemini/antigravity-cli/skills/` 仅供 CLI 使用，App 读不到。

安装后新开会话，若技能列表还未刷新，重启客户端。其他支持 Agent Skills 的客户端也需能执行本地 Python 和外部命令，加载方式以对应客户端为准。

## 需要准备什么

脚本只用 Python 3.9+ 标准库，示例适用于 macOS、Linux 或 WSL 的 Bash 环境，Linux 和 WSL 尚未实测。只需在本机安装并登录要邀请的 CLI，受邀方无需再装 `council`。

收到链接的人使用自己的账号、订阅和额度。作者不提供模型、账号、登录信息或私人数据。实际讨论时，问题和所附材料会按邀请名单发给相应服务。可用性取决于客户端版本、地区和套餐。

| 参与者 | 可执行命令 | 使用条件 |
|---|---|---|
| Codex | `codex` | 支持 `exec`、JSON 输出和会话续接，已登录 |
| Claude Code | `claude` | 已通过 Claude 订阅登录，支持 `auth status --json`、`--safe-mode`、`--tools`、`--session-id` 和 `--resume` |
| Google Antigravity | `agy` | 已登录，支持非交互提问、计划模式和 `--conversation` |

脚本从主持端的 `PATH` 查找上表中的命令。找不到时，可用环境变量 `COUNCIL_CODEX_BIN`、`COUNCIL_CLAUDE_BIN`、`COUNCIL_AGY_BIN` 分别指定可信可执行文件的绝对路径。Claude 使用当前配置目录或你指定的 `CLAUDE_CONFIG_DIR`，不会自动改用 Anthropic API Key。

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

从仓库根目录或解压后的根目录执行。这个例子让三家都通过 CLI 作答，所以先检查三家。

```bash
TOOL=skills/council/scripts/council.py
python3 "$TOOL" check --only codex,claude,agy
```

`check` 不提交问题。它会检查程序路径、Codex 的登录状态和 Claude 的订阅登录状态。对反重力只检查 `agy` 路径，账号和额度要在实际调用时才能确认。

**以下命令会把虚构题目发送给指定服务并消耗各自额度。** 仅在已准备好并愿意发起讨论时运行。若只用两家，请同时修改 `check` 和 `ask` 的 `--only` 名单，检查范围不会自动应用到正式提问。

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
