# -*- coding: utf-8 -*-
"""构建 Windows 免安装包。

用法(仓库根目录; 环境里需已安装 pyinstaller 和本项目依赖):
    python packaging/build_exe.py
产物:
    dist/exe/learning-harness.exe                       单文件控制台程序
    dist/exe/learning-harness-<版本>-win-x64.zip        给新手的压缩包(exe + 两个双击即用的 .bat + 使用说明)
    dist/exe/SHA256SUMS.txt
国内网络安装 pyinstaller 可用镜像: python -m pip install pyinstaller -i https://pypi.tuna.tsinghua.edu.cn/simple
"""
from __future__ import annotations

import hashlib
import os
import platform
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DIST = ROOT / "dist" / "exe"
sys.path.insert(0, str(ROOT / "src"))
from learning_harness import __version__  # noqa: E402


def _utf8_stdio() -> None:
    """中文输出不能依赖控制台代码页: 英文版 Windows(cp1252, 也是 CI 机器)上会直接 UnicodeEncodeError。"""
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")


_utf8_stdio()


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main() -> None:
    if sys.platform != "win32":
        sys.exit("Windows 可执行文件只能在 Windows 上构建")
    try:
        import PyInstaller  # noqa: F401
    except ImportError:
        sys.exit("请先安装打包工具: python -m pip install pyinstaller")
    arch = {"amd64": "x64", "arm64": "arm64"}.get(platform.machine().lower(), platform.machine().lower())
    DIST.mkdir(parents=True, exist_ok=True)
    cmd = [sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean",
           "--distpath", str(DIST), "--workpath", str(ROOT / "build" / "pyinstaller"),
           str(ROOT / "packaging" / "learning-harness.spec")]
    print("构建中…", " ".join(cmd[1:4]))
    subprocess.run(cmd, cwd=str(ROOT), check=True)

    exe = DIST / "learning-harness.exe"
    version = subprocess.run([str(exe), "--version"], capture_output=True, text=True, encoding="utf-8",
                             errors="replace", timeout=120).stdout.strip()
    if f"learning-harness {__version__}" not in version:
        sys.exit(f"打出来的程序自检失败: {version!r}")
    print(f"✓ {exe.name} {exe.stat().st_size / 1024 / 1024:.1f} MB · {version}")

    # 说明文件带 BOM: 老版本记事本靠 BOM 才能认出 UTF-8, 否则中文变乱码
    notes = (ROOT / "packaging" / "win" / "使用说明.txt").read_text(encoding="utf-8-sig").replace("{{VERSION}}", __version__)
    zip_path = DIST / f"learning-harness-{__version__}-win-{arch}.zip"
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as z:
        z.write(exe, "learning-harness.exe")
        for bat in sorted((ROOT / "packaging" / "win").glob("*.bat")):      # .bat 必须 CRLF
            z.writestr(bat.name, bat.read_text(encoding="utf-8").replace("\r\n", "\n").replace("\n", "\r\n"))
        z.writestr("使用说明.txt", "\ufeff" + notes.replace("\r\n", "\n").replace("\n", "\r\n"))
    (DIST / "SHA256SUMS.txt").write_text(
        f"{sha256(exe)} *learning-harness.exe\n{sha256(zip_path)} *{zip_path.name}\n", encoding="utf-8", newline="\n")
    print(f"✓ {zip_path.name} {zip_path.stat().st_size / 1024 / 1024:.1f} MB")
    print("✓ 下一步(必做): 用打包出来的 exe 实测 ——")
    print(f'    set LEARNING_HARNESS_EXE={exe}')
    print("    python -m pytest tests/integration -q")


if __name__ == "__main__":
    main()
