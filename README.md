# modman —— 装 mod、能撤回

> 代码与文档：空游 · 需求：KJ（2026-12-09）

给「从网上下 mod 再手动解压到游戏目录」这件事做一个能撤的按钮。两个目录：一个放下载的压缩包，
一个是游戏根目录；点安装，它按压缩包里的路径铺进去，覆盖前先备份，随时能撤干净。

## 它做什么

| 事 | 怎么做 |
|---|---|
| 认路径 | 有 `reframework/`、`natives/`、`_storage_/`、`d3d12/` 就照原样铺到游戏根；根上的 `re_chunk_000*.pak` 自动编号成 `patch_NNN` |
| 剥包装层 | 压缩包整体套了一层文件夹（`MyMod/reframework/...`）会自动剥掉 |
| 备份 | 覆盖前把原文件复制到 `state\backups\<mod>\`，卸载时还原 |
| 撤回 | 删掉自己加的文件、还原自己覆盖的文件；只动安装记录里记过的，不碰别的 |
| 更新 | 同一个包再装一次 = 先撤旧的再装新的，不会叠出两份记录 |
| 干跑 | 只列「会写什么、覆盖还是新增」，一个字节都不写 |
| 压缩格式 | `.zip`（内置）、`.7z`（py7zr）；`.rar` 没有解压器，会明说并让你转换 |

## 杀戮尖塔 2 的包

STS2 的 mod 不是 `reframework/` 那种结构，而是一个文件夹里放**同名 dll + 同名 json 清单**（例：`MultiplayerSaveSlots/MultiplayerSaveSlots.dll` 和 `.json`）。认出来后整包铺到 `mods\<mod id>\`：

```
包内：MyMod/MyMod.dll + MyMod.json + 随便什么子目录
目标：<游戏根>\mods\MyMod\MyMod.dll + MyMod.json + 那些子目录
```

- 判定条件：同一个目录里同时有 `<名字>.json` 和 `<名字>.dll`
- 不套用 RE 引擎那套剥层规则，也**不**按「忽略 .png/.txt」过滤——pck、贴图、配置都跟着走
- 游戏根目录仍然指 exe 那一层，`mods\` 是 modman 自己拼的；指到 `mods` 里面会变 `mods\mods\…`
- 认游戏也是自动的：`SlayTheSpire2.exe` 或 Steam appid `2868840` → 域名 `slaythespire2`

## 一道闸（重要）

第一版规则是「任何 `.dll` 放游戏根、任何 `.pak` 都编号」。2026-12-09 拿他 Downloads 里 11 个包干跑，
发现 **AIDA64、dnSpy、DiskGenius、MSI Afterburner 全被当成 mod**，计划把 19~779 个 dll 铺进游戏目录。

现在的判据：**必须看到 `reframework/` `natives/` `_storage_/` `d3d12/` 之一，或者 `re_chunk_000*.pak`**，
否则标「这个包不像 mod」直接拒装。根级 dll 只有在包**同时**带 mod 目录时才复制（REFramework 本体属于这种）。
修前 11 个软件包全被认成 mod，修后全部拒装；两个演示 mod 正常通过。

## 解压器（.rar）

`.rar` 需要一个外部解压器，程序会自动找：

- WinRAR 的 `UnRAR.exe`（先查注册表 `SOFTWARE\WinRAR` 的 `exe64`/`exe32`，再按盘符找 `WinRAR\`、`Programs\WinRAR\`）
- 7-Zip 的 `7z.exe`（`.7z` 也会优先用它，比内置的 py7zr 快）

两个都没有时，`.rar` 会明确报「需要外部解压器」，不会静默失败。

## 右栏：游戏里实际装着什么

右栏不是只显示「这个工具装过什么」，而是**扫游戏目录**：

| 类别 | 扫什么 |
|---|---|
| script | `reframework/autorun` 下的目录（算一个 mod）和单个 `*.lua` |
| loose | `natives/` 下的顶层子目录（松散文件替换） |
| loader | 根上的 `dinput8.dll` 等框架 dll |
| pak | 根上的 `re_chunk_*.pak.patch_*`（聚成一行，给数量与总大小） |
| mods-dir | `mods/<mod id>/`（带 `.dll`/`.json`/`.pck` 的才算），杀戮尖塔 2 这类游戏用 |
| bepinex | `BepInEx/plugins/` 下的每个目录 |


每项前面标 `[可撤]` 或 `[手动]`：`[可撤]` 是这个工具装的（有安装记录，能还原）；
`[手动]` 是手动或别的管理器装的——**能看见，但不能一键撤**（没有记录，不知道该还原成什么）。

## 包内可能有好几套

有些包把两个版本放在一起（例如 `Perfect Guard/` 和 `Perfect Guard++/`，文件名只差大小写）。
Windows 的文件名不区分大小写，所以它们指向同一个目标文件，**后解压的会覆盖前一个**。
本工具按压缩包里的顺序写，最后落地的是一套；要换另一套就装另一个包。

## 更新

左栏每行前面有个状态，启动时会自动查一遍（也可以随时点「检查更新」）：

| 状态 | 含义 |
|---|---|
| `已最新` | 包里的文件在游戏里都在、大小也对得上 |
| `可更新` | 有同名文件但大小不同（就是有新版本），或装了一半 |
| `未装` | 这些文件游戏里一个都没有 |
| `看不清` | 解不开或读不了（会写明原因） |

判断**不看版本号，看内容**：把包解开、按路径算目标文件，再逐个比大小。
文件名里能看出来的版本（`2.4.7`、`1.14.0`）只当提示显示在名字后面——Nexus 的命名太乱，
拿它做判断会误报。

选中一个包，点「更新」：已最新会直接告诉你不用动；没装过会问你装不装；
有差异就按「先撤旧、再装新」走，覆盖前照样备份，所以更新完还能撤回。
手动装的 mod 也能被它接管——第一次「更新」时会把原文件备份成它的记录。

## 更新 modman 自己

顶栏「设置」旁边有个「更新 modman」：

1. 从 `T0086/modman` 的 GitHub release 拉最新 tag，跟本机版本比
2. 有新版就显示更新说明和要下载的 zip
3. 点「下载并替换」：下到临时目录 → 解压 → 写一个批处理，等本程序退出后把文件覆盖过去、再重新启动

不是 exe 版（源码运行）时不会自动替换，只把解压好的目录打开给你看。
网络不通会当场在日志里写原因，不会静默失败。

## 反向：把装着的打回压缩包

右栏「打包回左边」：选中游戏里已经装着的项，打成一个 zip 放进压缩包目录，左栏立刻能看见。

- 有安装记录的项（`[可撤]`）：用记录里的文件清单，包名还原成原来那个 zip 的名字
- 没有记录的项（`[手动]`）：直接照着它在游戏里的路径扫目录，打成一个 `<名字>.zip`
- 目标位置已有同名文件时加 `-repack` 后缀，不覆盖你手里的原包
- 只读游戏目录，不动里面的文件

用处：手动装进去的 mod（没留下包的那种）、或者想把自己调过的版本存下来。

## 分支版本与整合包

有些包一次带好几套东西：

- **分支版本**：例如 `Perfect Guard/`、`Perfect Guard+/`、`Perfect Guard++/`，文件名一样、内容不同
- **整合包**：zip 套 zip，内层每个包是独立的 mod

两种都能装：点「安装」时会弹一个小窗，列出每一套（带文件数），选哪套装哪套。
实现上，内层压缩包会先被解到「和自己同名的目录」，所以整合包里的每个 mod 天然成为一个分支，
解不开的内层包原地留着，不影响外层。

同一组目标文件的不同分支会互相覆盖（文件只有一份），所以：
装 B 会把 A 覆盖掉、备份 A；撤掉 B 时会还原成 A。安装记录里两条都在，撤哪条都行。

## 右栏和左栏的对应

右栏每一项后面带 `← 包名`，是反查出来的：拿这一项在游戏里的路径，
去比每个包「会写到哪」，命中就是它给的。所以 `_CatLib` 旁边会写 `← CatLib 65 1.14.0 …zip`，
`stm` 旁边会写 `← BONK…rar + PERFECT Perfect Guard…rar`（两个包都往 natives/stm 里放东西）。
手动装的 mod 也能这样对上——它不依赖安装记录。

## 查 Nexus（可选，需要你自己的 API key）

「检查更新」默认**只看本地**：拿你下载目录里的包和游戏里的文件比，判断装没装、一不一致。
它不知道 Nexus 上有没有新版本。

点了「查 Nexus」才会联网，做的是另一件事：按文件名里的 mod id 问 Nexus 最新版是多少。

- 前提：免费 API key。`nexusmods.com → 头像 → Account settings → API` 生成，
  存成程序目录下一行文本 `nexus.key`（或写进 `config.json` 的 `nexusKey` 字段）
- 依据：Nexus 的下载文件名带 mod id（`<名字>-<id>-<版本>-<时间戳>`），本工具从名字里抠 id；
  抠不出来就不猜（显示「认不出 id」）
- 接口：`https://api.nexusmods.com/v1/games/<游戏域名>/mods/<id>.json`，认证头 `apikey`
- 结果分四种：`有新版`（Nexus 版本比本地高）、`已最新`、`本地更新`（你手上的比 Nexus 还新，比如内测版）、
  `查不了`（没 key / key 无效 / 被限流 / 认不出 id，都会把原因写出来）
