---
name: live-task-progress
description: 长任务实时进度跟踪（类似 DSH 的 live-task-progress）：任意长命令、下载、构建、安装、批处理放进受控后台运行，自动从输出识别进度（百分比、N/M、字节比）、速度与 ETA，并把进度条常驻渲染到 Claude Code 状态栏；内置多线程分片断点续传下载器 dl.py。当用户要求下载大文件、跑长任务并看进度/剩余时间、暂停后继续下载、查看长命令跑到哪了，或提到「任务进度/进度条/ETA/剩余时间/断点续传/后台任务监控」时必须触发。关键词：下载文件、断点续传、多线程下载、进度条、ETA、剩余时间、长任务、后台运行、耗时、watch、progress、download。
---

# live-task-progress：长任务进度条

本技能提供两个工具脚本 + 两种进度显示：

- `scripts/dl.py` —— 多线程分片 HTTP(S) 下载器（断点续传、进度/ETA、SHA-256 校验）
- `scripts/tw.py` —— 任意长命令的包装器（追踪输出 → 自动识别进度/速度/ETA，可 stop、看日志）
- `scripts/progress_widget.py` —— **DSH 风格任务条**（深色圆角卡片单行：标签 + 胶囊进度条 + `30% · 120 MB/400 MB · 8 MB/s · ETA 0:35` + 行内按钮 **查看 / 暂停·继续 / 停止**；查看展开近 10 行实时日志；暂停/继续对任意任务可用——下载 = 断点续传重拉 dl.py，普通命令 = 进程挂起/恢复；≥10 秒的任务结束/失败弹桌面 toast；超过 3 个任务显示「+N」）；停靠在 Claude 桌面客户端输入框正上方（宽度对齐输入栏、事件驱动即时跟随窗口移动/缩放、DPI 自适应、自动适配深浅主题（`TP_WIDGET_THEME` 可强制）、停靠宽度按探测到的输入框边界自动对齐（左右栏开关等布局变化自动跟随；停靠模式全自动、不可拖动）；以 **owned window 挂靠 Claude 窗口**——不置顶，被盖/最小化/恢复与宿主同步；窗口不存在时退化为右下角可拖动浮窗（该模式下置顶）；有任务自动弹出、结束闪现 ✓ 约 8 秒后自动隐藏；右键关闭；`--ensure` 后台拉起（`tw.py`/`dl.py` 启动时已自动调用）。**Claude Code 桌面客户端不渲染 statusLine，在那里以悬浮窗为准**
- `scripts/statusline.py` —— 已写入 `~/.claude/settings.json` 的 statusLine 命令（**仅终端 CLI 版** Claude Code 的输入框下方状态栏）；自动显示进行中任务的进度条（`[████░░░░ 52%] label · 12.3 MB/s · ETA 1:20`），空闲时回退显示模型名与当前目录

状态文件位于 `~/.claude/task-progress/tasks/<id>.json`，日志在 `~/.claude/task-progress/logs/<id>.log`。
以下命令均在 bash 中执行，`S=~/.claude/skills/live-task-progress/scripts`。

## 何时使用

- 预估超过 ~15 秒的命令：安装依赖、构建、编译、数据处理、批量转换、模型下载、生成大文件等。
- 用户要下载文件（一律用 `dl.py`，不要直接裸 `curl`/`wget`）。
- 用户问「跑到哪了 / 还要多久 / 能不能暂停」。
- 不要用于瞬间完成的命令（ls、cat、小 git 命令等）。

## 用法 1：下载 → dl.py

```bash
python $S/dl.py "<URL>" -o "<输出文件>" [--connections 8] [--sha256 <hex>] [--overwrite] [--label "说明"]
```

- 服务器支持 Range 且文件 ≥4MiB：自动分成 N 段并行下载到 `<输出>.part`，每段失败自动重试 3 次。
- **暂停/继续**：终止进程即暂停（`.part` + `.part.json` 保留）；**重跑完全相同的命令**自动从断点续传（要求 URL、大小、ETag 一致；大小未知或服务器不支持 Range 时退化为单连接、不支持续传）。
- 完成后原子改名为目标文件；有 `--sha256` 时校验，不匹配则保留 `.part` 并失败。
- 目标已存在时会拒绝覆盖，需 `--overwrite`。

## 用法 2：任意长命令 → tw.py

```bash
python $S/tw.py run --label "安装依赖" [--expect 120] [--detach] -- <命令及参数>
```

- 注意 `--` 分隔符：`--` 之后才是实际命令（如 `-- bash -c "npm install"` 或 `-- npm install`）。
- `--label` 必填，显示在状态栏；`--expect 秒数` 可选，给了会在输出没有百分比时显示「估算」进度条和剩余时间。
- 进度自动识别：`62%`、`140/400`、`140 MB / 400 MB`、`3 of 10`、`12.3 MB/s` 等。若目标命令支持进度输出（`--progress`、`-v`、`--stats`），请加上以便识别。
- `--detach`：脱离当前 shell 后台运行并立即返回任务 id（适合可能超过 10 分钟的任务）。

## 怎么跑（重要）

- **先拉起悬浮窗**：`tw.py`/`dl.py` 启动时已自动 `--ensure`（静默、幂等；`TP_NO_WIDGET=1` 可禁用），需要时也可手动 `python $S/progress_widget.py --ensure`。
- **默认**：用 Bash 工具执行上述命令并带 `run_in_background: true` —— 完成时你会自动收到通知，输出文件可读。
- **可能 >10 分钟的任务**（大下载、大构建、未知时长）：加 `--detach`（dl.py 和 tw.py 都支持），命令立即返回任务 id（第一行输出），之后轮询 `tw.py status`。
- 无论哪种方式，悬浮窗/状态栏都会实时显示进度条，用户可随时看到。

## 监控 / 控制

```bash
python $S/tw.py status            # 所有任务一览（人读）
python $S/tw.py status --json     # 机器读：id/label/status/frac/speed/eta_seconds/detail/exit_code
python $S/tw.py log <id> -n 30    # 最近 30 行输出
python $S/tw.py stop <id>         # 终止任务（对 dl.py 等于暂停，可重跑续传）
python $S/tw.py clean             # 清理 24h 前已结束的任务记录（--older <秒> 可调）
```

- 轮询间隔：普通长任务每 30–60 秒看一次 `tw.py status --json` 即可（状态栏已在实时刷新，无需高频轮询）；有实质进展或状态变化时向用户简报一句（进度%、速度、ETA）。
- 完成后汇报：耗时、exit_code、产物（文件大小/sha256）、失败时给日志末尾要点。
- 任务状态含义：`running` / `done` / `failed` / `stopped` / `paused` / `stale`（进程已消失但未写最终状态）。
- 暂停/继续（普通命令）：向 `~/.claude/task-progress/tasks/<id>.ctl` 写 `pause` 或 `run`（悬浮条的「暂停/继续」按钮即此操作，监控循环会挂起/恢复进程）；下载任务的暂停=停止进程并保留 `.part`，继续=重跑 dl 命令续传。

## 汇报模板（完成后）

- 下载：`✓ 文件 <输出> 下载完成：<大小>，用时 <m:ss>，平均 <速度>，sha256 校验通过/未校验`
- 命令：`✓ <label> 完成，用时 <m:ss>（exit 0）`；失败则附 `tw.py log <id> -n 15` 的关键报错。
