# Windows 安装与使用

## 最简单：pip 安装（推荐）

1. 装 Python 3.11 或更新版，安装时勾选 **Add python.exe to PATH**。
2. 打开 PowerShell 或命令提示符，运行：

```powershell
pip install -U learning-harness
learning-harness serve
```

3. 页面会自动打开（http://127.0.0.1:8765）。没打开就手动在浏览器输入这个地址。
4. 进「设置」：选模型渠道、填 Key、选模型、保存，再点「试一下能不能连上模型」。
5. 连上后回「开始做事」写任务，不用再敲命令。

检查环境：`learning-harness doctor` 会报版本、配置、模型连通、记忆检索方式和工作区状态。

## 填 Key 的注意事项

- 只粘 Key 本体（纯英文和数字），不要带引号、中文说明或 `Bearer ` 前缀。
- 从网页或文档复制时可能混入看不见的字符；程序会自动清理，清理不掉的会在保存时用人话提醒，不会崩溃。
- Key 只存在本机 `~/.learning-harness/keys.env`，不会回显到页面或配置文件。

## 常见问题

| 现象 | 处理 |
|---|---|
| `learning-harness` 不是内部或外部命令 | Python 没加 PATH。重装 Python 勾选 Add to PATH，或用 `python -m learning_harness serve` |
| 页面没自动打开 | 手动访问 http://127.0.0.1:8765；`serve --no-open` 是关闭自动打开的开关 |
| 连通测试失败 | 先看设置里的渠道、接口地址、模型名；再运行 `learning-harness doctor` 看具体哪一项红 |
| 中文乱码 | 用新版 Windows Terminal 或 PowerShell 7；程序输出已按 UTF-8 处理 |
| exe 被杀毒拦截 | exe 未签名属已知限制；改用上面的 pip 版，没有这个问题 |
| 记忆检索方式显示回退哈希 | 硅基流动嵌入未配置有效 Key 时自动回退本地哈希，功能照常，只是同义改写召回弱一些 |

## exe 版

免 Python 的 exe 包里有三个文件：`1-配置向导.bat`（首次配置）、`2-启动网页界面.bat`（日常启动，页面自动打开）、`使用说明.txt`。双击即可，不要把 exe 单独拖走，bat 要和 exe 在同一文件夹。
