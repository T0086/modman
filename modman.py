# -*- coding: utf-8 -*-
"""modman —— 从压缩包把 mod 装进游戏目录，能撤回、能覆盖更新

为什么要自己做：Nexus 上的包，路径五花八门——有的最外层包一层文件夹，有的直接把
reframework/autorun 放根上，有的把 natives 拆成两半。手动解压再猜往哪放，一错就要
重装游戏。这个工具做三件事：认出该放哪、装之前先备份、随时能撤干净。

一条链：
  选两个目录（mod 压缩包 / 游戏根）→ 扫描 → 解压到临时区 → 分析路径 →
  「干跑」列出会写什么 → 安装：覆盖前把原文件备份到 state/backups/<mod>/ →
  写 state/installed.json → 卸载时删自己加的、还原自己覆盖的

边界：
  - 只动游戏根目录下的文件；别的路径一律不碰
  - 不删「不是自己装的」文件：卸载只删 manifest 里记过的
  - 覆盖前一定先备份；备份丢了宁可不装
  - 压缩包支持 .zip / .7z；.rar 没有解压器，会明说
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile
import urllib.request

def _resolve_app_dir():
    """家目录：源码运行 = 本文件所在目录；打包成 exe = exe 所在目录，
    但如果 exe 旁边有 home.txt，就按里面写的走（config.json / state 只留一份）。"""
    if not getattr(sys, 'frozen', False):
        return os.path.dirname(os.path.abspath(__file__))
    exe_dir = os.path.dirname(os.path.abspath(sys.executable))
    marker = os.path.join(exe_dir, 'home.txt')
    try:
        if os.path.isfile(marker):
            home = open(marker, encoding='utf-8-sig').read().strip()
            if home and os.path.isdir(home):
                return home
    except Exception:
        pass
    return exe_dir


APP_DIR = _resolve_app_dir()
STATE = os.path.join(APP_DIR, 'state')
CFG = os.path.join(APP_DIR, 'config.json')

# 版本号（「更新 modman」用它跟 GitHub release 的 tag 比）
__version__ = '1.6.11'
GITHUB_REPO = 'T0086/modman'

MOD_EXT = ('.zip', '.7z', '.rar')
# 这些顶层目录/文件意味着「照原样铺到游戏根」
PASSTHRU = ('reframework', 'natives', 'reframework_data', 'mods', '_storage_', 'd3d12')
PAK_RE = re.compile(r'^re_chunk_000(\.[a-z_0-9]+)?\.pak(\.patch_(\d+))?\.pak$', re.I)
# 根级 dll 只有在这些名字下才算「mod 自带的框架本体」——REFramework 的发布包就只有一个 dinput8.dll
ROOT_DLL_OK = {'dinput8.dll'}


# ---------------- 配置 ----------------
def load_cfg():
    try:
        with open(CFG, encoding='utf-8') as f:
            return json.load(f) or {}
    except Exception:
        return {}


def save_cfg(cfg):
    os.makedirs(APP_DIR, exist_ok=True)
    with open(CFG, 'w', encoding='utf-8') as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)


# ---------------- 装了什么（真相文件） ----------------
def _state_path():
    os.makedirs(STATE, exist_ok=True)
    return os.path.join(STATE, 'installed.json')


def load_installed():
    try:
        with open(_state_path(), encoding='utf-8') as f:
            return json.load(f) or {}
    except Exception:
        return {}


def save_installed(d):
    os.makedirs(STATE, exist_ok=True)
    p = _state_path()
    tmp = p + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(d, f, ensure_ascii=False, indent=2)
    os.replace(tmp, p)


# ---------------- 解压 ----------------
def _reg_path():
    """从注册表里问 WinRAR 装哪了（比猜路径可靠）。"""
    try:
        import winreg
    except Exception:
        return []
    out = []
    for hive, sub in ((winreg.HKEY_LOCAL_MACHINE, r'SOFTWARE\WinRAR'),
                      (winreg.HKEY_LOCAL_MACHINE, r'SOFTWARE\WOW6432Node\WinRAR'),
                      (winreg.HKEY_CURRENT_USER, r'SOFTWARE\WinRAR')):
        try:
            with winreg.OpenKey(hive, sub) as k:
                for name in ('exe64', 'exe32'):
                    try:
                        v = winreg.QueryValueEx(k, name)[0]
                        if v:
                            out.append(v)
                    except OSError:
                        pass
        except OSError:
            pass
    return out


def _drive_roots():
    """找出这台机器上所有存在的盘根，别把路径写死。"""
    roots = []
    for letter in 'CDEFGH':
        r = letter + ':\\'
        if os.path.isdir(r):
            roots.append(r)
    return roots


def find_extractor(kind):
    """找 UnRAR.exe 或 7z.exe。找到返回路径，没有返回 ''。"""
    names = (['UnRAR.exe', 'WinRAR.exe'] if kind == 'rar' else ['7z.exe', '7za.exe'])
    cands = []
    for reg in _reg_path():
        d = os.path.dirname(reg)
        cands += [os.path.join(d, n) for n in names]
    for root in _drive_roots():
        for sub in ('WinRAR', '7-Zip', 'Programs\\WinRAR', 'Programs\\7-Zip',
                    'Program Files\\WinRAR', 'Program Files\\7-Zip',
                    'Program Files (x86)\\WinRAR', 'Program Files (x86)\\7-Zip', ''):
            for n in names:
                cands.append(os.path.join(root, sub, n) if sub else os.path.join(root, n))
    for c in cands:
        if os.path.isfile(c):
            return c
    for n in names:                       # PATH 里也看一眼
        c = shutil.which(n)
        if c:
            return c
    return ''


def _external(exe, archive, dest, kind):
    """用外部解压器解到 dest。UnRAR 的目标目录要带反斜杠收尾。"""
    import subprocess
    if kind == 'rar':
        args = [exe, 'x', '-y', '-o+', os.path.abspath(archive), os.path.abspath(dest) + os.sep]
    else:
        args = [exe, 'x', '-y', f'-o{os.path.abspath(dest)}', os.path.abspath(archive)]
    pr = subprocess.run(args, capture_output=True, timeout=600,
                        creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    if pr.returncode not in (0, 1):
        msg = (pr.stdout or b'').decode('utf-8', 'replace') + (pr.stderr or b'').decode('utf-8', 'replace')
        raise RuntimeError(f'外部解压器失败（{os.path.basename(exe)}，退出码 {pr.returncode}）：{msg.strip()[:200]}')


def extract(archive, dest):
    low = archive.lower()
    if low.endswith('.zip'):
        with zipfile.ZipFile(archive) as z:
            z.extractall(dest)
        return 'zip'
    if low.endswith('.7z'):
        try:
            import py7zr
        except Exception:
            raise RuntimeError('这台机器没装 py7zr，解不了 .7z；装一下（pip install py7zr）或者手动转成 zip')
        with py7zr.SevenZipFile(archive, mode='r') as z:
            z.extractall(dest)
        return '7z'
    if low.endswith('.rar'):
        exe = find_extractor('rar')
        if not exe:
            raise RuntimeError('.rar 需要外部解压器：装了 WinRAR 或 7-Zip 就能自动用上，'
                               '否则先把包转成 zip/7z')
        _external(exe, archive, dest, 'rar')
        return 'rar'
    if low.endswith('.7z'):
        exe = find_extractor('7z')       # 有 7z.exe 就先用它，比 py7zr 快
        if exe:
            _external(exe, archive, dest, '7z')
            return '7z'
    raise RuntimeError(f'不认识的压缩格式：{os.path.basename(archive)}')


def _walk_files(root):
    out = []
    for dp, _dn, fns in os.walk(root):
        for fn in fns:
            full = os.path.join(dp, fn)
            rel = os.path.relpath(full, root).replace('\\', '/')
            out.append((full, rel))
    return out


def _strip_common_prefix(rels):
    """压缩包常常整体套一层文件夹（MyMod/reframework/...）。找出该剥掉的层数。"""
    if not rels:
        return 0
    tops = {r.split('/', 1)[0] for r in rels}
    if len(tops) == 1:
        top = next(iter(tops))
        first = [r for r in rels if r.split('/', 1)[0] == top]
        # 只有一个顶层且它下面还有内容 → 是包装层；但如果它本身就是 reframework/natives 则不能剥
        if any('/' in r for r in first) and top.lower() not in PASSTHRU:
            return 1
    return 0


MOD_DIRS = {'reframework', 'natives', 'reframework_data', 'mods', '_storage_', 'd3d12'}
SKIP_EXT = ('.txt', '.md', '.png', '.jpg', '.jpeg', '.url', '.ini')
SKIP_BASE = {'readme', 'license', 'changelog', 'modinfo', 'title', 'memo', 'preview'}


def route_rel(rel):
    """从包内路径里切出「相对游戏根」的那一段。

    MyMod/reframework/autorun/a.lua      → reframework/autorun/a.lua
    PERFECT Guard/natives/STM/x.sbnk     → natives/STM/x.sbnk     （多层包装也能切）
    返回 None 表示这段路径不归 mod 目录管。
    """
    parts = rel.replace('\\', '/').split('/')
    for i, part in enumerate(parts):
        if part.lower() in MOD_DIRS:
            return '/'.join(parts[i:])
    return None


def sts2_package(rels):
    """杀戮尖塔 2 风格的包：某个目录下同时有 <同名>.json（mod 清单）和 <同名>.dll。

    返回 (包内前缀目录, mod id)；不是这种包就返回 None。
    例：MultiplayerSaveSlots/MultiplayerSaveSlots.dll + .json → ('MultiplayerSaveSlots', 'MultiplayerSaveSlots')
    """
    files = {r.replace('\\', '/') for r in rels}
    names = {}
    for r in files:
        folder, _, base = r.rpartition('/')
        if base.lower().endswith('.json') and len(base) > 5:
            names.setdefault(folder, []).append(base[:-5])
    for folder, stems in names.items():
        for stem in stems:
            dll = (folder + '/' + stem + '.dll') if folder else (stem + '.dll')
            if dll in files:
                return folder, stem
    return None


def looks_like_mod(rels):
    """这堆相对路径像不像一个游戏 mod？"""
    if sts2_package(rels):
        return True
    for r in rels:
        low = r.lower().replace('\\', '/')
        if route_rel(low):
            return True
        base = os.path.basename(low)
        if base == 'modinfo.ini' or base in ROOT_DLL_OK:
            return True
        if low.endswith('.pak') and base != 'modinfo.ini':
            return True
    return False


def _skip(name):
    base = os.path.splitext(name)[0].lower()
    return base in SKIP_BASE or name.lower().endswith(SKIP_EXT)


def _expand_nested(root, depth=2):
    """把压缩包里的压缩包也解开（大整合包常见：zip 套 zip）。

    内层解到「和自己同名的目录」里，这样每一份内层包天然成为一个独立分支，
    后面选版本时能看清楚；解不开的留着不动，不硬来。
    """
    if depth <= 0:
        return
    for full, rel in list(_walk_files(root)):
        if not full.lower().endswith(('.zip', '.7z', '.rar')):
            continue
        sub = os.path.splitext(full)[0]
        try:
            os.makedirs(sub, exist_ok=True)
            extract(full, sub)
            os.remove(full)
            _expand_nested(sub, depth - 1)
        except Exception:
            shutil.rmtree(sub, ignore_errors=True)


def _prepare(archive):
    """解压 + 展开内层包。返回 (临时目录, [(full, rel)], kind)。调用方负责删临时目录。"""
    tmp = tempfile.mkdtemp(prefix='modman-')
    kind = extract(archive, tmp)
    _expand_nested(tmp)
    files = _walk_files(tmp)
    return tmp, files, kind


def variants(archive):
    """这个包里有几套可选的东西（分支版本 / 整合包里的多个 mod）。

    返回 [] 表示只有一套、不用选；否则每项 {'name': 顶层目录, 'count': 文件数}。
    """
    tmp, files, _kind = _prepare(archive)
    try:
        groups = {}
        for full, rel in files:
            r = rel.replace('\\', '/')
            if route_rel(r) is None and not os.path.basename(r).lower().endswith(('.pak', '.dll')):
                continue
            top = r.split('/', 1)[0] if '/' in r else '（根目录）'
            groups[top] = groups.get(top, 0) + 1
        if len(groups) <= 1:
            return []
        return [{'name': k, 'count': v} for k, v in sorted(groups.items(), key=lambda x: -x[1])]
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


PAK_MAX = 999          # re_chunk_000.pak.patch_NNN 的上限，超了就不该再装


def _targets_for(files, game_dir, variant=None, inner=None):
    """把 (full, rel) 列表算成目标清单。variant 给了就只取那个顶层目录下的。"""
    # variant_guard：选的这个目录里一个能写的文件都没有时（包结构和目录名对不上），
    # 与其装出 0 个文件让用户以为装好了，不如退回整包
    if variant and variant != '根目录':
        _has = any(rel.replace(chr(92), '/').startswith(variant + '/')
                   for _f, rel in files)
        if not _has:
            variant = None
    max_pak = 0
    for fn in os.listdir(game_dir):
        m = PAK_RE.match(fn)
        if m and m.group(3):
            max_pak = max(max_pak, int(m.group(3)))
    out, skipped = [], []
    sts2 = sts2_package([r for _f, r in files])
    for full, rel in files:
        r = rel.replace('\\', '/')
        if variant and variant != '（根目录）' and not r.startswith(variant + '/'):
            continue
        if inner and not r.startswith('mods/' + inner + '/'):
            continue
        # 杀戮尖塔 2：整包搬进 mods\<mod id>\，保留包内子目录（可能有 pck / png）
        if sts2:
            # 整合包：包内已经是 mods/<id>/...，直接按原路径写，别只认第一个 mod
            direct = route_rel(r)
            if direct and direct.startswith('mods/'):
                out.append({'src': full, 'rel': direct, 'size': os.path.getsize(full)})
                continue

            prefix, mod_id = sts2
            if prefix and not (r == prefix or r.startswith(prefix + '/')):
                continue
            sub = r[len(prefix) + 1:] if prefix else r
            if sub:
                rel_out = f'mods/{mod_id}/{sub}'
                out.append({'src': full, 'rel': rel_out, 'size': os.path.getsize(full)})
            continue
        name = os.path.basename(r)
        if _skip(name):
            skipped.append(r)
            continue
        target = route_rel(r)
        if target is None:
            if name.lower().endswith('.pak'):
                max_pak += 1
                if max_pak > PAK_MAX:
                    raise RuntimeError(
                        f'pak 补丁编号到上限了（{PAK_MAX}）。先把旧的补丁清掉再装，'
                        f'不然会盖掉之前那些 mod。')
                target = f're_chunk_000.pak.patch_{max_pak:03d}.pak'
            elif name.lower().endswith('.dll') and name.lower() in ROOT_DLL_OK:
                target = name
            else:
                skipped.append(r)
                continue
        out.append({'src': full, 'rel': target, 'size': os.path.getsize(full)})
    return out, skipped


def plan(archive, game_dir, variant=None, inner=None):
    """算出这个包会写哪些文件、覆盖还是新增。不动游戏目录。"""
    tmp, files, kind = _prepare(archive)
    try:
        rels = [r for _f, r in files]
        if not looks_like_mod(rels):
            return [], [], ('这个包不像 mod：没看到 reframework/ natives/ _storage_/ 这类目录，'
                            '也没有 .pak / modinfo.ini / dinput8.dll。可能是别的软件的安装包，先别装。')
        targets, skipped = _targets_for(files, game_dir, variant, inner)
        writes = []
        for t in targets:
            dst = os.path.join(game_dir, t['rel'].replace('/', os.sep))
            writes.append({'src': t['src'], 'rel': t['rel'], 'size': t['size'],
                           'action': 'overwrite' if os.path.exists(dst) else 'new'})
        note = f'{kind}：{len(writes)} 个文件会写入，{len(skipped)} 个忽略'
        if variant:
            note += f'（只装分支「{variant}」）'
        return writes, skipped, note
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def install(archive, game_dir, label='', variant=None, inner=None):
    """装。返回 (ok, 消息, 记录)。覆盖前先备份、再写 installed.json。"""
    game_dir = os.path.abspath(game_dir)
    if not os.path.isdir(game_dir):
        raise RuntimeError(f'游戏目录不存在：{game_dir}')
    base_id = re.sub(r'[^\w.-]+', '_', os.path.splitext(os.path.basename(archive))[0])[:60]
    mod_id = inner if inner else base_id
    if variant:
        mod_id = (mod_id + '__' + re.sub(r'[^\w.-]+', '_', variant))[:90]
    installed = load_installed()
    if mod_id in installed:
        uninstall(mod_id, game_dir)            # 更新 = 先撤旧的，再装新的
        installed = load_installed()

    tmp, files, kind = _prepare(archive)
    try:
        rels = [r for _f, r in files]
        if not looks_like_mod(rels):
            raise RuntimeError('这个包不像 mod（没看到 reframework/ natives/ 这类目录，'
                               '也没有 .pak / modinfo.ini），为了不把游戏目录搞乱，没有装。')
        targets, _skipped = _targets_for(files, game_dir, variant, inner)
        # 筛完一个文件都不剩 = 什么也没装上。以前这里照样写记录、还报「装好了」，
        # 界面上就是一行 0 个文件的记录，看起来像装成功。宁可失败说清楚。
        if not targets:
            hint = ''
            if variant:
                hint = f'分支「{variant}」里没有能落的文件；换成整包再试一次。'
            elif inner:
                hint = f'没找到 mod「{inner}」的目录。'
            else:
                hint = '包里的文件都不认识（没有 reframework/ natives/ .pak / dll 这类落点）。'
            raise RuntimeError(f'筛出来 0 个文件，什么都没装。{hint}')

        # 整合包里每个 mod 各自记一条：右边列表才会是一个一个的，而不是一整包
        groups = {}
        for t in targets:
            m = re.match(r'^mods/([^/]+)/', t['rel'])
            if m:
                groups.setdefault(m.group(1), []).append(t)
        if len(groups) >= 2:
            plan = [(mid, ts) for mid, ts in groups.items()]
            single = False
        else:
            plan = [(mod_id, targets)]
            single = True

        bad = []
        last = None
        for rec_id, ts in plan:
            bakdir = os.path.join(STATE, 'backups', rec_id)
            rec = {'id': rec_id, 'label': rec_id, 'archive': os.path.abspath(archive),
                   'variant': variant or '',
                   'installed_at': time.strftime('%Y-%m-%d %H:%M:%S'), 'files': [], 'backups': []}
            for t in ts:
                target = t['rel']
                if target in rec['files']:
                    continue
                dst = os.path.join(game_dir, target.replace('/', os.sep))
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                if os.path.exists(dst):
                    b = os.path.join(bakdir, target.replace('/', os.sep))
                    os.makedirs(os.path.dirname(b), exist_ok=True)
                    shutil.copy2(dst, b)
                    rec['backups'].append(target)
                shutil.copy2(t['src'], dst)
                try:
                    os.utime(dst, None)     # 修改时间设成现在，别把包里的原始日期带过来
                except OSError:
                    pass
                if os.path.getsize(dst) != t['size']:
                    bad.append(target)      # 写后校验：大小对不上就记下来
                rec['files'].append(target)
            installed[rec_id] = rec
            last = rec
        save_installed(installed)
        tail = f'（分支「{variant}」）' if variant else ''
        total_files = sum(len(r['files']) for r in (installed[i] for i, _ in plan))
        if single:
            rec = last
            msg = f'装好了{tail}「{rec["label"]}」：{len(rec["files"])} 个文件（备份 {len(rec["backups"])} 个）'
        else:
            msg = (f'整合包装好了{tail}：拆成 {len(plan)} 个 mod（' +
                   '、'.join(i for i, _ in plan) + f'），共 {total_files} 个文件')
        if bad:
            msg += f'，但 {len(bad)} 个文件写后校验没对上：{bad[:3]}'
            return False, msg, last
        return True, msg, last
    finally:
        shutil.rmtree(tmp, ignore_errors=True)



def split_bundle(archive, out_dir):
    """把一个整合包拆成「一个 mod 一个 zip」，写到 out_dir。

    兼容包内嵌 zip：先解压、再把内层 zip 递归展开（跟安装时同一套逻辑）。
    返回 (ok, 消息, 产出列表)。
    """
    out_dir = os.path.abspath(out_dir)
    os.makedirs(out_dir, exist_ok=True)
    tmp, files, _kind = _prepare(archive)
    made = []
    try:
        groups = {}
        for full, rel in files:
            r = rel.replace('\\', '/')
            m = re.match(r'^mods/([^/]+)/', r)
            if m:
                groups.setdefault(m.group(1), []).append((full, r[len('mods/' + m.group(1) + '/'):]))
                continue
            # 单 mod 裸包：按顶层目录分组（或根目录）
            top = r.split('/', 1)[0] if '/' in r else ''
            if _skip(os.path.basename(r)) or os.path.basename(r).lower() == 'modman-bundle.json':
                continue
            groups.setdefault(top or '_root', []).append((full, r if not top else r[len(top) + 1:]))

        for name, items in groups.items():
            if not items:
                continue
            safe = re.sub(r'[^\w.-]+', '_', name)[:60] or 'mod'
            dst = os.path.join(out_dir, safe + '.zip')
            with zipfile.ZipFile(dst, 'w', zipfile.ZIP_DEFLATED) as z:
                for full, sub in items:
                    z.write(full, os.path.join(safe, sub.replace('/', os.sep)))
            made.append(dst)
        return len(made) > 0, f'拆出 {len(made)} 个包：' + '、'.join(os.path.basename(x) for x in made), made
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def repack(game_dir, files, dest_zip):
    """反向：把游戏目录里的一组相对路径打成 zip（目录会展开成内容）。

    返回 (ok, 消息, 文件数)。不碰游戏目录，只写 dest_zip。
    """
    game_dir = os.path.abspath(game_dir)
    items = []
    for rel in files:
        rel = (rel or '').replace('\\', '/')
        if not rel:
            continue
        full = os.path.join(game_dir, rel.replace('/', os.sep))
        if os.path.isdir(full):
            for r, _d, fs in os.walk(full):
                for f in fs:
                    p = os.path.join(r, f)
                    items.append((p, os.path.relpath(p, game_dir).replace('\\', '/')))
        elif os.path.isfile(full):
            items.append((full, rel))
    if not items:
        return False, '这些文件在游戏目录里已经不存在了', 0
    d = os.path.dirname(dest_zip)
    if d:
        os.makedirs(d, exist_ok=True)
    with zipfile.ZipFile(dest_zip, 'w', zipfile.ZIP_DEFLATED) as z:
        for p, arc in items:
            z.write(p, arc)
    return True, f'打包 {len(items)} 个文件 → {os.path.basename(dest_zip)}', len(items)


def _archive_mod_id(archive, variant=None):
    mid = re.sub(r'[^\w.-]+', '_', os.path.splitext(os.path.basename(archive))[0])[:60]
    if variant:
        mid = (mid + '__' + re.sub(r'[^\w.-]+', '_', variant))[:90]
    return mid


def batch_plan(archives, game_dir, variants=None):
    """预检：不动游戏目录，只说清楚每个包会做什么、会跟谁撞。

    返回 {'items': [...], 'paks_needed': n, 'conflicts': [(rel, [包名...])], 'ok': bool}
    """
    variants = variants or {}
    items, owners = [], {}
    paks_needed = 0
    # 预检要模拟「排队」：编号从当前最大值开始一个个往后发，否则每个包都显示同一个号
    max_pak_now = 0
    for fn in os.listdir(game_dir):
        m = PAK_RE.match(fn)
        if m and m.group(3):
            max_pak_now = max(max_pak_now, int(m.group(3)))
    run_pak = max_pak_now
    for a in archives:
        v = variants.get(a)
        name = os.path.basename(a)
        item = {'archive': a, 'name': name, 'mod_id': _archive_mod_id(a, v),
                'ok': False, 'note': '', 'writes': [], 'paks': 0, 'reason': ''}
        try:
            writes, _sk, note = plan(a, game_dir, v)
            if not writes:
                item['reason'] = note or '没有可写的文件'
            else:
                item['ok'] = True
                item['note'] = note
                rels = []
                npak = 0
                for w in writes:
                    rel = w['rel']
                    if rel.lower().endswith('.pak') and rel.lower().startswith('re_chunk_000'):
                        run_pak += 1
                        npak += 1
                        rel = f're_chunk_000.pak.patch_{run_pak:03d}.pak'
                    rels.append(rel)
                item['writes'] = rels
                item['paks'] = npak
                paks_needed += npak
                for w, rel in zip(writes, rels):
                    owners.setdefault(rel.lower(), []).append(name)
        except Exception as e:
            item['reason'] = f'{type(e).__name__}: {e}'
            item['blocked_by_pak_cap'] = '上限' in str(e)
            # 就算算不出完整清单，也把「这个包里有几个 pak」数出来，报给用户看
            try:
                tmp, files, _kind = _prepare(a)
                try:
                    n = sum(1 for _f, r in files if r.lower().endswith('.pak'))
                finally:
                    shutil.rmtree(tmp, ignore_errors=True)
                item['paks'] = n
                paks_needed += n
            except Exception:
                pass
        items.append(item)

    conflicts = [(rel, names) for rel, names in owners.items() if len(names) > 1]
    capped = any(i.get('blocked_by_pak_cap') for i in items)
    fits = (max_pak_now + paks_needed <= PAK_MAX) and not capped
    return {'items': items, 'paks_needed': paks_needed, 'paks_used': max_pak_now,
            'fits': fits, 'conflicts': conflicts,
            'ok': bool(items) and all(i['ok'] for i in items) and fits}


def install_many(archives, game_dir, variants=None, on_step=None, should_stop=None):
    """排队装：串行、单包事务。

    返回 {'results': [...], 'ok': n, 'failed': n, 'stopped': bool}
    """
    variants = variants or {}
    pre = batch_plan(archives, game_dir, variants)
    if not pre['fits']:
        raise RuntimeError(
            f'pak 补丁编号不够：现在已经用到 {pre["paks_used"]}，这批还要 {pre["paks_needed"]} 个'
            f'（上限 {PAK_MAX}）。先清掉旧补丁再排队。')
    total = len(archives)
    results = []
    stopped = False
    for i, a in enumerate(archives, 1):
        if should_stop and should_stop():
            stopped = True
            break
        name = os.path.basename(a)
        if on_step:
            on_step('start', i, total, name, None)
        try:
            ok, msg, rec = install(a, game_dir, variant=variants.get(a))
            results.append({'archive': a, 'name': name, 'ok': ok, 'msg': msg})
            if on_step:
                on_step('done', i, total, name, {'ok': ok, 'msg': msg})
        except Exception as e:
            msg = f'{type(e).__name__}: {e}'
            results.append({'archive': a, 'name': name, 'ok': False, 'msg': msg})
            if on_step:
                on_step('error', i, total, name, {'ok': False, 'msg': msg})
    ok_n = sum(1 for r in results if r['ok'])
    return {'results': results, 'ok': ok_n, 'failed': len(results) - ok_n, 'stopped': stopped}


def uninstall(mod_id, game_dir):
    """撤：删自己装的文件，还原备份。返回 (ok, 消息)。"""
    installed = load_installed()
    rec = installed.get(mod_id)
    if not rec:
        return False, f'没有「{mod_id}」的安装记录'
    game_dir = os.path.abspath(game_dir)
    gone, restored = 0, 0
    for rel in rec.get('files', []):
        dst = os.path.join(game_dir, rel.replace('/', os.sep))
        bak = os.path.join(STATE, 'backups', mod_id, rel.replace('/', os.sep))
        if os.path.exists(bak):
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            shutil.copy2(bak, dst)
            os.remove(bak)
            restored += 1
        elif os.path.exists(dst):
            try:
                os.remove(dst)
                gone += 1
                # 顺手清空变空的目录（只清到游戏根为止）
                d = os.path.dirname(dst)
                while os.path.abspath(d) != game_dir and os.path.isdir(d) and not os.listdir(d):
                    os.rmdir(d)
                    d = os.path.dirname(d)
            except Exception:
                pass
    bdir = os.path.join(STATE, 'backups', mod_id)
    if os.path.isdir(bdir):
        shutil.rmtree(bdir, ignore_errors=True)
    installed.pop(mod_id, None)
    save_installed(installed)
    return True, f'撤掉了「{rec.get("label")}」：删 {gone} 个、还原 {restored} 个'


# ---------------- 猜游戏 / 预设 ----------------
# 判据是「游戏根里能看到的标志物」，不联网、不靠猜名字
DOMAIN_SIGNS = [
    # (Nexus 域名, 说明, 判定函数)
    ('slaythespire2', 'Slay the Spire 2',
     lambda d: os.path.isfile(os.path.join(d, 'SlayTheSpire2.exe'))),
    ('monsterhunterwilds', 'Monster Hunter Wilds',
     lambda d: os.path.isdir(os.path.join(d, 'reframework')) and
               (os.path.isfile(os.path.join(d, 're_chunk_000.pak')) or
                os.path.isfile(os.path.join(d, 'MonsterHunterWilds.exe')))),
    ('skyrimspecialedition', 'Skyrim Special Edition',
     lambda d: os.path.isfile(os.path.join(d, 'Data', 'Skyrim.esm'))),
    ('fallout4', 'Fallout 4',
     lambda d: os.path.isfile(os.path.join(d, 'Data', 'Fallout4.esm'))),
    ('stardewvalley', 'Stardew Valley',
     lambda d: os.path.isfile(os.path.join(d, 'Stardew Valley.exe'))),
    ('cyberpunk2077', 'Cyberpunk 2077',
     lambda d: os.path.isdir(os.path.join(d, 'archive', 'pc'))
               and os.path.isfile(os.path.join(d, 'bin', 'x64', 'Cyberpunk2077.exe'))),
    ('thewitcher3', 'The Witcher 3',
     lambda d: os.path.isfile(os.path.join(d, 'bin', 'x64', 'witcher3.exe'))),
    ('eldenring', 'Elden Ring',
     lambda d: os.path.isfile(os.path.join(d, 'eldenring.exe'))),
    ('monsterhunterrise', 'Monster Hunter Rise',
     lambda d: os.path.isfile(os.path.join(d, 'MonsterHunterRise.exe'))),
    ('baldursgate3', 'Baldur\'s Gate 3',
     lambda d: os.path.isfile(os.path.join(d, 'bin', 'bg3.exe')) or
               os.path.isfile(os.path.join(d, 'bg3.exe'))),
    ('residentevil4', 'Resident Evil 4',
     lambda d: os.path.isfile(os.path.join(d, 're_chunk_000.pak'))),
]

# Steam 的 appid → Nexus 域名（只放我确定的那几个）
STEAM_APP_DOMAIN = {
    '2868840': 'slaythespire2',
    '2246340': 'monsterhunterwilds',
    '489830': 'skyrimspecialedition',
    '377160': 'fallout4',
    '413150': 'stardewvalley',
    '1091500': 'cyberpunk2077',
    '292030': 'thewitcher3',
    '1245620': 'eldenring',
    '1446780': 'monsterhunterrise',
    '1086940': 'baldursgate3',
    '2050650': 'residentevil4',
}


def _steam_appid(game_dir):
    """顺着路径往上找 steamapps/*.acf，看哪个的 installdir 等于这一层目录名。"""
    d = os.path.abspath(game_dir)
    for _ in range(4):
        parent = os.path.dirname(d)
        sa = os.path.join(parent, 'steamapps')
        if os.path.isdir(sa):
            want = os.path.basename(d).lower()
            for fn in os.listdir(sa):
                if not fn.endswith('.acf'):
                    continue
                try:
                    txt = io.open(os.path.join(sa, fn), encoding='utf-8', errors='replace').read()
                except Exception:
                    continue
                if re.search(r'"installdir"\s+"' + re.escape(os.path.basename(d)) + r'"', txt, re.I):
                    m = re.search(r'"(\d+)"\s+' + r'"', txt[:200])
                    return fn.replace('appmanifest_', '').replace('.acf', '')
        d = parent
        if os.path.dirname(d) == d:
            break
    return ''


def detect_domain(game_dir):
    """从游戏根猜 Nexus 域名。返回 (domain, 依据)；猜不出返回 ('', 原因)。"""
    if not os.path.isdir(game_dir):
        return '', '游戏目录不存在'
    for domain, label, fn in DOMAIN_SIGNS:
        try:
            if fn(game_dir):
                return domain, label
        except Exception:
            continue
    appid = _steam_appid(game_dir)
    if appid and appid in STEAM_APP_DOMAIN:
        return STEAM_APP_DOMAIN[appid], f'Steam appid {appid}'
    return '', '这个游戏我认不出来'


# ---------------- 预设 ----------------
def load_presets(cfg=None):
    cfg = cfg or load_cfg()
    out = []
    for p in cfg.get('presets') or []:
        if isinstance(p, dict) and p.get('game'):
            out.append({'name': p.get('name') or os.path.basename(p['game']),
                        'game': p['game'], 'mods': p.get('mods', ''),
                        'domain': p.get('domain', '')})
    return out


def save_preset(entry, cfg=None):
    """加/更新一个预设（同名覆盖）。"""
    cfg = cfg if cfg is not None else load_cfg()
    presets = load_presets(cfg)
    presets = [p for p in presets if p['name'] != entry['name']]
    presets.append({'name': entry['name'], 'game': entry['game'],
                    'mods': entry.get('mods', ''), 'domain': entry.get('domain', '')})
    cfg['presets'] = presets
    save_cfg(cfg)
    return presets


def drop_preset(name, cfg=None):
    cfg = cfg if cfg is not None else load_cfg()
    cfg['presets'] = [p for p in load_presets(cfg) if p['name'] != name]
    save_cfg(cfg)
    return cfg['presets']


# ---------------- Nexus（可选）----------------
NEXUS_BASE = 'https://api.nexusmods.com/v1'
NEXUS_DOMAIN_DEFAULT = 'monsterhunterwilds'


def nexus_key(cfg=None):
    """API key 从哪来：config.json 的 nexusKey，或者程序目录下的 nexus.key 文件。"""
    cfg = cfg or load_cfg()
    k = (cfg.get('nexusKey') or '').strip()
    if k:
        return k
    f = os.path.join(APP_DIR, 'nexus.key')
    if os.path.isfile(f):
        try:
            return io.open(f, encoding='utf-8').read().strip()
        except Exception:
            return ''
    return ''


def nexus_domain(cfg=None):
    cfg = cfg or load_cfg()
    return (cfg.get('nexusGame') or NEXUS_DOMAIN_DEFAULT).strip()


def mod_id_from_name(name):
    """从 Nexus 的下载文件名里抠出 mod id。

    MHWilds Overlay-81-1-14-1771972047.zip            → 81
    AutoFixCamps-70-1-0-1740718177.zip                → 70
    CatLib 65 1.14.0 2026-08-21T16-31Z DjZizUuxY.zip  → 65
    认不出返回 None（不知道 id 就不瞎猜）。
    """
    base = os.path.splitext(name)[0]
    parts = [x for x in re.split(r'[-_\s]+', base) if x]
    for i, part in enumerate(parts):
        if not re.fullmatch(r'\d{1,7}', part or ''):
            continue
        # 后面还得跟着「版本」或「时间戳」，不然可能是名字里的数字
        nxt = parts[i + 1] if i + 1 < len(parts) else ''
        if re.fullmatch(r'\d{1,4}', nxt or '') or re.fullmatch(r'\d+\.\d+.*', nxt or ''):
            return int(part)
        # REFramework-93-Nightly01240-1771999635 这种：后面跟着 10 位时间戳
        if any(re.fullmatch(r'\d{10}', x or '') for x in parts[i + 1:]):
            return int(part)
    return None


def _ver_tuple(v):
    return tuple(int(x) for x in re.findall(r'\d+', str(v or ''))[:4])


def nexus_validate(key=None, timeout=15):
    """验 key 能不能用。返回 (ok, 说明)。"""
    key = (key or nexus_key()).strip()
    if not key:
        return False, '没有填 key'
    import json as _json
    import urllib.request
    req = urllib.request.Request(f'{NEXUS_BASE}/users/validate.json',
                                 headers={'apikey': key, 'User-Agent': 'modman/1.0'})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            d = _json.loads(r.read().decode('utf-8', 'replace'))
        who = d.get('name') or '（没返回用户名）'
        pre = '会员' if d.get('is_premium') else '普通账号'
        return True, f'可用：{who}（{pre}）'
    except urllib.error.HTTPError as e:
        return False, {401: 'key 无效', 403: '没权限', 429: '被限流了'}.get(e.code, f'HTTP {e.code}')
    except Exception as e:
        return False, f'{type(e).__name__}: {e}'


def _build_no(text):
    """从 'Nightly01240' 这种里抠出构建号 1240；抠不出返回 None。"""
    m = re.search(r'[Nn]ightly[\s._-]*0*(\d+)', str(text or ''))
    if m:
        return int(m.group(1))
    m = re.search(r'\b0*(\d{3,})\b', str(text or ''))
    return int(m.group(1)) if m else None


def _name_epoch(name):
    """从文件名里的 10 位 Unix 时间戳取日期（Nexus 的 <名字>-<id>-<版本>-<时间戳> 格式）。"""
    for m in re.finditer(r'\b(1[5-9]\d{8})\b', str(name or '')):
        return int(m.group(1))
    return None


def nexus_latest(archive, timeout=20):
    """问 Nexus 这个包的最新版本。返回 dict(status, local, remote, url, error)。

    status: newer / same / older / noid / nokey / error
    """
    key = nexus_key()
    name = os.path.basename(archive)
    local = guess_version(name)
    if not key:
        return {'status': 'nokey', 'local': local, 'remote': '', 'url': '', 'error': '没有 API key'}
    mid = mod_id_from_name(name)
    if not mid:
        return {'status': 'noid', 'local': local, 'remote': '', 'url': '',
                'error': '文件名里认不出 Nexus mod id'}
    import json as _json
    import urllib.request
    url = f'{NEXUS_BASE}/games/{nexus_domain()}/mods/{mid}.json'
    req = urllib.request.Request(url, headers={'apikey': key, 'User-Agent': 'modman/1.0'})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            data = _json.loads(r.read().decode('utf-8', 'replace'))
    except urllib.error.HTTPError as e:
        msg = {401: 'key 无效或没权限', 403: '没权限', 404: 'Nexus 上没有这个 mod',
               429: '被限流了，过一会儿再查'}.get(e.code, f'HTTP {e.code}')
        return {'status': 'error', 'local': local, 'remote': '', 'url': '', 'error': msg}
    except Exception as e:
        return {'status': 'error', 'local': local, 'remote': '', 'url': '',
                'error': f'{type(e).__name__}: {e}'}
    remote = str(data.get('version') or '')
    page = f"https://www.nexusmods.com/{nexus_domain()}/mods/{mid}"
    if not remote:
        return {'status': 'error', 'local': local, 'remote': '', 'url': page,
                'error': 'Nexus 没返回版本号'}
    lt, rt = _ver_tuple(local), _ver_tuple(remote)
    basis = ''
    if lt and rt:
        basis = '版本号'
        status = 'newer' if rt > lt else ('same' if rt == lt else 'older')
    else:
        # 版本号不是数字（REFramework 的 "Nightly01240"）：先比构建号，再比日期
        lb, rb = _build_no(local or name), _build_no(remote)
        if lb is not None and rb is not None:
            basis = '构建号'
            status = 'newer' if rb > lb else ('same' if rb == lb else 'older')
        else:
            le, re_ = _name_epoch(name), int(data.get('updated_timestamp') or 0) or None
            if le and re_:
                basis = '日期'
                status = 'newer' if re_ > le else ('same' if re_ == le else 'older')
            else:
                basis = ''
                status = 'unknown'
    return {'status': status, 'local': local, 'remote': remote, 'url': page,
            'error': '', 'mod_id': mid, 'basis': basis}


def scan_game(game_dir, keep_paks=()):
    """扫游戏目录，看「实际装了什么」。不依赖本程序的安装记录——手动装的也要看得见。

    分几类：
      script   reframework/autorun 下的东西（目录=一个 mod，单个 lua 也算一个）
      loose    natives/ 下的松散文件（按顶层子目录归堆）
      loader   根上的 d8/框架 dll
      pak      根上的 re_chunk 补丁
    """
    out = []
    auto = os.path.join(game_dir, 'reframework', 'autorun')
    if os.path.isdir(auto):
        for n in sorted(os.listdir(auto)):
            full = os.path.join(auto, n)
            if os.path.isdir(full):
                cnt = sum(len(f) for _r, _d, f in os.walk(full))
                out.append({'kind': 'script', 'name': n, 'path': f'reframework/autorun/{n}',
                            'detail': f'{cnt} 个文件'})
            else:
                out.append({'kind': 'script', 'name': n, 'path': f'reframework/autorun/{n}',
                            'detail': f'{os.path.getsize(full)} B'})
    nat = os.path.join(game_dir, 'natives')
    if os.path.isdir(nat):
        for sub in sorted(os.listdir(nat)):
            full = os.path.join(nat, sub)
            cnt = sum(len(f) for _r, _d, f in os.walk(full)) if os.path.isdir(full) else 1
            out.append({'kind': 'loose', 'name': sub, 'path': f'natives/{sub}',
                        'detail': f'{cnt} 个文件'})
    # ---- 通用 mods 目录（杀戮尖塔 2 这类：mods/<mod id>/<id>.dll + <id>.json）----
    mods_dir = os.path.join(game_dir, 'mods')
    if os.path.isdir(mods_dir):
        for n in sorted(os.listdir(mods_dir)):
            full = os.path.join(mods_dir, n)
            if os.path.isdir(full):
                files = []
                for _r, _d, fs in os.walk(full):
                    files += fs
                if not any(f.lower().endswith(('.dll', '.json', '.pck')) for f in files):
                    continue
                out.append({'kind': 'mods-dir', 'name': n, 'path': f'mods/{n}',
                            'detail': f'{len(files)} 个文件'})
            elif n.lower().endswith(('.dll', '.pck')):
                out.append({'kind': 'mods-dir', 'name': n, 'path': f'mods/{n}',
                            'detail': f'{os.path.getsize(full)} B'})
    # ---- BepInEx 插件（别的游戏常见）----
    bep = os.path.join(game_dir, 'BepInEx', 'plugins')
    if os.path.isdir(bep):
        for n in sorted(os.listdir(bep)):
            if n.startswith('.') or n.lower() == 'microsoft':
                continue
            full = os.path.join(bep, n)
            cnt = sum(len(f) for _r, _d, f in os.walk(full)) if os.path.isdir(full) else 1
            out.append({'kind': 'bepinex', 'name': n, 'path': f'BepInEx/plugins/{n}',
                        'detail': f'{cnt} 个文件'})
    paks, pak_bytes = 0, 0
    hide_pak = bool(load_cfg().get('hidePak'))
    for n in sorted(os.listdir(game_dir)):
        low = n.lower()
        full = os.path.join(game_dir, n)
        if not os.path.isfile(full):
            continue
        if low in ('dinput8.dll', 'd3d11.dll', 'dxgi.dll', 'winmm.dll'):
            out.append({'kind': 'loader', 'name': n, 'path': n,
                        'detail': f'{os.path.getsize(full)/1024/1024:.1f} MB'})
        elif low.endswith('.pak') and 'patch' in low:
            if n.lower() in keep_paks:      # 自己装的 pak 型 mod：就算隐藏本体也要单独列出来
                out.append({'kind': 'pak-mod', 'name': n, 'path': n,
                            'detail': f'{os.path.getsize(full)/1024/1024:.1f} MB'})
            else:
                paks += 1
                pak_bytes += os.path.getsize(full)
    if paks and not hide_pak:   # 几十个 pak 全列出来会淹掉右栏，聚成一行；设置里也能直接关掉
        out.append({'kind': 'pak', 'name': f'{paks} 个 pak 补丁',
                    'path': 're_chunk_000.pak.patch_*.pak',
                    'detail': f'合计 {pak_bytes/1024/1024/1024:.1f} GB'})
    return out


def version_tuple(v):
    """把 'v1.2.0' / 'modman-1.2.0-win64' 拆成可比的数字元组。"""
    nums = re.findall(r'\d+', str(v or ''))
    return tuple(int(x) for x in nums[:4])


def github_latest_release(repo=None, timeout=20):
    """拉 GitHub 最新 release（失败会抛异常，调用方自己兜）。"""
    repo = repo or GITHUB_REPO
    url = f'https://api.github.com/repos/{repo}/releases/latest'
    req = urllib.request.Request(url, headers={
        'User-Agent': 'modman-updater',
        'Accept': 'application/vnd.github+json',
    })
    with urllib.request.urlopen(req, timeout=timeout) as r:
        data = json.load(r)
    assets = [{'name': a.get('name') or '',
               'url': a.get('browser_download_url') or '',
               'size': a.get('size') or 0}
              for a in data.get('assets', [])]
    return {'tag': data.get('tag_name') or '',
            'name': data.get('name') or '',
            'notes': data.get('body') or '',
            'url': data.get('html_url') or '',
            'assets': assets}


def download_file(url, dest, on_progress=None, timeout=180):
    """下载到 dest，边下边回调 (已下字节, 总字节)。"""
    req = urllib.request.Request(url, headers={'User-Agent': 'modman-updater'})
    with urllib.request.urlopen(req, timeout=timeout) as r, open(dest, 'wb') as f:
        total = int(r.headers.get('Content-Length') or 0)
        got = 0
        while True:
            chunk = r.read(262144)
            if not chunk:
                break
            f.write(chunk)
            got += len(chunk)
            if on_progress:
                on_progress(got, total)
    return dest


def guess_version(name):
    """从文件名里猜版本，只作提示，不参与「要不要更新」的判断。

    先找带点的版本（2.4.7 / 1.14.0）；找不到再按 Nexus 的 <modid>-<主>-<次>-<时间戳> 拆。
    文件名里常有日期（2026-09-13），一定要排除，不然会当成版本。
    """
    base = os.path.splitext(name)[0]
    # 去掉日期/时间戳这类噪音
    base = re.sub(r'\b20\d{2}[-_.]\d{1,2}[-_.]\d{1,2}[^\s]*', ' ', base)
    base = re.sub(r'\b\d{10}\b', ' ', base)
    m = re.search(r'(?<![\d.])(\d+\.\d+(?:\.\d+)*)(?![\d.])', base)
    if m:
        return m.group(1)
    parts = [x for x in re.split(r'[\s_-]+', base) if x]
    nums = [x for x in parts if re.fullmatch(r'\d{1,4}', x)]
    mid = mod_id_from_name(name)          # 开头的 mod id 不是版本
    if mid is not None and nums and nums[0] == str(mid):
        nums = nums[1:]
    if len(nums) >= 2:
        # Nexus 文件名开头那个大数是 mod id（比如 349），不是版本；丢掉再取
        if len(nums[0]) >= 3 and len(nums) >= 3:
            nums = nums[1:]
        return '.'.join(nums[-2:])
    return nums[-1] if nums else ''


def _diff_one(archive, game_dir, variant=None):
    writes, _skipped, note = plan(archive, game_dir, variant)
    changed, missing, same = [], [], 0
    for w in writes:
        dst = os.path.join(game_dir, w['rel'].replace('/', os.sep))
        if not os.path.exists(dst):
            missing.append(w['rel'])
        elif w.get('size') is not None and os.path.getsize(dst) != w['size']:
            changed.append(w['rel'])
        else:
            same += 1
    if changed:
        status = 'update'
    elif missing and same == 0:
        status = 'new'
    elif missing:
        status = 'update'
    else:
        status = 'same'
    return {'status': status, 'changed': changed, 'missing': missing, 'same': same,
            'total': len(writes), 'note': note, 'variant': variant or ''}



def diff_virtual(archive, game_dir, inner):
    """整合包里「虚拟条目」的状态：按 inner 只看这个 mod 的文件。

    返回跟 diff_archive 同形状的 dict（status: same / update / new / unknown）。
    """
    try:
        writes, _sk, _note = plan(archive, game_dir, inner=inner)
    except Exception as e:
        return {'status': 'unknown', 'changed': [], 'missing': [], 'same': 0, 'total': 0,
                'version': guess_version(os.path.basename(archive)), 'note': f'{type(e).__name__}: {e}',
                'variant': '', 'variants': []}
    changed, missing = [], []
    for w in writes:
        dst = os.path.join(game_dir, w['rel'].replace('/', os.sep))
        if not os.path.isfile(dst):
            missing.append(w['rel'])
        elif os.path.getsize(dst) != w['size']:
            changed.append(w['rel'])
    total = len(writes)
    if not changed and not missing and total:
        status = 'same'
    elif len(missing) == total:
        status = 'new'
    else:
        status = 'update'
    return {'status': status, 'changed': changed, 'missing': missing,
            'same': total - len(changed) - len(missing), 'total': total,
            'version': guess_version(os.path.basename(archive)), 'note': '',
            'variant': '', 'variants': []}

def diff_archive(archive, game_dir):
    """这个包相对游戏目录是什么状态。有分支时：任一分支持平就算「已最新」。"""
    ver = guess_version(os.path.basename(archive))
    try:
        vs = variants(archive)
    except Exception as e:
        return {'status': 'unknown', 'changed': [], 'missing': [], 'same': 0, 'total': 0,
                'version': ver, 'note': f'{type(e).__name__}: {e}', 'variant': '', 'variants': []}
    if not vs:
        r = _diff_one(archive, game_dir)
        r['version'] = ver
        r['variants'] = []
        return r
    results = []
    for v in vs:
        r = _diff_one(archive, game_dir, v['name'])
        r['name'] = v['name']
        results.append(r)
    same = [r for r in results if r['status'] == 'same']
    pick = (same or results)[0]
    out = dict(pick)
    out['version'] = ver
    out['variants'] = results
    if same:
        out['status'] = 'same'
        out['note'] = f'分支「{same[0]["name"]}」已经和游戏一致'
    else:
        out['status'] = 'update' if any(r['status'] == 'update' for r in results) else 'new'
    return out


def export_bundle(dest_zip, files, game_dir, parts=None):
    """把游戏里的一批文件打成一个 zip（整合包），能再用 install() 装回去。

    files 是相对游戏根的路径；另外写一个 modman-bundle.json 记来源（只给人看，安装不依赖它）。
    """
    import datetime
    game_dir = os.path.abspath(game_dir)
    written, missing = 0, []
    manifest = {'made_by': 'modman', 'game': os.path.basename(game_dir),
                'created': datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
                'parts': parts or [], 'files': []}
    with zipfile.ZipFile(dest_zip, 'w', zipfile.ZIP_DEFLATED, compresslevel=6) as z:
        for rel in files:
            src = os.path.join(game_dir, rel.replace('/', os.sep))
            if not os.path.isfile(src):
                missing.append(rel)
                continue
            z.write(src, rel)
            manifest['files'].append({'rel': rel, 'size': os.path.getsize(src)})
            written += 1
        z.writestr('modman-bundle.json', json.dumps(manifest, ensure_ascii=False, indent=2))
    if not written:
        return False, '一个文件都没打进去（目标不存在？）', 0, missing
    msg = f'导出完成：{written} 个文件 → {os.path.basename(dest_zip)}'
    if missing:
        msg += f'（{len(missing)} 个文件没找到，已跳过）'
    return True, msg, written, missing


def _bundle_mod_names(path):
    """zip 里如果有多个 mods/<id>/ 目录，返回这些 id；不是整合包就返回 []。

    只读 zip 的目录表，不解压，很快。7z/rar 不认（没有现成的目录读取）。
    """
    if not path.lower().endswith('.zip'):
        return []
    try:
        with zipfile.ZipFile(path) as z:
            names = set()
            for n in z.namelist():
                r = n.replace('\\', '/')
                if r.startswith('mods/'):
                    parts = r.split('/')
                    if len(parts) >= 2 and parts[1]:
                        names.add(parts[1])
            return sorted(names) if len(names) >= 2 else []
    except Exception:
        return []



_MIGRATED = [False]


def migrate_installed_splits():
    """老记录里「一整个整合包算一条」的，按 mods/<id>/ 拆成多条。

    只改账本，不动游戏文件——所以已经装好的整合包也会立刻在右边显示成一个个 mod。
    """
    if _MIGRATED[0]:
        return 0
    _MIGRATED[0] = True
    try:
        installed = load_installed()
    except Exception:
        return 0
    changed = 0
    for rec_id, rec in list(installed.items()):
        groups = {}
        for f in rec.get('files', []):
            m = re.match(r'^mods/([^/]+)/', f)
            if m:
                groups.setdefault(m.group(1), []).append(f)
        if len(groups) < 2:
            continue
        for mid, files in groups.items():
            new_rec = dict(rec)
            new_rec['id'] = mid
            new_rec['label'] = mid
            new_rec['files'] = files
            new_rec['backups'] = [b for b in rec.get('backups', []) if b in files]
            installed[mid] = new_rec
        del installed[rec_id]
        changed += 1
    if changed:
        save_installed(installed)
    return changed



def _bundle_mod_sizes(path):
    """整合包里每个 mod 自己的大小（它那几个文件解包后一共多大），不是整包大小。"""
    out = {}
    try:
        with zipfile.ZipFile(path) as z:
            for info in z.infolist():
                r = info.filename.replace('\\', '/')
                if not r.startswith('mods/'):
                    continue
                parts = r.split('/')
                if len(parts) >= 2 and parts[1]:
                    out[parts[1]] = out.get(parts[1], 0) + info.file_size
    except Exception:
        pass
    return out


def _workshop_mod_name(root):
    """工坊 mod 的真名：读它带的 mod 清单 json 里的 name，读不到就用目录名。"""
    try:
        cands = []
        for r, _ds, fs in os.walk(root):
            if r[len(root):].count(os.sep) > 3:
                continue
            for f in fs:
                if f.lower().endswith('.json') and f.lower() != 'modman-bundle.json':
                    cands.append(os.path.join(r, f))
        for p in cands[:40]:
            try:
                data = json.load(open(p, encoding='utf-8-sig'))
            except Exception:
                continue
            if isinstance(data, dict):
                for key in ('name', 'Name', 'title', 'Title', 'displayName'):
                    v = data.get(key)
                    if isinstance(v, str) and v.strip():
                        return v.strip()
    except Exception:
        pass
    return os.path.basename(root)


def workshop_dir(game_dir):
    """从游戏目录推创意工坊目录：<steam>/workshop/content/<appid>。

    先找游戏根目录的 steam_appid.txt；没有就返回 None。
    """
    try:
        appid_path = os.path.join(game_dir, 'steam_appid.txt')
        appid = None
        if os.path.isfile(appid_path):
            appid = open(appid_path, encoding='utf-8', errors='ignore').read().strip()
        if not appid:
            # 大多数游戏根目录没有 steam_appid.txt，从 appmanifest_*.acf 的 installdir 反查
            steamapps_probe = os.path.dirname(os.path.dirname(os.path.abspath(game_dir)))
            want = os.path.basename(os.path.abspath(game_dir)).lower()
            try:
                for fn in os.listdir(steamapps_probe):
                    if not (fn.startswith('appmanifest_') and fn.endswith('.acf')):
                        continue
                    txt = open(os.path.join(steamapps_probe, fn), encoding='utf-8', errors='ignore').read()
                    hit = re.search(r'"installdir"\s+"([^"]+)"', txt)
                    if hit and hit.group(1).strip().lower() == want:
                        appid = re.search(r'appmanifest_(\d+)\.acf', fn).group(1)
                        break
            except Exception:
                appid = None
        if not appid:
            return None
        # 游戏在 <steam>/steamapps/common/<game>，往上三级就是 Steam 根
        steamapps = os.path.dirname(os.path.dirname(os.path.abspath(game_dir)))
        if os.path.basename(steamapps).lower() != 'steamapps':
            return None
        p = os.path.join(steamapps, 'workshop', 'content', appid)
        return p if os.path.isdir(p) else None
    except Exception:
        return None


def list_workshop(game_dir):
    """创意工坊里装了什么（一项一个 id 目录）。返回 [{'name','path','kind':'workshop'}]。"""
    root = workshop_dir(game_dir)
    if not root:
        return []
    out = []
    for d in sorted(os.listdir(root)):
        full = os.path.join(root, d)
        if not os.path.isdir(full):
            continue
        size = 0
        for r, _ds, fs in os.walk(full):
            for f in fs:
                try:
                    size += os.path.getsize(os.path.join(r, f))
                except OSError:
                    pass
        label = _workshop_mod_name(full)
        out.append({'name': f'{label}（工坊 {d}）', 'path': full, 'kind': 'workshop', 'size': size})
    return out



# WinRAR 的 UnRAR.exe 各机器装的位置不一样，按常见位置 + 注册表找一次
_UNRAR_CACHE = []


def _unrar_path():
    """找到 UnRAR.exe 的完整路径，找不到返回 None。"""
    if _UNRAR_CACHE:
        return _UNRAR_CACHE[0]
    cands = []
    try:
        import winreg
        for root, key in ((winreg.HKEY_LOCAL_MACHINE, r'SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\WinRAR archiver'),
                          (winreg.HKEY_LOCAL_MACHINE, r'SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall\WinRAR archiver')):
            try:
                with winreg.OpenKey(root, key) as k:
                    loc, _ = winreg.QueryValueEx(k, 'InstallLocation')
                    if loc:
                        cands.append(loc)
            except OSError:
                pass
    except Exception:
        pass
    cands += [r'C:\Program Files\WinRAR', r'C:\Program Files (x86)\WinRAR',
              r'D:\Programs\WinRAR', r'D:\Program Files\WinRAR']
    for d in cands:
        exe = os.path.join(d, 'UnRAR.exe')
        if os.path.isfile(exe):
            _UNRAR_CACHE.append(exe)
            return exe
    _UNRAR_CACHE.append(None)
    return None


def _rar_list(path):
    """用 UnRAR 列出 rar 里的文件名（只名字，不解压）。"""
    exe = _unrar_path()
    if not exe:
        raise RuntimeError('没找到 UnRAR.exe（装 WinRAR 后才有）')
    out = subprocess.run([exe, 'lb', path], capture_output=True, text=True,
                         encoding='utf-8', errors='replace', timeout=120)
    if out.returncode not in (0, 1):
        raise RuntimeError(f'UnRAR 列文件失败（{out.returncode}）：{(out.stderr or "").strip()[:120]}')
    names = [ln.strip().replace('\\', '/') for ln in (out.stdout or '').splitlines() if ln.strip()]
    return names


def archive_names(path):
    """只列包里有哪些文件名（不关心 mods/ 结构，也不做 pak 编号计划）。

    plan() 是给 STS2 那种 mods/<id>/... 的包写的，MHWS 这类包它算出来是空的；
    右栏要对上「游戏里装了哪些文件」，只需要原始文件名清单。
    """
    low = path.lower()
    if low.endswith('.rar'):
        try:
            return [n for n in _rar_list(path) if n and not n.endswith('/')]
        except Exception:
            return []
    names = []
    try:
        with zipfile.ZipFile(path) as z:
            for info in z.infolist():
                name = info.filename.replace('\\', '/')
                if not name or name.endswith('/'):
                    continue
                names.append(name)
    except Exception:
        return []
    return names


def mod_sources(mods_dir):
    """扫源目录，返回每个 mod 的所有来源。

    返回 {mod_id: [{'zip': 包名, 'archive': 路径, 'size': 解包大小, 'files': 文件数}]}
    用于两件事：左栏合并去重、右栏标「另一个包里有别的版本」。
    """
    out = {}
    if not os.path.isdir(mods_dir):
        return out
    for fn in sorted(os.listdir(mods_dir)):
        if not fn.lower().endswith(MOD_EXT):
            continue
        p = os.path.join(mods_dir, fn)
        if fn.lower().endswith('.rar'):
            # rar 走 UnRAR 列名字；整包算一条（MHWS 这类包内部不是 mods/<id>/ 结构）
            try:
                names = _rar_list(p)
            except Exception:
                continue
            if not names:
                continue
            stem = fn.rsplit('.', 1)[0]
            groups = {}
            flat = len(names)
            out.setdefault(stem.lower(), []).append({
                'zip': fn, 'archive': p, 'id': stem,
                'size': 0, 'files': flat, 'flat': True})
            continue
        try:
            with zipfile.ZipFile(p) as z:
                groups = {}
                flat_size = 0
                flat_files = 0
                for info in z.infolist():
                    r = info.filename.replace('\\', '/')
                    if not r.startswith('mods/'):
                        # 不是 STS2 那种 mods/<id>/ 结构（MHWS 是 reframework/ natives/ 等），
                        # 整包当一条登记，否则这类包会被整包跳过、左栏一个都不显示
                        flat_size += info.file_size
                        flat_files += 1
                        continue
                    parts = r.split('/')
                    if len(parts) < 2 or not parts[1]:
                        continue
                    g = groups.setdefault(parts[1], {'size': 0, 'files': 0})
                    g['size'] += info.file_size
                    g['files'] += 1
        except Exception:
            continue
        if not groups and flat_files > 0:
            # 整个包都没有 mods/ 前缀：用去掉扩展名的包名当 mod 名
            stem = fn.rsplit('.', 1)[0]
            out.setdefault(stem.lower(), []).append({
                'zip': fn, 'archive': p, 'id': stem,
                'size': flat_size, 'files': flat_files, 'flat': True})
        for mid, g in groups.items():
            key = mid.lower()          # Windows 不区分大小写：MapRoute 和 maproute 是同一个 mod
            out.setdefault(key, []).append({'zip': fn, 'archive': p, 'id': mid,
                                            'size': g['size'], 'files': g['files']})
    return out


def list_mods(mods_dir):
    """列源目录里的包，同一个 mod 只给一条（方案 A）。

    整合包（一个 zip 里好几个 mod）不作为一个条目出现；同一 mod 在多个包里
    出现时合并成一条，'sources' 给出来源清单，'size' 取最大的那份。
    """
    if not os.path.isdir(mods_dir):
        return []
    src = mod_sources(mods_dir)
    out = []
    for _key, items in src.items():
        best = max(items, key=lambda x: (x['size'], x['files']))
        mid = best.get('id') or _key
        out.append({
            'name': mid + '.zip',
            'path': best['archive'],
            'inner': mid,
            'size': best['size'],
            'version': guess_version(best['zip']),
            'sources': items,
        })
    # 源目录里单独放的、不像整合包的 zip（没法拆出 mod 的那些）照原样列出来
    for fn in sorted(os.listdir(mods_dir)):
        if not fn.lower().endswith(MOD_EXT + ('.rar',)):
            continue
        if any(fn == s['zip'] for items in src.values() for s in items):
            continue
        p = os.path.join(mods_dir, fn)
        out.append({'name': fn, 'path': p, 'size': os.path.getsize(p),
                    'version': guess_version(fn), 'sources': []})
    out.sort(key=lambda m: m['name'].lower())
    return out


def selftest():
    """自测：造一个假游戏根 + 两个假包，跑 装 → 查 → 更新 → 撤 全流程。

    注意：自测全程用临时 STATE 目录，**不碰真的 installed.json / backups**。
    （2026-12-09 踩过：自测收尾把真实安装记录清空了。）
    """
    global STATE
    real_state = STATE
    tmp_state = tempfile.mkdtemp(prefix='modman-selftest-state-')
    STATE = tmp_state
    checks = []

    def ok(name, cond, info=''):
        checks.append((name, bool(cond), info))

    root = tempfile.mkdtemp(prefix='modman-test-')
    try:
        game = os.path.join(root, 'game')
        mods = os.path.join(root, 'mods')
        os.makedirs(os.path.join(game, 'reframework', 'autorun'), exist_ok=True)
        os.makedirs(os.path.join(game, 'natives', 'STM'), exist_ok=True)
        os.makedirs(mods, exist_ok=True)
        # 游戏原有文件（会被覆盖，卸载要还原）
        orig = os.path.join(game, 'reframework', 'autorun', 'a.lua')
        with open(orig, 'w', encoding='utf-8') as f:
            f.write('原版')

        # 包 A：套一层文件夹 + reframework/autorun/a.lua（覆盖）+ 新 b.lua + readme
        a = os.path.join(mods, 'ModA.zip')
        with zipfile.ZipFile(a, 'w') as z:
            z.writestr('ModA/reframework/autorun/a.lua', '新版A')
            z.writestr('ModA/reframework/autorun/b.lua', '新增B')
            z.writestr('ModA/README.txt', '随便写点')
        # 包 B：根上直接 natives/... + 一个 .pak
        b = os.path.join(mods, 'ModB.zip')
        with zipfile.ZipFile(b, 'w') as z:
            z.writestr('natives/STM/sound/x.bnk', 'xxx')
            z.writestr('big.pak', 'pakdata')

        ok('扫到两个包', len(list_mods(mods)) == 2, str(len(list_mods(mods))))
        w, sk, note = plan(a, game)
        ok('A 计划 2 个文件（readme 被忽略）', len(w) == 2 and 'README.txt' in ' '.join(sk), f'{len(w)} {sk}')
        ok('A 认得出会覆盖 a.lua', any(x['action'] == 'overwrite' for x in w), str(w))
        w2, sk2, _ = plan(b, game)
        ok('B 里的 pak 自动编号', any('patch_001' in x['rel'] for x in w2), str([x['rel'] for x in w2]))

        good, msg, rec = install(a, game)
        ok('A 装成功', good and len(rec['files']) == 2, msg)
        p = os.path.join(game, 'reframework', 'autorun', 'a.lua')
        ok('覆盖生效', open(p, encoding='utf-8').read() == '新版A', '')
        ok('新文件落位', os.path.exists(os.path.join(game, 'reframework', 'autorun', 'b.lua')), '')
        ok('备份存在', os.path.exists(os.path.join(STATE, 'backups', 'ModA', 'reframework', 'autorun', 'a.lua')), '')

        # 更新：同 id 再装 → 先撤再装
        good, msg, rec2 = install(a, game)
        ok('更新不叠记录', good and rec2['id'] == 'ModA', msg)
        ok('更新后文件还在', os.path.exists(p), '')

        good, msg = uninstall('ModA', game)
        ok('撤成功', good, msg)
        ok('覆盖被还原', open(p, encoding='utf-8').read() == '原版', open(p, encoding='utf-8').read())
        ok('新增被删掉', not os.path.exists(os.path.join(game, 'reframework', 'autorun', 'b.lua')), '')
        ok('安装记录清空', 'ModA' not in load_installed(), str(load_installed().keys()))

        good, msg, _ = install(b, game)
        ok('B 装成功', good, msg)
        ok('pak 落在游戏根',
           any(f.startswith('re_chunk_000.pak.patch_') for f in os.listdir(game)), str(os.listdir(game)))
        uninstall('ModB', game)
    finally:
        shutil.rmtree(root, ignore_errors=True)
        STATE = real_state
        shutil.rmtree(tmp_state, ignore_errors=True)

    bad = 0
    for name, good, info in checks:
        print(('  ok   ' if good else '  FAIL ') + name + (('  ' + str(info)) if not good else ''))
        bad += 0 if good else 1
    print(f'modman selftest: {len(checks) - bad}/{len(checks)} 通过')
    return not bad


if __name__ == '__main__':
    import sys
    if '--selftest' in sys.argv:
        sys.exit(0 if selftest() else 1)
    if '--nexus' in sys.argv:
        cfg = load_cfg()
        rows = []
        for m in list_mods(cfg.get('mods', '')):
            r = nexus_latest(m['path'])
            rows.append((m['name'], r))
        for name, r in rows:
            st = r['status']
            line = {'newer': '有新版', 'same': '已最新', 'older': '本地更新',
                    'unknown': '无法比版本', 'noid': '认不出 id', 'nokey': '没 key',
                    'error': '出错'}.get(st, st)
            extra = f"  Nexus {r['remote']}" if r.get('remote') else ''
            if r.get('basis'):
                extra += f"（按{r['basis']}比）"
            err = f"  （{r['error']}）" if r.get('error') else ''
            print(f'{line}  本地 {r["local"] or "?"}{extra}  {name}{err}')
        sys.exit(0)
    if '--install-many' in sys.argv:
        i = sys.argv.index('--install-many')
        args = []
        for a in sys.argv[i + 1:]:
            if a.startswith('--'):
                break
            args.append(a)
        cfg = load_cfg()
        game_dir = cfg.get('game') or ''
        if not game_dir or not os.path.isdir(game_dir):
            print('游戏目录没配或不存在，先打开界面设一次，或者写进 config.json 的 game')
            sys.exit(2)
        pre = batch_plan(args, game_dir)
        print(f'预检：要装 {len(args)} 个，现有 pak 最高 {pre["paks_used"]}，'
              f'这批还要 {pre["paks_needed"]} 个（上限 {PAK_MAX}）')
        for it in pre['items']:
            print(('  可以  ' if it['ok'] else '  不行  ') + it['name']
                  + ('' if it['ok'] else '  ' + it['reason']))
        if pre['conflicts']:
            print('  有文件会被多个包先后写：')
            for rel, names in pre['conflicts'][:10]:
                print(f'    {rel}  <- {", ".join(names)}')
        if not pre['ok']:
            print('预检没全过，先处理上面的问题')
            sys.exit(1)

        def step(kind, i, total, name, res):
            if kind == 'start':
                print(f'[{i}/{total}] {name} ...')
            elif kind == 'done':
                print(('  装好  ' if res['ok'] else '  失败  ') + res['msg'])
            else:
                print('  出错  ' + res['msg'])

        out = install_many(args, game_dir, on_step=step)
        print(f'结束：成功 {out["ok"]}，失败 {out["failed"]}')
        sys.exit(0 if out['failed'] == 0 else 1)

    if '--install' in sys.argv:
        i = sys.argv.index('--install')
        cfg = load_cfg()
        ok, msg, _ = install(sys.argv[i + 1], cfg.get('game') or sys.argv[i + 2])
        print(msg)
        sys.exit(0 if ok else 1)
    from ui import main as ui_main
    ui_main()
