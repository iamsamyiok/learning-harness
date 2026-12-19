# 新手教程（简体中文）

这份教程假设你**完全没有用过命令行 Agent 框架**。照着做，大约 10 分钟，你会得到：一个能执行文件任务、会提出学习候选、由自动学习合同准入经验、无需人工审批的本地 Agent。

[English tutorial](tutorial.md)

---

## 0. 你需要准备什么

| 需要 | 说明 |
|---|---|
| Python 3.11 或更新 | [python.org](https://www.python.org/downloads/) 下载安装。Windows 安装时请勾选 **Add python.exe to PATH** |
| 一把免费的 API Key | 二选一：魔搭 ModelScope 或 OpenRouter（下面讲怎么拿） |
| 一个放 Agent 工作文件的文件夹 | 例如 `D:\agent-workspace`，Agent 只能读写这个文件夹 |

检查 Python 是否装好——打开终端，输入：

```bash
python --version
```

显示 `Python 3.11.x` 或更高即可。

<details>
<summary>终端怎么打开？</summary>

- **Windows**：按 `Win + R`，输入 `cmd` 回车（或者 `powershell`）。
- **macOS**：打开「终端」(Terminal)。
- **Linux**：打开你的终端模拟器。
</details>

## 1. 拿一把免费 Key（二选一）

| 渠道 | 怎么拿 Key | 适合谁 |
|---|---|---|
| **魔搭 ModelScope** | 打开 [modelscope.cn](https://modelscope.cn) → 注册/登录 → 右上角头像/账号菜单 → **访问令牌 (Access Token)** → 新建并复制 | 国内访问快 |
| **OpenRouter** | 打开 [openrouter.ai](https://openrouter.ai) → 注册 → 右上角头像 → **Keys** → **Create Key** → 复制 | 有很多免费模型可选 |

> Key 相当于密码。只粘贴进本程序的配置向导，不要发到聊天群或论坛。
> 免费额度会用完；用完时程序会明确告诉你「额度不足」，而不是一直卡着。

## 2. 下载并安装

**方式 A：Windows 免安装版（推荐，不需要 Python）**

1. 打开 [Releases 页面](https://github.com/iamsamyiok/learning-harness/releases/latest)，下载 `learning-harness-…-win-x64.zip`。
2. 解压到一个固定文件夹（例如 `D:\learning-harness`）。不要直接在压缩包里运行。
3. 双击 **`1-配置向导.bat`**。如果 Windows 提示「已保护你的电脑」，点 **更多信息** → **仍要运行**（这个程序没有数字签名，见下文说明）。向导怎么填见第 3 步。
4. 之后跑任务：在该文件夹里按住 `Shift` 点右键 →「在此处打开 Powershell 窗口」，把本教程里的 `learning-harness` 换成 `.\learning-harness.exe`。
5. 网页界面：双击 **`2-启动网页界面.bat`**。

程序每次启动需要 1–3 秒（单文件要先自解压），属正常现象。杀毒软件如果误报，请改用方式 B。

为什么会有「已保护你的电脑」提示：Windows 对从网上下载、且没有数字签名的程序都会这样提醒。代码签名证书需要购买，这个个人开源项目没有。安装包是从公开源码构建的，你也可以用方式 B 自己从源码安装。

**方式 B：从源码安装（Windows / macOS / Linux）**

在终端里逐行执行（`#` 后面是说明，不用输入）：

```bash
git clone https://github.com/iamsamyiok/learning-harness.git   # 下载源码
cd learning-harness                                              # 进入目录
python -m venv .venv                                             # 创建独立的 Python 环境
```

激活这个环境：

**Windows（cmd）**

```bat
.venv\Scripts\activate
```

**Windows（PowerShell）**

```powershell
.\.venv\Scripts\Activate.ps1
```

**macOS / Linux**

```bash
source .venv/bin/activate
```

激活成功后，命令行最前面会出现 `(.venv)`。然后安装：

```bash
python -m pip install .
learning-harness --version        # 应显示 learning-harness 0.1.1（或更新的版本号）
```

<details>
<summary>没有 git？／ PowerShell 提示「禁止运行脚本」？</summary>

**没有 git**：打开仓库页面 → 绿色 **Code** 按钮 → **Download ZIP** → 解压 → `cd` 进入解压后的目录。

**PowerShell 禁止运行脚本**：最简单的办法是不激活，直接用完整路径调用程序，把后文的 `learning-harness` 全部换成 `.venv\Scripts\learning-harness.exe`。或者改用 cmd。
</details>

## 3. 配置（只需做一次）

> 用免安装版的话，双击 `1-配置向导.bat` 进入的就是同一个向导，下面的说明同样适用；命令行版用下面的命令启动它。

```bash
learning-harness setup
```

你会看到：

```text
═══ learning-harness 配置向导 ═══
两个渠道都免费, 选一个即可。密钥只写入本机 keys.env, 不会出现在配置文件或日志里。

  1) ModelScope 魔搭(有免费额度)
  2) OpenRouter(免费模型池)
  3) 自定义 OpenAI 兼容接口
选择 [1/2/3, 回车=1]:
```

1. **选渠道**：输入 `1` 或 `2`，回车。
2. **拿 Key 的地址**：程序会打印一行「获取地址」，告诉你去哪里拿 Key。
3. **粘贴 Key**：提示「粘贴 API Key(输入不回显):」时粘贴并回车。**屏幕上不会显示任何字符，这是正常的**（防止别人看到）。
4. **工作区**：提示「授权工作区目录」时，输入第 0 步准备好的文件夹路径（例如 `D:\agent-workspace`），回车。Agent 只能读写这个文件夹。
5. 配置结束会自动体检（`doctor`）。看到 `═══ 一切正常 ═══` 就成功了。

体检长这样：

```text
═══ learning-harness doctor ═══
  ✓ 从 keys.env 加载了 1 个密钥: OPENROUTER_API_KEY
  ✓ [openrouter] nvidia/nemotron-3-ultra-550b-a55b:free @ https://openrouter.ai/api/v1 — HTTP 200 (1018 ms)
  ✓ [openrouter] 实际对话测试 — 可以正常回答 (1215 ms)
  ✓ 工作区可读写: …\ws
  ✓ 数据目录: …\data (学习模式 contract · 试用记忆 0 · active 记忆 0 · 待审 0)
═══ 一切正常 ═══
```

注意第三行「实际对话测试」：程序真的发了一次极小的对话请求。因为「能连上」不代表「能回答」——额度用完时前者照样成功。

以后随时可以再体检：`learning-harness doctor`。

## 4. 跑第一个任务

最省事的路径（不用手写验收 JSON）：`learning-harness quickstart` 会打印 5 分钟跑通第一个 `verified_success` 任务的全部步骤；`learning-harness quickstart --write ./lh-quickstart` 写出示例任务包，然后照它打印的第 4 步命令跑即可。看到 `verified_success` 才算真的跑通。

或者手动跑下面这条（把这一整行复制到终端，回车（Windows 的 cmd 用 `^` 续行；这里写成一行最省事）：

```bash
learning-harness run "在工作区创建 hello.md，内容为一行文字 hello learning harness，然后读出来确认" --acceptance "{\"file_exists\": {\"path\": \"hello.md\"}, \"file_contains\": {\"path\": \"hello.md\", \"text\": \"hello learning harness\"}}" --task-type file_task
```

三个部分的意思：

| 部分 | 作用 |
|---|---|
| 引号里的中文 | 任务目标 |
| `--acceptance …` | **验收标准**：任务到底做没做成，由它用确定性规则检查，而不是听模型自己说 |
| `--task-type file_task` | 任务类型。Agent 之后学到的经验会标注「适用于哪类任务」，靠它匹配 |

这是 OpenRouter 免费模型上的真实输出：

```text
运行 run_3330aac22e5f4e9d849b · 状态 done · 验收 verified_success (确定性验收通过)
轮数 3 · 工具调用 2 · 模型调用 3 · 耗时 10.7s · 注入记忆 0 条
  ✓ file_exists: hello.md 存在
  ✓ file_contains: hello.md 包含 'hello learning harness'
产物: hello.md
Created hello.md with content 'hello learning harness' and confirmed by reading it back. …
反思: learning_value=none · 没有产生可登记的候选
```

怎么读：

- **状态 done**：任务正常结束。
- **验收 verified_success**：每一条验收标准都真实通过了（下面两行 ✓）。如果不写 `--acceptance`，这里会显示 **unverified（未提供验收标准 → 仅为模型自述）**。
- **轮数 / 工具调用 / 模型调用**：这次任务用了多少资源。
- **注入记忆 0 条**：目前记忆库是空的，所以没有可参考的经验。
- **反思**：任务结束后，程序让模型回顾这次过程，看有没有值得记住的东西。这里它老实说「没什么可学的」。

去你指定的工作区文件夹看一眼，`hello.md` 已经在那里了。

## 5. 让它真的学到一条经验

简单的任务学不到东西。跑一个**多步骤**任务（先看目录、再写文件、再读回）：

```bash
learning-harness run "在 notes/ 目录下新建 plan.md：先看一眼目录结构，再写入两条计划（每条以 - 开头），最后读回确认。" --acceptance "{\"file_exists\": {\"path\": \"notes/plan.md\"}}" --task-type file_task
```

这一次结尾可能变成：

```text
反思: learning_value=medium · 1 条经验已按学习合同进入试用期(无需审批)
  · [monitored] write_file creates parent directories automatically (CONTRACT_OK)
下一步: learning-harness proposals 查看自动决定 · learning-harness memory 查看试用记忆
```

它发现了一条规律（「写文件时会自动创建父目录」），候选通过了自动学习合同（验收通过、证据真实、范围具体、低风险），已进入**试用期**——不需要你批准。来看自动决定的细节：

```bash
learning-harness proposals
```

```text
prop_998c647816aa4674bec0  [approved] rule  证据 E1
  合同决定: publish_trial 原因码 CONTRACT_OK — 满足自动学习合同, 进入试用期
  标题: write_file creates parent directories automatically
  内容: When using workspace.write_file with a path that includes non-existent parent directories, …
  适用范围: {"task_types": ["file_task"], "tools": ["workspace.write_file", …]}
  证据引用: step_11, step_19 · 来源运行: run_cfd5c9d7ffb54b959ebd
  反例: ['If the path contains invalid characters or exceeds filesystem limits, creation may still fail. …']
```

| 字段 | 含义 |
|---|---|
| `[approved]` + `CONTRACT_OK` | 合同已自动准入试用期（`monitored`）；被拒绝的会显示原因码 |
| `证据 E1` | 这条经验只来自**一次**运行。E1 是单次运行的上限，模型不能自己往上抬 |
| `适用范围` | 只对这类任务、这些工具有参考价值 |
| `证据引用` | 这条经验基于轨迹里的哪几步。如果模型编造了不存在的编号，这条候选会被直接拒绝 |
| `反例` | 模型自己列出的「这条经验可能不成立的情况」 |

试用记忆有注入上限和有效期：重复已验证成功会自动晋级为正式记忆，出现回归会自动回滚，试用耗尽或到期会自动退役。你不需要做任何事；想手动干预时仍可用 `learning-harness rollback <记忆id> --reason "原因"`。

```bash
learning-harness memory          # 看看它学到了什么(试用 monitored / 正式 active)
```

## 6. 看到经验被用上

再跑一个同类任务（**同样的 `--task-type file_task`**）：

```bash
learning-harness run "在 docs/ 目录下新建 guide.md：先看一眼目录结构，再写入两行说明（每行以 - 开头），最后读回确认。" --acceptance "{\"file_exists\": {\"path\": \"docs/guide.md\"}}" --task-type file_task --no-learn
```

```text
运行 run_201a059d5c22495abdd4 · 状态 done · 验收 verified_success (确定性验收通过)
轮数 4 · 工具调用 3 · 模型调用 4 · 耗时 17.6s · 注入记忆 1 条
```

**注入记忆 1 条**——合同准入的那条试用经验，这次按相关性作为参考交给了模型。

两点需要诚实说明：

1. 这次并没有少走步骤，因为任务本身就要求「先看一眼目录」。**注入 ≠ 使用 ≠ 有效**。
2. 如果换了任务类型，比如 `--task-type data_analysis`，这条经验不适用，会显示：
   ```text
   注入记忆 0 条  [未注入: 适用范围不符 1 条]
     提示: 这些经验限定了适用范围。用 --task-type <类型> 声明任务类型, …
   ```

## 7. 改主意了怎么办

| 你想要 | 命令 |
|---|---|
| 紧急撤销一条候选的发布（记忆停止注入，历史保留） | `learning-harness revoke <候选id> --reason "原因"` |
| 回滚某条记忆 | `learning-harness rollback <记忆id> --reason "原因"` |
| 让某条记忆先停用、但不删除 | `learning-harness retire <记忆id>` |
| 看某次运行的完整过程（每一步事件） | `learning-harness show <运行id>` |
| 看所有运行记录 | `learning-harness runs` |

## 8. 网页界面（可选）

```bash
learning-harness serve
```

浏览器打开 [http://127.0.0.1:8765](http://127.0.0.1:8765)。四个标签页：

- **新建任务**：填目标、验收标准（JSON）、任务类型，点「运行」。
- **运行记录**：每次运行的状态；点运行编号可看完整事件时间线。
- **学习候选**：合同决定与原因码（撤销为紧急手动干预）。
- **记忆库**：回滚 / 退役。

界面只在本机可访问（只监听 `127.0.0.1`）。按 `Ctrl + C` 停止。

## 9. 常用命令速查

| 命令 | 作用 |
|---|---|
| `learning-harness doctor` | 自检 |
| `learning-harness -p "你的任务"` | `run` 的快捷方式 |
| `learning-harness run "任务" --json` | 输出 JSON（给程序读） |
| `learning-harness resume <运行id> --answer "回答"` | Agent 中途向你提问时，回答后继续 |
| `learning-harness proposals --all` | 全部候选及其合同决定 |
| `learning-harness benchmark --tasks benchmarks/benchmark_tasks_hard.json --runs 5` | 用更难的种子任务集测量「有没有记忆」到底差多少 |

## 10. 文件都在哪

```text
C:\Users\<你>\.learning-harness\        （macOS / Linux: ~/.learning-harness/）
├── config.json     配置（不含密钥）
├── keys.env        你的 API 密钥 —— 不要分享这个文件
└── data\
    └── harness.db  所有运行记录、候选、记忆（一个 SQLite 数据库）
```

想彻底重来：关闭程序，删除整个 `.learning-harness` 文件夹，再运行一次 `learning-harness setup`。
卸载：删除 `.learning-harness` 文件夹和 `learning-harness` 源码目录即可。

## 11. 遇到问题

| 现象 | 原因 | 怎么办 |
|---|---|---|
| `'python' 不是内部或外部命令` | Python 没装或没加入 PATH | 重新安装 Python，勾选 **Add python.exe to PATH**，重开终端 |
| `找不到 learning-harness` | 虚拟环境没激活 | 回到第 2 步执行激活命令，或用完整路径 `.venv\Scripts\learning-harness.exe` |
| 粘贴 Key 后屏幕没反应 | 输入不回显是设计如此 | 直接回车 |
| `MODEL_QUOTA_EXHAUSTED … 额度不足` | 这个渠道的免费额度用完了 | **重试没用**。换渠道：`learning-harness setup --preset openrouter`（或 `modelscope`），或第二天再试 |
| `MODEL_RATE_LIMIT … 限速` | 请求太频繁 | 程序会自动退避重试；仍失败就等一分钟再试 |
| `MODEL_AUTH_ERROR … 认证/权限被拒` | Key 不对或过期 | 重新运行 `learning-harness setup` |
| `未找到密钥 …` | `keys.env` 被删了 | 重新运行 `learning-harness setup` |
| 验收显示 `unverified` | 没给 `--acceptance` | 加上验收标准（见第 4 步） |
| `注入记忆 0 条 [未注入: 适用范围不符]` | 经验限定了任务类型，而任务类型对不上 | 运行时加上对应的 `--task-type` |
| 状态 `waiting_user` | Agent 向你提问了 | `learning-harness resume <运行id> --answer "你的回答"` |
| 模型输出不是合法 JSON | 模型没按格式回答 | 程序会自动纠正一次；仍失败则换一个指令遵循更好的模型 |

## 12. 它不能做什么（v0.1.1）

- **shell 命令（v0.2 新增）走审批闸**。`shell.run` 可在工作区里执行命令（构建、脚本、查系统信息）。默认 `dangerous` 策略下每次执行都要你确认；子进程环境不含任何密钥；`rm -rf` 类危险模式直接拦。
- **合同准入 ≠ 证明有效**。准入只是满足规则并进入有上限的试用期；是否真的有帮助，要靠重复已验证成功和 `benchmark` 实验。第一次公开实验（30 对样本）里，有没有记忆都是全部通过——任务对这个模型太简单，测不出差异，程序会把这种情况报告为「天花板」，而不是算成功或失败。详见 [benchmark-results.md](benchmark-results.md)（英文）。
- **界面文字只有中文**（提示词和行动协议与语言无关）。

更多：[README](../README.zh-CN.md) · [实现状态明细](implementation-status.md) · [架构说明](architecture.md)
