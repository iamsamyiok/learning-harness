# -*- coding: utf-8 -*-
"""PyInstaller 打包入口: 生成 Windows 免安装的 learning-harness.exe。构建方法见 packaging/build_exe.py。"""
from learning_harness.main import main

if __name__ == "__main__":
    main()