- 限流：Nexus 按小时和按天都有额度，超了会返回 429，工具会明说「被限流了」
- 不做的事：不替你下载。Nexus 的下载链接对非会员要网页授权，这里只告诉你「有新版本了」并给出页面地址

## 怎么跑

```
D:\DeepSeek\local\pyenv\Scripts\pythonw.exe D:\DeepSeek\local\modman\modman.py
```

- 界面上先选两个目录（会存进 `config.json`）
- 双击左边的包 = 干跑；`安装` 按钮真装（默认会问一次）
- 右边是已装列表：`卸载选中` / `全部撤回`
- 自测：`python modman.py --selftest`（16 项：剥层、忽略杂物、覆盖备份、更新不叠记录、撤回还原）

## 目录

```
modman\
  modman.py          认路径 / 装 / 撤 / 干跑 / 自测
  ui.py              tkinter 界面
  config.json        两个目录
  mods-inbox\        默认放压缩包的地方（可以换成你自己的）
  state\installed.json     装了什么（真相文件）
  state\backups\<mod>\     被覆盖的原文件
```

## 边界

- 只动游戏根目录下的文件；`state\` 之外不写任何地方
- 不删「不是自己装的」文件：卸载只按安装记录来
- 备份失败就不装（宁可不装，也不留一个撤不回去的状态）
- 不做「删除 mod 压缩包」这种操作：源文件归你自己管

## 一次装多个（排队）

压缩包列表支持多选（Ctrl 点选 / Shift 连选）。选一个 → 老流程；选多个 → 弹「排队安装」预检窗：

- 每个包会写几个文件、要几个 `re_chunk_000.pak.patch_NNN` 编号
- **编号是排队往后数的**：现有最高 016 的话，两个包预检里就显示 017 / 018，不是两个都 017
- 哪些文件会被多个包先后写（后装的盖掉前面的），提前列出来
- 编号上限 999：不够就直接不让开跑，不会装到一半才失败

确认后**串行执行**：一个装完再装下一个，每个包是独立事务——某个包失败只影响它自己。
日志里逐条报 `[i/N] 正在装 …`、`[装好]/[失败]`，最后一行汇总。

命令行也能批量：

```bash
python modman.py --install-many "a.zip" "b.zip" "c.zip"
```

这条会先打印预检、再逐个装；预检没过就不动手。

批量逻辑的自测在 `tests_batch.py`（临时游戏目录，不碰真实安装记录）：

```bash
python tests_batch.py
```

## 打包成 exe（任务栏 + 图标）

`dist-exe\modman\modman.exe` 是 PyInstaller 的 **onedir** 产物（不是 onefile：
onefile 每次启动要往 %TEMP% 解包，遇到限制写权限的环境会直接报
`Could not create temporary directory`）。

Release 里两种都发：

| 资产 | 形态 | 什么时候用 |
|---|---|---|
| `modman.exe` | onefile 单文件 | 图省事，双击就跑；会先往 %TEMP% 解包再启动（首次慢 1~2 秒） |
| `modman-v1.3.0-win64.zip` | onedir（`modman.exe` + `_internal\`） | 机器上 %TEMP% 不让写、或者杀软对自解包敏感时用；解开即用 |

两个都是同一个版本号，功能一样。

两件容易踩的事：

1. **家目录**：exe 运行时 `APP_DIR` 默认是 exe 所在目录，config.json 和 state 就跟着跑了。
   想让它继续用源码目录那一份，就在 exe 旁边放个 `home.txt`，里面写真正的家目录
   （读的时候按 `utf-8-sig`，PowerShell 5.1 写的 UTF-8 带 BOM，不 strip 会整个路径失效）。
2. **任务栏不显示**：主窗用 `overrideredirect(True)` 自绘标题栏，Tk 会给它带
   `WS_EX_TOOLWINDOW`，系统就不给任务栏按钮。`withdraw/deiconify` 抖不掉这个位，
   要直接改扩展样式：去掉 `WS_EX_TOOLWINDOW`、加上 `WS_EX_APPWINDOW`，再
   `SWP_FRAMECHANGED` 让系统重认一次（见 `ui.App._show_in_taskbar`）。

**别用 rcedit 改 PyInstaller 的 exe**：它重写 PE 时会破坏 exe 尾部内嵌的 PKG 归档，
启动直接报 `Could not load PyInstaller's embedded PKG archive`。
版本信息要用 `--version-file version_info.txt` 在打包时写进去。

图标：`modman-icon.png` / `modman.ico`（深底箱子 + 向下箭头），窗口图标用
`iconbitmap` 设，任务栏回落到 exe 内嵌图标。
