# modman

> 作者：空游 · 2026

把「从网上下载的 mod 压缩包」按包内路径铺进游戏目录，**覆盖前先备份，随时能撤回**。
专为「游戏用 REFramework / 松散文件（loose files）加载 mod」这类场景写的，界面是 tkinter，零第三方依赖（.7z 需要 `py7zr`）。

## 它做什么

| 事 | 怎么做 |
|---|---|
| 认路径 | 包内有 `reframework/`、`natives/`、`_storage_/`、`d3d12/` 就照原样铺到游戏根；根上的 `re_chunk_000*.pak` 自动编号成 `patch_NNN` |
| 剥包装层 | 压缩包整体套了一层文件夹（`MyMod/reframework/...`）会自动剥掉那一层 |
| 备份 | 覆盖前把原文件复制到 `state/backups/<mod>/`，卸载时还原 |
| 撤回 | 删掉自己加的文件、还原自己覆盖的文件；只动安装记录里记过的 |
| 更新 | 同一个包再装一次 = 先撤旧的再装新的，不会叠出两份记录 |
| 干跑 | 只列「会写什么、覆盖还是新增」，一个字节都不写 |
| 格式 | `.zip`（内置）、`.7z`（`pip install py7zr`）；`.rar` 需要外部解压器，会明说 |

## 一道闸

规则本来是「任何 `.dll` 放游戏根、任何 `.pak` 都编号」。实测发现这会把**其他软件的安装包**
（跑分工具、反编译工具之类）也认成 mod，计划往游戏目录里铺几百个 dll。

现在的判据：包内必须出现 `reframework/` `natives/` `_storage_/` `d3d12/` 之一，或根上有 `re_chunk_000*.pak`，
或根上有 `dinput8.dll`（REFramework 的发布包就只有一个 `dinput8.dll`）。否则标「这个包不像 mod」直接拒装。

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

每项前面标 `[可撤]` 或 `[手动]`：`[可撤]` 是这个工具装的（有安装记录，能还原）；
`[手动]` 是手动或别的管理器装的——**能看见，但不能一键撤**（没有记录，不知道该还原成什么）。

## 包内可能有好几套

有些包把两个版本放在一起（例如 `Perfect Guard/` 和 `Perfect Guard++/`，文件名只差大小写）。
Windows 的文件名不区分大小写，所以它们指向同一个目标文件，**后解压的会覆盖前一个**。
本工具按压缩包里的顺序写，最后落地的是一套；要换另一套就装另一个包。

## 用法

```bash
python modman.py
```

1. 上面填两个目录：**mod 压缩包目录** 和 **游戏根目录**（会存进 `config.json`）
2. 左边列出压缩包：双击 = 干跑；选中后点「安装」真装（默认确认一次）
3. 右边是已装列表：`卸载选中` / `全部撤回`
4. 日志区会写清楚每个文件去了哪

自测（不碰真实游戏目录，全在临时目录里跑）：

```bash
python modman.py --selftest
```

命令行装：

```bash
python modman.py --install "X:/mods/SomeMod.zip" "X:/Games/GameName"
```

## 目录

```
modman.py          认路径 / 装 / 撤 / 干跑 / 自测
ui.py              tkinter 界面
config.example.json  复制成 config.json 再填
state/installed.json 装了什么（真相文件）
state/backups/<mod>/ 被覆盖的原文件
```

## 边界

- 只写游戏根目录和本程序自己的 `state/`
- 不删「不是自己装的」文件：卸载只按安装记录来
- 备份失败就不装（宁可不装，也不留一个撤不回去的状态）
- 不碰你的压缩包：不移动、不删除
- 不联网、不需要账号

## 许可

MIT
