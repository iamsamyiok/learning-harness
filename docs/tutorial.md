# Tutorial (English)

A step-by-step first run. The program's own messages are in Simplified Chinese; each one is translated here.

[中文教程](tutorial.zh-CN.md) · ~10 minutes.

---

## 0. Prerequisites

| You need | Notes |
|---|---|
| Python 3.11+ | [python.org](https://www.python.org/downloads/). On Windows tick **Add python.exe to PATH** |
| One free API key | ModelScope or OpenRouter (step 1) |
| A folder for the agent to work in | e.g. `D:\agent-workspace` — the agent can only read/write inside it |

Check: open a terminal and run `python --version`.

## 1. Get a free key

| Provider | Where | Good for |
|---|---|---|
| **ModelScope** | [modelscope.cn](https://modelscope.cn) → sign in → account menu → **Access Token** | Fast from mainland China |
| **OpenRouter** | [openrouter.ai](https://openrouter.ai) → sign up → avatar → **Keys** → **Create Key** | Many models, a free pool |

Treat the key like a password. Free quotas run out; the harness tells you when they do.

## 2. Install

**Option A — Windows standalone build (recommended; no Python needed).**

1. Open the [latest release](https://github.com/iamsamyiok/learning-harness/releases/latest) and download `learning-harness-…-win-x64.zip`.
2. Unzip it into a permanent folder (for example `D:\learning-harness`). Do not run it from inside the zip.
3. Double-click **`1-配置向导.bat`** (the setup wizard). If Windows says "protected your PC", click **More info → Run anyway** — the executable is unsigned (see below). What to enter in the wizard is step 3.
4. To run tasks: `Shift` + right-click inside that folder → *Open PowerShell window here*, and replace every `learning-harness` in this tutorial with `.\learning-harness.exe`.
5. Web UI: double-click **`2-启动网页界面.bat`**.

Each start takes 1–3 s (the single file unpacks itself first). If an antivirus flags it, use option B.

Why the "protected your PC" prompt: Windows shows it for any downloaded program without a digital signature, and code-signing certificates cost money this hobby project does not spend. The build comes from the public source, and you can build the same thing yourself with option B.

**Option B — from source (Windows / macOS / Linux).**

```bash
git clone https://github.com/iamsamyiok/learning-harness.git
cd learning-harness
python -m venv .venv
```

Activate it:

```bat
.venv\Scripts\activate            :: Windows (cmd)
.\.venv\Scripts\Activate.ps1      :: Windows (PowerShell)
source .venv/bin/activate         # macOS / Linux
```

```bash
python -m pip install .
learning-harness --version        # learning-harness 0.1.1 (or newer)
```

<details>
<summary>No git, or PowerShell refuses to run scripts</summary>

**No git:** repo page → **Code** → **Download ZIP** → unzip → `cd` into it.

**PowerShell script policy:** skip activation and call the executable by path instead — replace every `learning-harness` below with `.venv\Scripts\learning-harness.exe`. Or use cmd.
</details>

## 3. Configure (once)

> On the standalone build, `1-配置向导.bat` opens this same wizard; the notes below apply to it too. On a source install, start it with the command below.

```bash
learning-harness setup
```

The wizard:

```text
═══ learning-harness 配置向导 ═══                          ← setup wizard
两个渠道都免费, 选一个即可。密钥只写入本机 keys.env, …        ← "Both are free; the key is written only to local keys.env"
  1) ModelScope 魔搭(有免费额度)
  2) OpenRouter(免费模型池)
  3) 自定义 OpenAI 兼容接口                                  ← custom OpenAI-compatible endpoint
选择 [1/2/3, 回车=1]:                                       ← choose 1 / 2 / 3, Enter = 1
```

1. Choose a provider (`1` or `2`).
2. It prints where to get the key (`获取地址`).
3. At `粘贴 API Key(输入不回显):` paste the key and press Enter. **Nothing is echoed — that is intended.**
4. At `授权工作区目录` enter the workspace folder path. The agent can only touch that folder.
5. `doctor` runs automatically. `═══ 一切正常 ═══` means all good.

```text
═══ learning-harness doctor ═══
  ✓ 从 keys.env 加载了 1 个密钥: OPENROUTER_API_KEY
  ✓ [openrouter] nvidia/nemotron-3-ultra-550b-a55b:free @ https://openrouter.ai/api/v1 — HTTP 200 (1018 ms)
  ✓ [openrouter] 实际对话测试 — 可以正常回答 (1215 ms)        ← a real chat request succeeded
  ✓ 工作区可读写: …                                           ← workspace is writable
  ✓ 数据目录: … (学习模式 contract · 试用记忆 0 · active 记忆 0 · 待审 0)  ← contract mode · trial/active memories
═══ 一切正常 ═══                                              ← all good
```

The third line matters: "can list models" is not "can answer". `doctor` sends one tiny real chat request.

## 4. First task

Easiest path (no hand-written acceptance JSON): `learning-harness quickstart` prints the 5-minute path to your first `verified_success` task; `learning-harness quickstart --write ./lh-quickstart` writes the starter task pack, then run the step-4 command it prints. `verified_success` is the sign it really worked.

Or run this manually:

```bash
learning-harness run "在工作区创建 hello.md，内容为一行文字 hello learning harness，然后读出来确认" --acceptance "{\"file_exists\": {\"path\": \"hello.md\"}, \"file_contains\": {\"path\": \"hello.md\", \"text\": \"hello learning harness\"}}" --task-type file_task
```

The goal means: *create `hello.md` in the workspace with one line of text, then read it back to confirm.*

| Part | Purpose |
|---|---|
| the quoted goal | what to do |
| `--acceptance …` | **deterministic acceptance criteria** — these decide success, not the model |
| `--task-type file_task` | the task type; learned experience records which types it applies to |

Real output (OpenRouter free tier):

```text
运行 run_3330aac22e5f4e9d849b · 状态 done · 验收 verified_success (确定性验收通过)   ← run id · status · verified
轮数 3 · 工具调用 2 · 模型调用 3 · 耗时 10.7s · 注入记忆 0 条                      ← 3 turns · 2 tool calls · 10.7 s · 0 memories injected
  ✓ file_exists: hello.md 存在
  ✓ file_contains: hello.md 包含 'hello learning harness'
产物: hello.md                                                                  ← artifacts
Created hello.md …                                                             ← the agent's reply
反思: learning_value=none · 没有产生可登记的候选                                 ← reflection: nothing worth learning
```

Without `--acceptance` the verdict line reads `unverified (未提供验收标准 → 仅为模型自述)` — "model's word only".

## 5. Make it learn something

Simple tasks have nothing to teach. Run a multi-step one (list, write, read back):

```bash
learning-harness run "在 notes/ 目录下新建 plan.md：先看一眼目录结构，再写入两条计划（每条以 - 开头），最后读回确认。" --acceptance "{\"file_exists\": {\"path\": \"notes/plan.md\"}}" --task-type file_task
```

This time the end may read:

```text
反思: learning_value=medium · 1 条经验已按学习合同进入试用期(无需审批)
  · [monitored] write_file creates parent directories automatically (CONTRACT_OK)
下一步: learning-harness proposals 查看自动决定 · learning-harness memory 查看试用记忆
```

The candidate passed the automatic contract (verified run, real evidence, specific scope, low risk) and entered a **trial period** — no approval from you was needed or waited for. Inspect the decision:

```bash
learning-harness proposals
```

```text
prop_998c647816aa4674bec0  [approved] rule  证据 E1
  合同决定: publish_trial 原因码 CONTRACT_OK — 满足自动学习合同, 进入试用期
  标题: write_file creates parent directories automatically                    ← title
  内容: When using workspace.write_file with a path that includes …            ← the rule
  适用范围: {"task_types": ["file_task"], "tools": [...]}                     ← scope
  证据引用: step_11, step_19 · 来源运行: run_cfd5c9d7ffb54b959ebd               ← evidence refs · source run
  反例: ['If the path contains invalid characters … creation may still fail.']  ← counterexamples
```

- `证据 E1` — based on a single run. E1 is the ceiling for one run; the model cannot raise it.
- `证据引用` — the trajectory steps this is based on. Invented references get the candidate rejected.

Trial memories have an injection cap and a TTL; repeated verified success promotes them automatically, regressions roll them back automatically. Manual commands remain as overrides only:

```bash
learning-harness memory                                 # trial (monitored) + active memory
learning-harness rollback <memory-id> --reason "…"      # optional manual intervention
```

## 6. See the memory in use

Run a similar task with the **same `--task-type`**:

```bash
learning-harness run "在 docs/ 目录下新建 guide.md：先看一眼目录结构，再写入两行说明（每行以 - 开头），最后读回确认。" --acceptance "{\"file_exists\": {\"path\": \"docs/guide.md\"}}" --task-type file_task --no-learn
```

```text
运行 run_201a059d5c22495abdd4 · 状态 done · 验收 verified_success (确定性验收通过)
轮数 4 · 工具调用 3 · 模型调用 4 · 耗时 17.6s · 注入记忆 1 条                      ← 1 memory injected
```

Two honest notes:

1. This run did not take fewer steps — the task itself asked for a directory listing. **Injected ≠ used ≠ effective.**
2. With another task type the memory does not apply, and the run says so: `注入记忆 0 条 [未注入: 适用范围不符 1 条]`.

## 7. Changing your mind

| You want | Command |
|---|---|
| Undo an approval (memory stops being injected; history kept) | `learning-harness revoke <proposal-id> --reason "…"` |
| Roll back a memory | `learning-harness rollback <memory-id> --reason "…"` |
| Park a memory without deleting it | `learning-harness retire <memory-id>` |
| See every event of a run | `learning-harness show <run-id>` |
| List runs | `learning-harness runs` |

## 8. Web UI (optional)

```bash
learning-harness serve          # http://127.0.0.1:8765 — this machine only
```

Tabs: **新建任务** (new task) · **运行记录** (runs, click one for its event timeline) · **学习候选** (contract decisions + reason codes) · **记忆库** (memory: rollback / retire). Stop with `Ctrl + C`.

## 9. Cheat sheet

| Command | Purpose |
|---|---|
| `learning-harness doctor` | Health check (makes one tiny real chat request) |
| `learning-harness -p "task"` | Shortcut for `run` |
| `learning-harness run "task" --json` | Machine-readable result |
| `learning-harness resume <run-id> --answer "…"` | Answer a question and continue |
| `learning-harness proposals --all` | All candidates with contract decisions |
| `learning-harness benchmark --tasks benchmarks/benchmark_tasks_hard.json --runs 5` | Measure with/without-memory on the harder seeded set |

## 10. Where files live

```text
~/.learning-harness/                (C:\Users\<you>\.learning-harness\ on Windows)
├── config.json                     settings — never the key
├── keys.env                        your API key — do not share
└── data/harness.db                 runs, candidates, memory (SQLite)
```

Reset: delete the folder and run `learning-harness setup` again. Uninstall: delete the folder and the source directory.

## 11. Troubleshooting

| Message | Meaning | Fix |
|---|---|---|
| `'python' is not recognized` | Python missing from PATH | Reinstall Python with **Add python.exe to PATH**; reopen the terminal |
| `learning-harness` not found | Virtual environment not activated | Activate it (step 2) or call `.venv\Scripts\learning-harness.exe` |
| Nothing shown while pasting the key | Input is hidden by design | Press Enter |
| `MODEL_QUOTA_EXHAUSTED … 额度不足` | Free quota used up | **Retrying does not help.** Switch provider (`learning-harness setup --preset openrouter` / `modelscope`) or try later |
| `MODEL_RATE_LIMIT … 限速` | Rate limited | Retried automatically with backoff; otherwise wait a minute |
| `MODEL_AUTH_ERROR … 认证/权限被拒` | Bad or expired key | Run `learning-harness setup` again |
| `未找到密钥 …` | `keys.env` is gone | Run `learning-harness setup` again |
| `unverified` | No acceptance criteria given | Add `--acceptance` |
| `注入记忆 0 条 [未注入: 适用范围不符]` | Memory is scoped to another task type | Pass the matching `--task-type` |
| status `waiting_user` | The agent asked a question | `learning-harness resume <run-id> --answer "…"` |

## 12. What it does not do (v0.1.1)

- **Shell commands (v0.2) go through an approval gate.** `shell.run` executes a command in the workspace (build steps, scripts, system queries). In the default `dangerous` mode every invocation asks; the child environment carries no secrets; `rm -rf`-class patterns are blocked outright.
- **Approval ≠ proof.** Whether memory helps is a benchmark question. The first published experiment found no difference with and without memory — because its tasks were too easy for the model, which is reported as a ceiling result, not as success or failure (see [benchmark results](benchmark-results.md)).
- **UI text is Chinese only.**

More: [README](../README.md) · [Implementation status](implementation-status.md) · [Architecture](architecture.md)
