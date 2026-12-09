# -*- coding: utf-8 -*-
"""批量装的真机测试：临时游戏目录 + 临时 state，别碰 KJ 的真实安装记录。"""
import os
import shutil
import sys
import tempfile
import zipfile

import os as _os
sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import modman as core

tmp = tempfile.mkdtemp(prefix='modman-batch-')
core.STATE = os.path.join(tmp, 'state')          # 关键：别写进真实 state
game = os.path.join(tmp, 'game')
os.makedirs(game)
open(os.path.join(game, 're_chunk_000.pak.patch_005.pak'), 'wb').write(b'old')
open(os.path.join(game, 're_chunk_000.pak'), 'wb').write(b'base')


def make_zip(name, files):
    p = os.path.join(tmp, name)
    with zipfile.ZipFile(p, 'w') as z:
        for rel, data in files.items():
            z.writestr(rel, data)
    return p


a = make_zip('A-武器.zip', {'weapon.pak': b'A-pak', 'reframework/autorun/a.lua': b'print(1)'})
b = make_zip('B-界面.zip', {'ui.pak': b'B-pak'})
c = make_zip('C-冲突.zip', {'reframework/autorun/a.lua': b'print(2)'})   # 与 A 撞同一个文件
bad = make_zip('D-不是mod.zip', {'readme.txt': b'hello'})

checks = []
def ok(name, cond, info=''):
    checks.append((name, bool(cond), info))
    print(('  ok   ' if cond else '  FAIL ') + name + ('' if cond else f'  {info}'))


pre = core.batch_plan([a, b, c], game)
ok('预检：3 个包都可装', pre['ok'], pre)
ok('预检：要 2 个 pak 编号', pre['paks_needed'] == 2, pre['paks_needed'])
ok('预检：编号够用', pre['fits'])
ok('预检：抓到冲突文件',
   any(rel.endswith('reframework/autorun/a.lua') for rel, _n in pre['conflicts']),
   pre['conflicts'])

out = core.install_many([a, b, c], game)
ok('排队：全成功', out['ok'] == 3 and out['failed'] == 0, out)
ok('排队：patch_006 落位', os.path.exists(os.path.join(game, 're_chunk_000.pak.patch_006.pak')))
ok('排队：patch_007 落位', os.path.exists(os.path.join(game, 're_chunk_000.pak.patch_007.pak')))
inst = core.load_installed()
ok('排队：装了 3 条记录', len(inst) == 3, list(inst))
ok('排队：旧补丁没被动', open(os.path.join(game, 're_chunk_000.pak.patch_005.pak'), 'rb').read() == b'old')

# 中途停
out2 = core.install_many([a, b], game, should_stop=lambda: True)
ok('should_stop 一上来就停', out2['stopped'] and out2['ok'] == 0, out2)

# pak 编号上限
game2 = os.path.join(tmp, 'game2')
os.makedirs(game2)
open(os.path.join(game2, 're_chunk_000.pak.patch_998.pak'), 'wb').write(b'x')
open(os.path.join(game2, 're_chunk_000.pak.patch_999.pak'), 'wb').write(b'x')
pre2 = core.batch_plan([a], game2)
ok('上限：预检就说不 fits', not pre2['fits'], pre2)
try:
    core.install_many([a], game2)
    ok('上限：安装被拒', False, '居然装进去了')
except Exception as e:
    ok('上限：安装报错', '上限' in str(e), str(e)[:80])
except BaseException as e:
    ok('上限：安装报错', False, repr(e))

# 不像 mod 的包
pre3 = core.batch_plan([bad], game)
ok('预检：拒绝非 mod 包', not pre3['items'][0]['ok'], pre3['items'][0]['reason'])

bad_n = [c for c in checks if not c[1]]
print(f'\n{len(checks)-len(bad_n)}/{len(checks)} 通过')
shutil.rmtree(tmp, ignore_errors=True)
sys.exit(0 if not bad_n else 1)
