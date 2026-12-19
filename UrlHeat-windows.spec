# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller one-file configuration for Windows x64."""

from pathlib import Path

import selenium
from PyInstaller.utils.hooks import collect_submodules


project_dir = Path(SPECPATH)
selenium_dir = Path(selenium.__file__).resolve().parent
selenium_manager = selenium_dir / 'webdriver' / 'common' / 'windows' / 'selenium-manager.exe'
icon_path = project_dir / 'assets' / 'app_icon.ico'
version_file = project_dir / 'version_info.txt'

if not selenium_manager.is_file():
    raise FileNotFoundError(f'Selenium Manager binary not found: {selenium_manager}')
if not icon_path.is_file():
    raise FileNotFoundError(f'Windows icon not found: {icon_path}')
if not version_file.is_file():
    raise FileNotFoundError(f'Windows version resource not found: {version_file}')


a = Analysis(
    [str(project_dir / 'app.py')],
    pathex=[str(project_dir)],
    binaries=[(str(selenium_manager), 'selenium/webdriver/common/windows')],
    datas=[(str(project_dir / 'assets' / 'navigation'), 'assets/navigation'),
           (str(project_dir / 'assets' / 'sidebar_icon.png'), 'assets'), (str(icon_path), 'assets'),
           (str(project_dir / 'chrome_extension'), 'chrome_extension')],
    hiddenimports=(
        collect_submodules('selenium')
        + collect_submodules('openpyxl')
    ),
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
)

pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name='链接热度抓取',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    icon=str(icon_path),
    version=str(version_file),
)
