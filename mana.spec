# -*- mode: python ; coding: utf-8 -*-


a = Analysis(
    ['app/src/mana.py'],
    pathex=[],
    binaries=[],
    datas=[('app/res/*', './'), ('app/cfg/conf.json', './'), ('app/cfg/ipmi.json', './')],
    hiddenimports=[],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
    optimize=0,
)

# 视频壁纸用 QtMultimedia(QMediaPlayer + QGraphicsVideoItem)直接渲染, 系统后端硬件解码,
# 不再用 OpenCV 逐帧编码。Windows 上同时自带 DirectShow(dsengine.dll)与
# Media Foundation(wmfengine.dll)两个后端, 前者无第三方 H.264 解码器时会报 0x80040266,
# 因此构建产物中剔除 dsengine.dll, 强制 Qt 走 Media Foundation(见 manawin._force_media_foundation)。
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='Fmana',
    debug=False,
    bootloader_ignore_signals=False,
    strip=True,
    upx=True,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name='Fmana',
)

# —— 构建收尾: 从产物中剔除 DirectShow 后端 dsengine.dll,
#    确保运行时 QtMultimedia 只加载 Media Foundation(wmfengine.dll)后端(H.264 可播)。
def _prune_dsengine_from_bundle():
    import glob
    import os
    base = os.path.join(SPECPATH, 'dist', 'Fmana')
    removed = 0
    for p in glob.glob(os.path.join(base, '**', 'dsengine.dll'), recursive=True):
        try:
            os.remove(p)
            removed += 1
            print('已从产物剔除 dsengine.dll:', p)
        except Exception as e:
            print('剔除 dsengine.dll 失败:', p, e)
    if removed == 0:
        print('提示: 产物中未找到 dsengine.dll(正常, 可能已剔除)')

_prune_dsengine_from_bundle()

