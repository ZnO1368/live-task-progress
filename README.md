# live-task-progress

简体中文 | [English](README.en.md)

[![tests](https://github.com/ZnO1368/live-task-progress/actions/workflows/tests.yml/badge.svg)](https://github.com/ZnO1368/live-task-progress/actions/workflows/tests.yml)

Claude Code 技能：**长任务实时进度** —— 任意长命令 / 下载 / 构建 / 安装跑在受控后台，自动识别输出里的进度（百分比、N/M、字节比、速度），算出 **ETA（预计剩余时间）**，用**桌面悬浮任务条**或 Claude Code 状态栏显示进度条；内置**多线程分片断点续传下载器**。

> 灵感来自 [dsh-live-task-progress](https://github.com/HuanYuOWQ/dsh-live-task-progress)（DeepSeek Harness 的插件）。本项目是面向 Claude Code 的独立实现，与原作者无关。

## 效果

**桌面悬浮任务条**（`progress_widget.py`，DSH 风格单行任务条）：在 Claude 桌面客户端里自动**停靠在输入框正上方**、宽度对齐输入栏，跟随应用窗口移动和缩放（WinEvent 事件驱动，拖动时即时跟随，无轮询延迟）；它是 Claude 窗口的**附属窗口（owned window）**——不置顶，和 Claude 同进同退：被别的窗口盖住时一起被盖，Claude 最小化时一起隐藏，恢复后回到输入框上方。找不到 Claude 窗口时退化为右下角可拖动浮窗。

运行中（标签、进度条、统计、行内按钮）：

![运行中](docs/screenshot-dock.png)

已暂停（点「继续」从断点续传）：

![已暂停](docs/screenshot-paused.png)

点「查看」展开实时日志面板：

![日志面板](docs/screenshot-log.png)

- **查看 / 收起**：在任务条上方展开/收起最近 10 行实时日志（等宽字体）
- **暂停 / 继续**：对所有任务可用——下载 = 停下并保留 `.part`（继续时断点续传）；普通命令 = 进程原地挂起/恢复（Windows `NtSuspendProcess`，macOS/Linux `SIGSTOP`/`SIGCONT`）
- **停止**：静默终止任务（不弹任何控制台窗口）
- 有任务自动弹出、结束后闪现 ✓ 约 8 秒后自动隐藏；右键关闭；按钮悬停变亮；同时超过 3 个任务时显示「+N 个任务在运行」
- 运行 ≥10 秒的任务结束/失败时弹一条 **Windows 桌面通知**（toast）；`tw.py`/`dl.py` 启动时自动把悬浮条拉起来（无需手动 `--ensure`）
- **停靠偏移自适应 DPI**；停靠模式全自动对齐（按实测输入框边界，停靠时不可拖动）；只有无 Claude 窗口的自由浮窗模式可拖动（位置存 `widget.pos`）
- **深浅主题自动适配**：从 Claude 窗口采样背景亮度，自动切换深色/浅色配色（白色主题下自动变白底深字卡片）；可用环境变量 `TP_WIDGET_THEME=dark|light` 强制指定
- **停靠宽度自动对齐输入框**：从屏幕探测输入框的左右边界来贴齐（不是固定坐标）——右侧「环境」面板开/关、界面内边距变化都会自动跟随（约 1 秒内生效）

**状态栏**（终端 CLI 版 Claude Code 的输入框下方，运行任务时）：

```
██████░░░░░░ 52% 下载 model.bin · 12.3 MB/s · ETA 1:20 · 已用 0:48
✓ 编译项目 用时 2:31
⏸ ████░░░░░░ 62% model.bin — 重跑命令可继续
```

> 注意：Claude Code **桌面客户端**（Cowork/Code 窗口）不渲染 `statusLine`，在桌面客户端里以**悬浮任务条**为准；终端 CLI 两者都可用。

命令行（`tw.py status`）：

```
[running] 1798193699-5f8f 下载 model.bin  █████▎░░░░░░ 44%  7.0 MB / 16.0 MB  2.0 MB/s  ETA ~0:05  已用 0:04
```

## 功能

| 功能 | 说明 |
|---|---|
| 多线程下载 `dl.py` | HTTP Range 分片并行（默认 8 连接，最高 64），每段失败自动重试 3 次；服务器不支持 Range 时退化为单连接 |
| 断点续传 / 暂停 | 下载中终止 = 暂停，`.part` + `.part.json` 保留；**重跑同一命令自动续传** |
| SHA-256 校验 | `--sha256 <hex>`，不匹配时失败并保留 `.part` |
| 任意长命令 `tw.py` | 包装任意命令，tail 输出、识别进度、估算 ETA；`stop` / `log` / `status`；暂停/继续 = 进程挂起/恢复 |
| 桌面悬浮条 `progress_widget.py` | DSH 风格单行任务条：标签 + 胶囊进度条 + 统计 + 行内按钮（查看日志 / 暂停·继续 / 停止）；停在 Claude 桌面端输入框正上方（对齐输入栏、跟随移动/缩放、DPI 自适应、自动深浅主题、停靠宽度按输入框实测边界对齐）；**owned window 挂靠 Claude 窗口**——不置顶、被盖/最小化/恢复与宿主同步；找不到窗口时右下角浮窗；`--ensure` 后台拉起（`tw.py`/`dl.py` 会自动调用） |
| 状态栏进度条 `statusline.py` | 已运行任务的进度条常驻终端 CLI 状态栏；空闲时回退显示「模型 · 目录」 |
| 后台运行 | `--detach` 脱离终端后台跑（适合可能超过 10 分钟的任务） |
| 完成通知 | 配合 Claude Code 的 `run_in_background` 通知；悬浮条对 ≥10 秒的任务完成/失败弹 Windows 桌面通知（toast） |
| 状态展示 | `running / done / failed / stopped / paused / stale`，完成后闪现 ✓ 约 8 秒（悬浮条与状态栏一致） |

**进度自动识别**（`tw.py`）：输出里出现 `62%`、`3/30 条`、`140 MB / 400 MB`、`12.3 MB/s`、`3 of 10` 等模式即自动绘制进度并估算 ETA；有 `--expect <秒>` 时，没有百分比也会画「估算」进度条；什么都没有就显示「运行中 + 已用时间」。

## 环境要求

- Python 3.10+（桌面悬浮条需要标准库 `tkinter`，官方安装包自带）；**无任何第三方依赖**
- Claude Code（状态栏需要支持 `statusLine` 的版本；桌面客户端不渲染 statusLine，用悬浮条）
- 跨平台：`Windows` 实测通过（含 125% DPI 缩放）；macOS / Linux 的核心脚本有对应分支且单元测试通过 CI，但**端到端未实测**
- 停靠定位针对 Claude 桌面客户端当前布局（侧边栏固定宽度）；应用改版导致错位时，直接**拖动任务条**校准即可

## 安装

### 1. 安装技能

把本仓库复制到 Claude Code 的全局技能目录：

```bash
# macOS / Linux
git clone https://github.com/ZnO1368/live-task-progress ~/.claude/skills/live-task-progress

# Windows (PowerShell)
git clone https://github.com/ZnO1368/live-task-progress "$env:USERPROFILE\.claude\skills\live-task-progress"
```

（也可以下载 ZIP 解压到 `~/.claude/skills/live-task-progress/`，确保 `SKILL.md` 和 `scripts/` 在该目录下。）

### 2. 配置状态栏（可选，仅终端 CLI 版）

编辑（或新建）`~/.claude/settings.json`，加入 `statusLine`（**把路径换成本机的**）：

```json
{
  "statusLine": {
    "type": "command",
    "command": "\"C:/path/to/python.exe\" \"C:/Users/你的用户名/.claude/skills/live-task-progress/scripts/statusline.py\""
  }
}
```

- Windows：用 `python.exe` 的**绝对路径**（在 Git Bash 里可用 `cygpath -w "$(command -v python)"` 查），JSON 里斜杠用 `/` 或转义 `\\`。
- macOS / Linux 示例：`"command": "python3 ~/.claude/skills/live-task-progress/scripts/statusline.py"`

完整示例见 [`examples/settings.statusline.example.json`](examples/settings.statusline.example.json)。

### 3. 重启 Claude Code

技能和 `settings.json` 都在**会话启动时**加载：新开一个会话（或重启）后生效。

## 使用

### 自然语言（推荐）

安装后直接对 Claude 说：

- 「下载 `https://example.com/model.bin` 到 `D:/model.bin`」→ 多线程 + 续传 + 悬浮进度条
- 「下载完顺便校验 sha256：`abc123...`」
- 「跑一下 `npm install`，看下进度」
- 「把视频批量转码，告诉我还要多久」
- 「现在有哪些任务在跑？」/「那个下载暂停一下」/「继续下载」/「看下日志最后 30 行」

### 手动命令

以下在 bash 中执行，假设 `S=~/.claude/skills/live-task-progress/scripts`：

```bash
# 下载
python $S/dl.py "https://example.com/file.bin" -o "D:/file.bin" \
    [--connections 16] [--sha256 <hex>] [--overwrite] [--detach] [--label "说明"]

# 任意长命令（注意 -- 分隔符，-- 之后才是实际命令）
python $S/tw.py run --label "编译项目" [--expect 120] [--detach] -- npm run build

# 查看 / 日志 / 停止
python $S/tw.py status            # 所有任务一览（--json 机器读）
python $S/tw.py log <id> -n 30    # 最近 30 行输出
python $S/tw.py stop <id>         # 停止（对下载 = 暂停，可重跑续传）
python $S/tw.py clean             # 清理 24h 前已结束的记录（--older <秒>）

# 拉起/查询悬浮任务条
python $S/progress_widget.py --ensure
```

| 参数 | 作用 |
|---|---|
| `dl.py --connections N` | 并行连接数（1–64，默认 8；文件 <4MiB 或不支持 Range 时自动单连接） |
| `dl.py --sha256 HEX` | 完成后校验哈希，不匹配则报错并保留 `.part` |
| `dl.py --overwrite` | 允许覆盖已存在的目标文件 |
| `dl.py / tw.py --detach` | 脱离当前 shell 后台运行，立即返回任务 id |
| `tw.py --expect 秒` | 预计耗时；输出没有百分比时用来画「估算」进度条和剩余时间 |
| `tw.py --label "文本"` | 任务名（显示在悬浮条/状态栏） |

## 运行测试

```bash
python -m unittest discover -s tests -v
```

25 个单元/集成测试：进度识别、状态工具、写锁与进程挂起、过期清理、下载 / 断点续传 / SHA-256 校验（本地起 HTTP Range 服务器，无需外网），以及 `tw.py` CLI 的 run / stop / log / 暂停恢复全链路。纯标准库。GitHub Actions 会在 Ubuntu / Windows / macOS 上自动运行（[`.github/workflows/tests.yml`](.github/workflows/tests.yml)）。

## 数据与状态

- 状态目录：`~/.claude/task-progress/`
  - `tasks/<id>.json` —— 任务状态（悬浮条与 `tw.py status` 读它）
  - `tasks/<id>.ctl` —— 暂停/继续控制文件（写 `pause` / `run`，由 `tw.py` 监控循环轮询）
  - `logs/<id>.log` —— 任务输出
  - `widget.pid` / `widget.pos` —— 悬浮条进程与自由浮窗位置
  - `state.lock` —— 跨进程写锁（读改写与写入都串行化）
- 7 天前已结束的任务记录会被悬浮条每小时自动清理（也可 `tw.py clean --older <秒>` 手动清）
- 下载临时文件：`<输出>.part` + `<输出>.part.json`（完成或校验失败后自动处理）
- 全部数据仅存本地，不联网。
- 可用环境变量 `TP_STATE_DIR` 自定义状态目录；`TP_NO_WIDGET=1` 可禁止自动拉起悬浮条；`TP_WIDGET_THEME=dark|light` 强制悬浮条主题（默认自动适配）。

## 已知限制

- **断点续传**仅下载支持；普通命令的暂停是进程挂起/恢复（继续即可，不支持断电后续跑）。
- Windows 桌面通知用 PowerShell toast 实现，受系统通知设置影响（专注助手/免打扰时不显示）。
- 悬浮条停靠位置由屏幕像素探测自动对齐（输入框边框识别）；若应用改版导致识别失败，会退回默认偏移（DPI 缩放后的固定值）。
- 没有 GUI 按钮菜单（悬浮条行内按钮 + 右键关闭除外）；选任务、看日志尾部等仍通过 Claude 对话或命令行控制。
- `statusLine` 只在终端 CLI 版渲染；桌面客户端（Cowork/Code 窗口）请看悬浮条。
- macOS / Linux 端到端未实测。
- 状态栏配置是机器专属路径，分享时请让使用者填自己的路径。

## License

[MIT](LICENSE)
