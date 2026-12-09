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
import tempfile
import time
import zipfile

APP_DIR = os.path.dirname(os.path.abspath(__file__))
STATE = os.path.join(APP_DIR, 'state')
CFG = os.path.join(APP_DIR, 'config.json')

MOD_EXT = ('.zip', '.7z')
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
        raise RuntimeError('.rar 这里没有解压器（要 unrar），先把包转成 zip/7z 再装')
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


def looks_like_mod(rels):
    """这堆相对路径像不像一个游戏 mod？

    判据只有一条宽线 + 一条窄线：
      - 宽线：出现 reframework/ natives/ _storage_/ d3d12/ 这类 mod 目录 → 是 mod
      - 窄线：根上就有 re_chunk_000*.pak → 是 pak 型 mod
    根级 dll 本身**不算**：AIDA64、dnSpy、DiskGenius 这类软件包里全是根级 dll。
    """
    for r in rels:
        low = r.lower()
        top = low.split('/', 1)[0]
        if top in PASSTHRU or low.startswith('reframework/') or low.startswith('natives/'):
            return True
        if os.path.basename(low) in ROOT_DLL_OK:
            return True
        if PAK_RE.match(os.path.basename(low)):
            return True
    return False


def plan(archive, game_dir):
    """返回 (要写入的 [(src, 目标相对路径, 动作)], 忽略的 [rel], 说明)。

    动作：new（目标不存在）/ overwrite（会覆盖，先备份）/ pak#（pak 自动编号）
    """
    tmp = tempfile.mkdtemp(prefix='modman-')
    try:
        kind = extract(archive, tmp)
        files = _walk_files(tmp)
        if not files:
            return [], [], '压缩包是空的'
        rels = [r for _f, r in files]
        strip = _strip_common_prefix(rels)
        rels2 = [('/'.join(r.split('/')[strip:]) if strip else r) for r in rels]
        if not looks_like_mod(rels2):
            return [], [], ('这个包不像 mod：没看到 reframework/ natives/ _storage_/ 这类目录，'
                            '也没有 re_chunk_000 的 pak。可能是别的软件的安装包，先别装。')
        # pak 编号：看游戏根里现有最大编号
        max_pak = 0
        for fn in os.listdir(game_dir):
            m = PAK_RE.match(fn)
            if m and m.group(3):
                max_pak = max(max_pak, int(m.group(3)))
        writes, skipped = [], []
        for full, rel in files:
            parts = rel.split('/')
            r2 = '/'.join(parts[strip:]) if strip else rel
            top = r2.split('/', 1)[0].lower()
            name = os.path.basename(r2)
            base = os.path.splitext(name)[0].lower()
            # 明显的杂物
            if base in ('readme', 'license', 'changelog') or name.lower().endswith(('.txt', '.md', '.png', '.jpg', '.url')):
                skipped.append(r2)
                continue
            if top in PASSTHRU or r2.count('/') >= 1 and top in PASSTHRU:
                target = r2
            elif PAK_RE.match(name) or name.lower().endswith('.pak'):
                max_pak += 1
                target = f're_chunk_000.pak.patch_{max_pak:03d}.pak'
            elif name.lower().endswith('.dll'):
                # 只有「同时带着 mod 目录」的包，根级 dll 才算 mod 自带（比如 REFramework 本体）；
                # 纯一堆 dll 的包是软件安装包，不能往游戏里铺。
                if not (any(x.lower().split('/')[0] in PASSTHRU for x in rels2)
                        or name.lower() in ROOT_DLL_OK):
                    skipped.append(r2)
                    continue
                target = name
            elif top == 'reframework' or r2.lower().startswith('reframework/'):
                target = r2
            else:
                skipped.append(r2)
                continue
            dst = os.path.join(game_dir, target.replace('/', os.sep))
            writes.append({'src': full, 'rel': target, 'size': os.path.getsize(full),
                           'action': 'overwrite' if os.path.exists(dst) else 'new'})
        note = f'{kind}：{len(writes)} 个文件会写入，{len(skipped)} 个忽略'
        if strip:
            note += f'（剥掉了外层目录「{rels[0].split("/")[0]}」）'
        return writes, skipped, note
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ---------------- 安装 / 卸载 ----------------
def install(archive, game_dir, label=''):
    """装。返回 (ok, 消息, 记录)。会先备份、再写 installed.json。"""
    game_dir = os.path.abspath(game_dir)
    if not os.path.isdir(game_dir):
        raise RuntimeError(f'游戏目录不存在：{game_dir}')
    mod_id = re.sub(r'[^\w.-]+', '_', os.path.splitext(os.path.basename(archive))[0])[:60]
    installed = load_installed()
    if mod_id in installed:
        uninstall(mod_id, game_dir)            # 更新 = 先撤旧的，再装新的
        installed = load_installed()

    tmp = tempfile.mkdtemp(prefix='modman-')
    try:
        extract(archive, tmp)
        files = _walk_files(tmp)
        rels = [r for _f, r in files]
        strip = _strip_common_prefix(rels)
        rels2 = [('/'.join(r.split('/')[strip:]) if strip else r) for r in rels]
        if not looks_like_mod(rels2):
            raise RuntimeError('这个包不像 mod（没看到 reframework/ natives/ 这类目录，也没有 re_chunk_000 的 pak），'
                               '为了不把游戏目录搞乱，没有装。')
        max_pak = 0
        for fn in os.listdir(game_dir):
            m = PAK_RE.match(fn)
            if m and m.group(3):
                max_pak = max(max_pak, int(m.group(3)))

        bakdir = os.path.join(STATE, 'backups', mod_id)
        rec = {'id': mod_id, 'label': label or mod_id, 'archive': os.path.abspath(archive),
               'installed_at': time.strftime('%Y-%m-%d %H:%M:%S'), 'files': [], 'backups': []}
        for full, rel in files:
            parts = rel.split('/')
            r2 = '/'.join(parts[strip:]) if strip else rel
            top = r2.split('/', 1)[0].lower()
            name = os.path.basename(r2)
            base = os.path.splitext(name)[0].lower()
            if base in ('readme', 'license', 'changelog') or name.lower().endswith(('.txt', '.md', '.png', '.jpg', '.url')):
                continue
            if top in PASSTHRU:
                target = r2
            elif name.lower().endswith('.pak'):
                max_pak += 1
                target = f're_chunk_000.pak.patch_{max_pak:03d}.pak'
            elif name.lower().endswith('.dll'):
                if not (any(x.lower().split('/')[0] in PASSTHRU for x in rels2)
                        or name.lower() in ROOT_DLL_OK):
                    continue
                target = name
            else:
                continue
            dst = os.path.join(game_dir, target.replace('/', os.sep))
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            if os.path.exists(dst):
                b = os.path.join(bakdir, target.replace('/', os.sep))
                os.makedirs(os.path.dirname(b), exist_ok=True)
                shutil.copy2(dst, b)
                rec['backups'].append(target)
            shutil.copy2(full, dst)
            rec['files'].append(target)
        installed[mod_id] = rec
        save_installed(installed)
        return True, f'装好了「{rec["label"]}」：{len(rec["files"])} 个文件（备份 {len(rec["backups"])} 个）', rec
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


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


def list_mods(mods_dir):
    if not os.path.isdir(mods_dir):
        return []
    out = []
    for fn in sorted(os.listdir(mods_dir)):
        if fn.lower().endswith(MOD_EXT + ('.rar',)):
            p = os.path.join(mods_dir, fn)
            out.append({'name': fn, 'path': p, 'size': os.path.getsize(p)})
    return out


def selftest():
    """自测：造一个假游戏根 + 两个假包，跑 装 → 查 → 更新 → 撤 全流程。"""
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
        shutil.rmtree(os.path.join(STATE, 'backups'), ignore_errors=True)
        # 自测不留记录
        if os.path.exists(_state_path()):
            save_installed({})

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
    if '--install' in sys.argv:
        i = sys.argv.index('--install')
        cfg = load_cfg()
        ok, msg, _ = install(sys.argv[i + 1], cfg.get('game') or sys.argv[i + 2])
        print(msg)
        sys.exit(0 if ok else 1)
    from ui import main as ui_main
    ui_main()
