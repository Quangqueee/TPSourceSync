# -*- mode: python ; coding: utf-8 -*-


a = Analysis(
    ['D:/Workspace/Apartment/TPSourceSync/app.py'],
    pathex=[],
    binaries=[],
    datas=[('D:/Workspace/Apartment/TPSourceSync/assets', 'assets')],
    hiddenimports=['win32clipboard', 'win32con', 'Crypto.PublicKey.RSA', 'Crypto.Signature.pkcs1_15', 'Crypto.Hash.SHA256'],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=['torch', 'matplotlib', 'numpy', 'scipy', 'sympy', 'pygame', 'playwright', 'IPython', 'jedi', 'networkx'],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='TPSourceSync',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=['D:/Workspace/Apartment/TPSourceSync/assets/icon.ico'],
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name='TPSourceSync',
)
