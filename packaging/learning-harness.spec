# -*- mode: python ; coding: utf-8 -*-
"""learning-harness Windows 免安装可执行文件的打包定义。

构建(在装好 pyinstaller 与本项目依赖的环境里, 于仓库根目录执行):
    python packaging/build_exe.py
或直接:
    python -m PyInstaller --noconfirm --clean packaging/learning-harness.spec
产物: dist/learning-harness.exe —— 单文件控制台程序。
"""
import os

block_cipher = None
ROOT = os.path.join(SPECPATH, "..")

a = Analysis(
    [os.path.join(SPECPATH, "entry.py")],
    pathex=[os.path.join(ROOT, "src")],
    binaries=[],
    datas=[
        # 网页界面文件不在 import 图里, 必须显式打进来; 运行时按包内相对路径读取
        (os.path.join(ROOT, "src", "learning_harness", "ui", "static", "index.html"),
         os.path.join("learning_harness", "ui", "static")),
    ],
    hiddenimports=[
        # uvicorn / anyio 在运行时按名字动态导入后端与协议模块, 静态分析看不到
        "uvicorn.logging", "uvicorn.loops", "uvicorn.loops.auto", "uvicorn.protocols",
        "uvicorn.protocols.http", "uvicorn.protocols.http.auto", "uvicorn.protocols.websockets",
        "uvicorn.protocols.websockets.auto", "uvicorn.lifespan", "uvicorn.lifespan.on",
        "anyio._backends._asyncio",
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    # 分发瘦身(不砍功能面): 以下均为运行时不用的标准库大件;
    # fastapi/uvicorn 是默认网页界面, 不在此列(砍它=砍功能)
    excludes=["tkinter", "unittest", "pytest", "_pytest", "test", "xmlrpc",
              "pydoc", "pydoc_data", "idlelib", "turtle", "turtledemo",
              "lib2to3", "ensurepip", "venv", "curses"],
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)
pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.zipfiles,
    a.datas,
    [],
    name="learning-harness",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,                 # 不压缩: 压缩壳是杀毒软件误报的常见原因
    upx_exclude=[],
    runtime_tmpdir=None,
    console=True,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
