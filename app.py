from __future__ import annotations

import argparse
import contextlib
import json
import os
import platform
import queue
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import tkinter as tk
import tkinter.font as tkfont
import webbrowser
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

import engine
from native_clients import ClientSession, client_for
import updater
from ui_model import (METRICS, TaskStore, describe_result, metric_text, parse_links,
                      platform_name, read_links, valid_url, write_private_file,
                      write_result_workbook)

IS_MAC = platform.system() == 'Darwin'
CLIENT_HELPER = (Path(sys.executable).with_name('HeatClients') if getattr(sys, 'frozen', False)
                 else Path(__file__).resolve().parent / 'build/clients/MacOS/HeatClients') if IS_MAC else None
APP_TITLE = '链接热度抓取'
APP_VERSION = '0.8.0' if IS_MAC else '0.7.5'
COLORS = dict(bg='#F1F4F8', surface='#FFFFFF', sidebar='#162436', ink='#182D43',
              muted='#586C81', line='#DBE3ED', accent='#08786B', hover='#036457',
              pale='#E0F4EF', warning='#AB5C0A', danger='#BF3C4F', input='#F8FAFC')
WORKSPACES = {
    'classic': ('链接工作台', '沿用原版浏览器抓取方式。小红书受限时使用已登录的 Chrome 复核。', '浏览器模式'),
    'mixed': ('混合工作台', '一次导入多个平台，按微信、小红书、网页的顺序逐组处理，结果按原行回填。', '分组抓取'),
    'xhs': ('小红书', '请先打开腾讯应用宝中的小红书。可同时修复笔记链接、读取作者和互动数。', '应用宝 · 安卓'),
    'wechat': ('微信', '请先打开电脑版微信「搜一搜」。公众号和视频号一起抓取，期间请保持微信在前台。', '公众号 / 视频号'),
}
SCOPES = {'xhs': '小红书', 'wechat': '微信'}
PAGES = {
    **WORKSPACES,
    'history': ('任务记录', '载入单条任务查看结果，或勾选多个任务依次续跑。', '本机存储'),
    'guide': ('使用指南', '从选择工作台到导出结果，按需要查看各项操作。', '操作手册'),
}


def app_data_dir():
    # Keep the 0.6 preview data location so upgrading preserves tasks and settings.
    system = platform.system()
    if system == 'Windows':
        return Path(os.environ.get('APPDATA', Path.home() / 'AppData' / 'Roaming')) / 'URLHeatPreview'
    if system == 'Darwin':
        return Path.home() / 'Library' / 'Application Support' / 'URLHeatPreview'
    return Path(os.environ.get('XDG_DATA_HOME', Path.home() / '.local' / 'share')) / 'URLHeatPreview'


DATA_DIR = app_data_dir()
OUTPUT_DIR = Path.home() / 'Documents' / '链接热度抓取'
ASSET_DIR = Path(getattr(sys, '_MEIPASS', Path(__file__).resolve().parent)) / 'assets'
CHROME_EXTENSION_DIR = Path(getattr(sys, '_MEIPASS', Path(__file__).resolve().parent)) / 'chrome_extension'


def remove_legacy_captcha_credentials(path):
    try:
        Path(path).unlink(missing_ok=True)
        return True
    except OSError:
        return False


class QueueWriter:
    def __init__(self, events):
        self.events = events

    def write(self, value):
        if value.strip():
            self.events.put(('log', value.strip()))
        return len(value)

    def flush(self):
        pass


class UrlHeatApp(tk.Tk):
    def __init__(self, data_dir=None, output_dir=None):
        super().__init__()
        self.data_dir = Path(data_dir) if data_dir else DATA_DIR
        self.store = TaskStore(self.data_dir)
        self.clients = ClientSession(CLIENT_HELPER) if CLIENT_HELPER else None
        self.title(APP_TITLE)
        self.geometry('1280x870')
        self.minsize(1080, 760)
        self.configure(bg=COLORS['bg'])
        self.protocol('WM_DELETE_WINDOW', self.close_app)
        self.events = queue.Queue()
        self.running = False
        self.stopping = False
        self.worker_thread = None
        self.task = None
        self.results = {}
        self.run_links = []
        self.run_mode = '1'
        self.output_path = None
        self.export_saved = False
        self.started_at = None
        self.elapsed = 0
        self.close_when_done = False
        self.update_busy = False
        self.pending_update = None
        self.available_release = None
        self.update_status = tk.StringVar(value='检查更新')
        self._edit_job = None
        self._table_job = None
        self._rendered = {}
        self._history_records = {}
        self._history_queue = []
        self.log_lines = []
        self.current_page = 'workspace'
        self.workspace = 'classic'
        self.drafts = {}
        self.repair = tk.BooleanVar(value=False)
        self.current_filter = '全部'
        self.result_view = 'results'
        self.result_focus = False
        prefs = self.read_preferences()
        self.input_path = tk.StringVar()
        self.output_path_var = tk.StringVar(value=str(output_dir or prefs.get('output_dir') or OUTPUT_DIR))
        self.mode = tk.StringVar(value=prefs.get('mode', '1') if prefs.get('mode') in ('0', '1') else '1')
        self.resume = tk.BooleanVar(value=prefs.get('resume', True))
        self.toutiao_workers = tk.IntVar(value=prefs.get('workers', 2) if prefs.get('workers') in (1, 2, 3) else 2)
        self.status = tk.StringVar(value='就绪 · 添加链接即可开始')
        self.input_summary = tk.StringVar(value='0 条链接')
        self.input_note = tk.StringVar(value='支持从分享文案中提取网址，也可以直接粘贴 Excel 单元格。')
        self.progress_text = tk.StringVar(value='等待开始')
        self.timer_text = tk.StringVar(value='')
        self.search = tk.StringVar()
        self.detail_text = tk.StringVar(value='选择一条结果查看说明；双击链接可在浏览器中打开。')
        self.stat_values = [tk.StringVar(value='0') for _ in range(4)]
        self.configure_theme()
        self.build_ui()
        self.search.trace_add('write', lambda *_: self.schedule_table())
        shortcut = 'Command' if platform.system() == 'Darwin' else 'Control'
        self.bind(f'<{shortcut}-o>', lambda _: self.choose_input())
        self.bind(f'<{shortcut}-Return>', lambda _: self.start())
        self.bind(f'<{shortcut}-Shift-S>', lambda _: self.save_as())
        self.bind(f'<{shortcut}-a>', self.select_all)
        self.bind(f'<{shortcut}-q>', lambda _: self.close_app())
        self.after(100, self.drain_events)
        self.after(500, self.tick)
        self.refresh_input()
        draft = self.data_dir / 'update-input.txt'
        if draft.is_file():
            try:
                self.input_text.insert('1.0', draft.read_text(encoding='utf-8'))
                draft.unlink()
                self.refresh_input()
            except OSError:
                pass
        if getattr(sys, 'frozen', False) and data_dir is None:
            self.after(1800, self.check_updates)

    def configure_theme(self):
        # Windows CJK fonts have taller line boxes; keep room for results at 760 px.
        self.compact = platform.system() == 'Windows'
        families = set(tkfont.families(self))
        self.font_name = next((name for name in ('PingFang SC', 'Microsoft YaHei UI', 'Microsoft YaHei', 'Noto Sans CJK SC') if name in families), tkfont.nametofont('TkDefaultFont').actual('family'))
        self.mono_name = 'Menlo' if 'Menlo' in families else 'Consolas' if 'Consolas' in families else self.font_name
        for name in ('TkDefaultFont', 'TkTextFont', 'TkMenuFont', 'TkHeadingFont'):
            tkfont.nametofont(name).configure(family=self.font_name, size=11)
        self.style = ttk.Style(self)
        self.style.theme_use('clam')
        self.style.configure('.', font=(self.font_name, 11), foreground=COLORS['ink'], background=COLORS['surface'])
        self.style.configure('TButton', width=0, padding=(13, 6), borderwidth=1, relief='flat',
                             background=COLORS['surface'], bordercolor=COLORS['line'], focuscolor=COLORS['accent'])
        self.style.map('TButton', background=[('active', COLORS['pale']), ('disabled', '#EFF3F7')],
                       foreground=[('disabled', '#8293A6')], bordercolor=[('focus', COLORS['accent'])])
        self.style.configure('Primary.TButton', background=COLORS['accent'], foreground='#FFFFFF',
                             bordercolor=COLORS['accent'], font=(self.font_name, 12, 'bold'), padding=(15, 9))
        self.style.map('Primary.TButton', background=[('disabled', '#8CAFAA'), ('active', COLORS['hover'])],
                       foreground=[('disabled', '#FFFFFF')], bordercolor=[('disabled', '#8CAFAA')])
        self.style.configure('Quiet.TButton', borderwidth=0, padding=(10, 4 if self.compact else 5), background=COLORS['surface'], foreground=COLORS['muted'])
        self.style.configure('Tab.TButton', borderwidth=0, padding=(13, 6), background=COLORS['surface'], foreground=COLORS['muted'])
        self.style.configure('Selected.Tab.TButton', borderwidth=0, padding=(13, 6), background=COLORS['pale'], foreground=COLORS['accent'], font=(self.font_name, 11, 'bold'))
        self.style.map('Selected.Tab.TButton', background=[('active', COLORS['pale'])])
        for style, bg, fg in [('Nav.TButton', COLORS['sidebar'], '#CFDCEB'),
                              ('Active.Nav.TButton', '#254758', '#91F0D4')]:
            self.style.configure(style, borderwidth=0, anchor='w', padding=(14, 12), background=bg,
                                 foreground=fg, font=(self.font_name, 12, 'bold' if style.startswith('Active') else 'normal'),
                                 focuscolor=bg)
            self.style.map(style, background=[('active', '#264356')], foreground=[('active', '#FFFFFF')])
        self.style.configure('TCheckbutton', background=COLORS['surface'], padding=(0, 2 if self.compact else 4))
        self.style.map('TCheckbutton', background=[('active', COLORS['surface'])])
        self.style.configure('TRadiobutton', background=COLORS['surface'], padding=(0, 1 if self.compact else 3))
        self.style.map('TRadiobutton', background=[('active', COLORS['surface'])])
        self.style.configure('TEntry', padding=(8, 5 if self.compact else 7), fieldbackground=COLORS['input'], bordercolor=COLORS['line'])
        self.style.map('TEntry', bordercolor=[('focus', COLORS['accent'])])
        self.style.configure('Treeview', font=(self.font_name, 11), rowheight=36, borderwidth=0,
                             fieldbackground=COLORS['surface'], background=COLORS['surface'], foreground=COLORS['ink'])
        self.style.configure('Treeview.Heading', font=(self.font_name, 10, 'bold'), padding=(8, 9),
                             background='#EFF3F8', foreground=COLORS['muted'], borderwidth=0, relief='flat')
        self.style.map('Treeview', background=[('selected', '#D4EFEA')], foreground=[('selected', '#123A3B')])
        self.style.map('Treeview.Heading', background=[('active', '#E4EBF2')])
        self.style.configure('Horizontal.TProgressbar', thickness=5, troughcolor='#E2EAF0', background=COLORS['accent'],
                             borderwidth=0, bordercolor='#E2EAF0', lightcolor=COLORS['accent'], darkcolor=COLORS['accent'])
        for orientation in ('Vertical', 'Horizontal'):
            self.style.configure(f'{orientation}.TScrollbar', borderwidth=0, arrowsize=8,
                                 background='#CBD6E1', troughcolor=COLORS['surface'],
                                 bordercolor=COLORS['surface'], lightcolor='#CBD6E1', darkcolor='#CBD6E1')
            self.style.layout(f'{orientation}.TScrollbar', [(f'{orientation}.Scrollbar.trough', {
                'sticky': 'nswe', 'children': [(f'{orientation}.Scrollbar.thumb', {'sticky': 'nswe', 'expand': True})]})])

    def label(self, parent, text=None, *, size=11, color='ink', bold=False, bg=None, **kwargs):
        return tk.Label(parent, text=text, font=(self.font_name, size, 'bold' if bold else 'normal'),
                        fg=COLORS.get(color, color), bg=bg or parent.cget('bg'), bd=0, **kwargs)

    def frame(self, parent, bg='surface', **kwargs):
        return tk.Frame(parent, bg=COLORS.get(bg, bg), bd=0, **kwargs)

    def line(self, parent):
        return tk.Frame(parent, bg=COLORS['line'], height=1)

    def build_ui(self):
        self.columnconfigure(1, weight=1)
        self.rowconfigure(0, weight=1)
        sidebar = self.frame(self, 'sidebar', width=196)
        sidebar.grid(row=0, column=0, sticky='nsew')
        sidebar.pack_propagate(False)
        brand = self.frame(sidebar, 'sidebar')
        brand.pack(fill='x', padx=20, pady=(28, 30))
        self.brand_icon = tk.PhotoImage(file=str(ASSET_DIR / 'sidebar_icon.png'))
        tk.Label(brand, image=self.brand_icon, bg=COLORS['sidebar'], bd=0).pack(side='left', padx=(0, 10))
        if platform.system() == 'Windows':
            self.iconbitmap(default=str(ASSET_DIR / 'app_icon.ico'))
        self.label(brand, '链接热度', size=16, color='#FFFFFF', bold=True).pack(anchor='w')
        self.label(brand, 'URL HEAT', size=9, color='#8CB2C8', bold=True).pack(anchor='w')
        self.nav_buttons = {}
        self.nav_icons = {}
        for section, keys in [('抓取工作台', WORKSPACES), ('管理与帮助', ('history', 'guide'))]:
            self.label(sidebar, section, size=10, color='#92A9BE').pack(anchor='w', padx=26, pady=(14, 8))
            for key in keys:
                if not IS_MAC and key not in ('classic', 'history', 'guide'):
                    continue
                icon = tk.PhotoImage(file=str(ASSET_DIR / 'navigation' / (key + '.png')))
                self.nav_icons[key] = icon
                button = ttk.Button(sidebar, text='   ' + PAGES[key][0], image=icon, compound='left',
                                    style='Nav.TButton', command=lambda name=key: self.show_page(name))
                button.pack(fill='x', padx=12, pady=2)
                self.nav_buttons[key] = button
        bottom = self.frame(sidebar, 'sidebar')
        bottom.pack(side='bottom', fill='x', padx=21, pady=22)
        self.frame(bottom, '#304459', height=1).pack(fill='x', pady=(0, 14))
        self.label(bottom, '任务和结果保存在本机', size=10, color='#ABC1D4').pack(anchor='w')
        version_row = self.frame(bottom, 'sidebar')
        version_row.pack(fill='x', pady=(8, 0))
        self.label(version_row, 'v' + APP_VERSION, color='#FFFFFF', bold=True).pack(side='left')
        self.style.configure('Update.TButton', font=(self.font_name, 10), padding=(6, 4), borderwidth=0,
                             foreground='#81E2C5', background=COLORS['sidebar'])
        self.style.map('Update.TButton', background=[('active', '#274454')], foreground=[('disabled', '#A1B6CA')])
        self.update_button = ttk.Button(version_row, textvariable=self.update_status,
                                        style='Update.TButton', command=self.update_clicked)
        self.update_button.pack(side='right')
        self.manual_update_button = ttk.Button(bottom, text='手动下载 ↗', style='Update.TButton',
                                              command=lambda: webbrowser.open(updater.RELEASE_PAGE))
        main = self.frame(self, 'bg')
        main.grid(row=0, column=1, sticky='nsew', padx=22, pady=(15, 10))
        main.columnconfigure(0, weight=1)
        main.rowconfigure(1, weight=1)
        header = self.frame(main, 'bg')
        header.grid(row=0, column=0, sticky='ew', pady=(0, 14))
        titles = self.frame(header, 'bg')
        titles.pack(side='left')
        self.page_title = self.label(titles, '链接工作台', size=23 if self.compact else 25, bold=True)
        self.page_title.pack(anchor='w')
        self.subtitle = self.label(titles, size=11, color='muted')
        self.subtitle.pack(anchor='w', pady=(4, 0))
        self.page_badge = self.label(header, size=10, color='accent', bg=COLORS['pale'], padx=13, pady=7, bold=True)
        self.page_badge.pack(side='right')
        self.pages = {}
        for name in ('workspace', 'history', 'guide'):
            page = self.frame(main, 'bg')
            page.grid(row=1, column=0, sticky='nsew')
            self.pages[name] = page
        self.build_workspace(self.pages['workspace'])
        self.build_history(self.pages['history'])
        self.build_guide(self.pages['guide'])
        footer = self.frame(main, 'bg')
        footer.grid(row=2, column=0, sticky='ew', pady=(11, 0))
        self.status_label = self.label(footer, textvariable=self.status, color='muted', size=10, anchor='w', width=1)
        self.status_label.pack(fill='x', expand=True)
        self.show_page('classic')

    def build_workspace(self, page):
        page.columnconfigure(0, weight=1)
        page.rowconfigure(1, weight=1)
        top = self.frame(page, 'bg')
        self.input_section = top
        top.grid(row=0, column=0, sticky='ew', pady=(0, 10 if self.compact else 16))
        top.columnconfigure(0, weight=1)
        top.columnconfigure(1, minsize=300)
        input_card = self.frame(top)
        input_card.grid(row=0, column=0, sticky='nsew', padx=(0, 16))
        input_card.columnconfigure(0, weight=1)
        input_card.rowconfigure(2, weight=1)
        heading = self.frame(input_card)
        heading.grid(row=0, column=0, sticky='ew', padx=20, pady=(14, 5))
        self.label(heading, '待抓取链接', size=14, bold=True).pack(side='left')
        self.label(heading, textvariable=self.input_summary, size=10, color='accent', bold=True).pack(side='left', padx=12)
        self.import_button = ttk.Button(heading, text='导入文件 ↗', command=self.choose_input)
        self.import_button.pack(side='right')
        text_frame = self.frame(input_card, 'input', highlightbackground=COLORS['line'], highlightthickness=1)
        text_frame.grid(row=2, column=0, sticky='nsew', padx=20)
        text_frame.columnconfigure(0, weight=1)
        text_frame.rowconfigure(0, weight=1)
        self.input_text = tk.Text(text_frame, height=4 if self.compact else 5, width=20, wrap='word', undo=True,
                                  font=(self.mono_name, 11), padx=12, pady=10, bd=0,
                                  bg=COLORS['input'], fg=COLORS['ink'], insertbackground=COLORS['accent'],
                                  selectbackground='#BFE8E2', highlightthickness=0)
        self.input_text.grid(row=0, column=0, sticky='nsew')
        scrollbar = ttk.Scrollbar(text_frame, command=self.input_text.yview)
        scrollbar.grid(row=0, column=1, sticky='ns')
        self.input_text.configure(yscrollcommand=scrollbar.set)
        self.input_text.bind('<<Modified>>', self.on_input_modified)
        self.placeholder = self.label(text_frame, '在这里粘贴链接…\n\n每行一条，也可以直接粘贴一整段分享文案。',
                                      color='#8191A3', size=11, justify='left', bg=COLORS['input'])
        self.placeholder.place(x=12, y=12)
        self.placeholder.bind('<Button-1>', lambda _: self.input_text.focus_set())
        tools_row = self.frame(input_card)
        tools_row.grid(row=3, column=0, sticky='ew', padx=14, pady=(5, 2))
        self.paste_button = ttk.Button(tools_row, text='从剪贴板粘贴', style='Quiet.TButton', command=self.paste_clipboard)
        self.paste_button.pack(side='left')
        self.clean_button = ttk.Button(tools_row, text='整理链接', style='Quiet.TButton', command=self.clean_input)
        self.clean_button.pack(side='left')
        self.clear_button = ttk.Button(tools_row, text='清空', style='Quiet.TButton', command=self.clear_input)
        self.clear_button.pack(side='right')
        self.input_note_label = self.label(input_card, textvariable=self.input_note, size=9, color='muted', anchor='w', width=1, justify='left', wraplength=480)
        self.input_note_label.grid(row=5, column=0, sticky='ew', padx=20, pady=(0, 12))
        self.input_note_label.bind('<Configure>', lambda e: self.resize_wrapped_label(self.input_note_label, e.width))
        settings = self.frame(top, width=298)
        settings.grid(row=0, column=1, sticky='nsew')
        settings.columnconfigure(0, weight=1)
        title = self.frame(settings)
        title.grid(row=0, column=0, sticky='ew', padx=20, pady=(15, 6))
        self.label(title, '抓取设置', size=14, bold=True).pack(side='left')
        self.advanced_button = ttk.Button(title, text='更多', style='Quiet.TButton', command=self.show_settings)
        self.advanced_button.pack(side='right')
        modes = self.frame(settings)
        modes.grid(row=1, column=0, sticky='ew', padx=20)
        self.mode_buttons = []
        for text, mode in (('链接状态 + 互动数据', '1'), ('仅检查链接是否可访问', '0')):
            radio = ttk.Radiobutton(modes, text=text, variable=self.mode, value=mode, command=self.refresh_input)
            radio.pack(anchor='w')
            self.mode_buttons.append(radio)
        self.repair_button = ttk.Checkbutton(modes, text='修复小红书分享链接', variable=self.repair,
                                             command=self.configure_columns)
        self.line(settings).grid(row=2, column=0, sticky='ew', padx=20, pady=7)
        location = self.frame(settings)
        location.grid(row=3, column=0, sticky='ew', padx=20)
        self.label(location, '结果保存到', size=10, color='muted').pack(side='left')
        self.output_button = ttk.Button(location, text='更改', style='Quiet.TButton', command=self.choose_output)
        self.output_button.pack(side='right')
        self.output_label = self.label(settings, size=10, anchor='w', justify='left', wraplength=250, width=1)
        self.output_label.grid(row=4, column=0, sticky='ew', padx=20, pady=(0, 5))
        self.refresh_output_label()
        self.resume_button = ttk.Checkbutton(settings, text='继续上次进度，跳过已完成项', variable=self.resume)
        self.resume_button.grid(row=5, column=0, sticky='w', padx=20, pady=(3, 5))
        actions = self.frame(settings)
        actions.grid(row=6, column=0, sticky='ew', padx=20, pady=(5, 12))
        actions.columnconfigure(0, weight=1)
        self.start_button = ttk.Button(actions, text='开始抓取  →', style='Primary.TButton', command=self.start)
        self.start_button.grid(row=0, column=0, sticky='ew')
        self.stop_button = ttk.Button(actions, text='停止', command=self.stop)
        self.stop_button.grid(row=0, column=1, padx=(8, 0))
        self.stop_button.grid_remove()
        self.build_results(page)

    def build_results(self, page):
        card = self.frame(page)
        card.grid(row=1, column=0, sticky='nsew')
        card.columnconfigure(0, weight=1)
        card.rowconfigure(4, weight=1)
        header = self.frame(card)
        header.grid(row=0, column=0, sticky='ew', padx=20, pady=(8, 5) if self.compact else (12, 8))
        self.results_tab = ttk.Button(header, text='抓取结果', style='Selected.Tab.TButton', command=lambda: self.show_result_view('results'))
        self.results_tab.pack(side='left')
        self.logs_tab = ttk.Button(header, text='运行日志', style='Tab.TButton', command=lambda: self.show_result_view('logs'))
        self.logs_tab.pack(side='left')
        self.open_button = ttk.Button(header, text='打开 Excel ↗', command=self.open_result, state='disabled')
        self.open_button.pack(side='right')
        self.export_button = ttk.Button(header, text='另存为', command=self.save_as, state='disabled')
        self.export_button.pack(side='right', padx=(0, 8))
        self.focus_button = ttk.Button(header, text='展开结果', style='Quiet.TButton', command=self.toggle_result_focus)
        self.focus_button.pack(side='right', padx=(0, 8))
        self.share_button = ttk.Button(header, text='复制分享链接', command=self.copy_shares, state='disabled')
        progress_row = self.frame(card)
        progress_row.grid(row=1, column=0, sticky='ew', padx=20)
        for idx, (name, color) in enumerate(zip(('已处理', '有数据 / 可访问', '需要关注', '未处理'),
                                                 ('#3866B5', '#08786B', '#A85C0B', '#66788C'))):
            progress_row.columnconfigure(idx, weight=1, uniform='stats')
            item = self.frame(progress_row, 'input')
            item.grid(row=0, column=idx, sticky='ew', padx=(0, 8))
            self.frame(item, color, width=3).pack(side='left', fill='y', pady=9)
            self.label(item, textvariable=self.stat_values[idx], size=18, bold=True, color=color).pack(side='left', padx=(10, 7), pady=7)
            self.label(item, name, size=10, color='muted').pack(side='left')
        self.label(progress_row, textvariable=self.timer_text, size=10, color='muted').grid(row=0, column=4, padx=(4, 0))
        bar = self.frame(card)
        bar.grid(row=2, column=0, sticky='ew', padx=20, pady=(6, 6))
        track = self.frame(bar, height=5)
        track.pack(side='left', expand=True, fill='x')
        self.progress = ttk.Progressbar(track, mode='determinate', maximum=1, value=0)
        self.progress.place(relwidth=1, relheight=1)
        self.label(bar, textvariable=self.progress_text, size=10, color='muted', width=18, anchor='e').pack(side='right', padx=(12, 0))
        filters = self.frame(card)
        filters.grid(row=3, column=0, sticky='ew', padx=20, pady=(0, 6))
        self.filter_buttons = {}
        for value in ('全部', '需要关注', '已获取数据'):
            button = ttk.Button(filters, text=value, style='Tab.TButton', command=lambda selected=value: self.set_filter(selected))
            button.pack(side='left', padx=(0, 3))
            self.filter_buttons[value] = button
        self.retry_button = ttk.Button(filters, text='重试待处理链接', command=self.retry_attention, state='disabled')
        self.retry_button.pack(side='right')
        self.search_entry = ttk.Entry(filters, textvariable=self.search, width=17)
        self.search_entry.pack(side='right', padx=(0, 10))
        self.label(filters, '搜索', color='muted', size=10).pack(side='right', padx=(4, 7))
        self.table_area = self.frame(card)
        self.table_area.grid(row=4, column=0, sticky='nsew', padx=20)
        self.table_area.columnconfigure(0, weight=1)
        self.table_area.rowconfigure(0, weight=1)
        columns = ('index', 'platform', 'url', 'status', 'like', 'comment', 'favorite', 'share', 'view')
        if CLIENT_HELPER:
            columns += ('recommend', 'author', 'repaired')
        self.tree = ttk.Treeview(self.table_area, columns=columns, show='headings', selectmode='extended', height=5)
        self.tree.grid(row=0, column=0, sticky='nsew')
        titles = ('#', '平台', '链接', '处理结果', '点赞', '评论', '收藏', '分享', '播放 / 阅读')
        widths = (42, 80, 260, 124, 63, 63, 63, 63, 92)
        if CLIENT_HELPER:
            titles += ('推荐', '作者', '分享链接 ↗')
            widths += (63, 112, 184)
        for col, title, width in zip(columns, titles, widths):
            self.tree.heading(col, text=title, anchor='w')
            self.tree.column(col, width=width, minwidth=width if col != 'url' else 180, stretch=(col == 'url'), anchor='w')
        for tone, color in (('success', COLORS['ink']), ('warning', COLORS['warning']), ('danger', COLORS['danger']), ('muted', '#687D90')):
            self.tree.tag_configure(tone, foreground=color)
        scroll_y = ttk.Scrollbar(self.table_area, command=self.tree.yview)
        scroll_y.grid(row=0, column=1, sticky='ns')
        scroll_x = ttk.Scrollbar(self.table_area, orient='horizontal', command=self.tree.xview)
        scroll_x.grid(row=1, column=0, sticky='ew')
        self.tree.configure(yscrollcommand=scroll_y.set, xscrollcommand=scroll_x.set)
        self.tree.bind('<<TreeviewSelect>>', self.on_result_selected)
        self.tree.bind('<Double-1>', self.open_selected)
        self.tree.bind('<Return>', self.open_selected)
        self.tree.bind('<Button-3>', self.result_context_menu)
        self.empty_state = self.frame(self.table_area)
        self.empty_state.place(relx=.5, rely=.55, anchor='center')
        self.empty_title = self.label(self.empty_state, '等待抓取', size=14, bold=True)
        self.empty_title.pack(pady=(5, 7))
        self.empty_caption = self.label(self.empty_state, '粘贴或导入链接后，点击“开始抓取”。', color='muted', size=10)
        self.empty_caption.pack(pady=(0, 10))
        self.log_area = self.frame(card)
        self.log_area.grid(row=4, column=0, sticky='nsew', padx=20)
        self.log_area.columnconfigure(0, weight=1)
        self.log_area.rowconfigure(0, weight=1)
        self.log_text = tk.Text(self.log_area, height=5, wrap='word', state='disabled', bd=0, padx=12, pady=10,
                                bg=COLORS['input'], fg=COLORS['ink'], font=(self.mono_name, 10))
        self.log_text.grid(row=0, column=0, sticky='nsew')
        log_scroll = ttk.Scrollbar(self.log_area, command=self.log_text.yview)
        log_scroll.grid(row=0, column=1, sticky='ns')
        self.log_text.configure(yscrollcommand=log_scroll.set)
        self.log_area.grid_remove()
        detail = self.frame(card)
        detail.grid(row=5, column=0, sticky='ew', padx=20, pady=(5, 7) if self.compact else (7, 9))
        detail.columnconfigure(0, weight=1)
        self.detail_label = self.label(detail, textvariable=self.detail_text, color='muted', size=9, anchor='w', justify='left', width=1, wraplength=650)
        self.detail_label.grid(row=0, column=0, sticky='ew')
        self.detail_label.bind('<Configure>', lambda e: self.resize_wrapped_label(self.detail_label, e.width))
        self.copy_button = ttk.Button(detail, text='复制选中链接', style='Quiet.TButton', command=self.copy_selected)
        self.copy_button.grid(row=0, column=1, padx=(8, 0))
        self.set_filter('全部')

    def build_history(self, page):
        page.columnconfigure(0, weight=1)
        page.rowconfigure(0, weight=1)
        card = self.frame(page)
        card.grid(row=0, column=0, sticky='nsew')
        card.columnconfigure(0, weight=1)
        card.rowconfigure(1, weight=1)
        self.label(card, '最近任务', size=15, bold=True).grid(row=0, column=0, sticky='w', padx=22, pady=20)
        self.history_tree = ttk.Treeview(card, columns=('date', 'mode', 'total', 'done', 'state', 'checked'), show='headings', selectmode='extended')
        self.history_tree.grid(row=1, column=0, sticky='nsew', padx=(22, 0))
        for col, title, width in zip(('date', 'mode', 'total', 'done', 'state'), ('创建时间', '抓取模式', '链接数', '已处理', '任务状态'), (205, 200, 100, 100, 185)):
            self.history_tree.heading(col, text=title, anchor='w')
            self.history_tree.column(col, width=width, anchor='w')
        self.history_tree.heading('checked', text='全选', command=self.toggle_all_history)
        self.history_tree.column('checked', width=64, minwidth=64, stretch=False, anchor='center')
        scroll = ttk.Scrollbar(card, command=self.history_tree.yview)
        scroll.grid(row=1, column=1, sticky='ns', padx=(0, 20))
        self.history_tree.configure(yscrollcommand=scroll.set)
        self.history_tree.bind('<Button-1>', self.click_history_checkbox)
        self.history_tree.bind('<space>', self.toggle_history_focus)
        self.history_tree.bind('<<TreeviewSelect>>', self.sync_history_checks)
        self.history_tree.bind('<Double-1>', self.double_click_history)
        self.history_empty = self.label(card, '暂无任务记录', color='muted')
        self.history_empty.place(relx=.5, rely=.4, anchor='center')
        controls = self.frame(card)
        controls.grid(row=2, column=0, columnspan=2, sticky='ew', padx=22, pady=20)
        self.history_load_button = ttk.Button(controls, text='载入任务 / 继续处理', style='Primary.TButton', command=self.load_history)
        self.history_load_button.pack(side='left')
        ttk.Button(controls, text='打开任务结果', command=self.open_history_result).pack(side='left', padx=10)
        self.history_delete_button = ttk.Button(controls, text='删除记录…', command=self.show_delete_history)
        self.history_delete_button.pack(side='right')
        self.history_selection_text = tk.StringVar(value='已选 0 条')
        self.label(controls, '', size=10, color='muted', textvariable=self.history_selection_text).pack(side='right', padx=12)

    def build_guide(self, page):
        card = self.frame(page)
        card.pack(fill='both', expand=True)
        topics = {
            '快速上手': [
                ('选择入口', '常规网页用「链接工作台」。同一张表里有公众号、视频号、小红书和其他平台时，选「混合工作台」。单独处理笔记或微信链接可用对应专页。'),
                ('添加链接', '粘贴分享文案或 Excel 链接列，也可以导入 TXT、CSV、XLSX。工作簿读取当前工作表中所有列的链接和超链接。专页只抓对应平台。其他平台链接也保留原行，标记为“非本平台”。'),
                ('抓取与导出', '选择需要的互动数据或只查状态，更改保存目录后点“开始抓取”。完成后自动生成 Excel，包含原始链接和序号。选择结果行查看说明，双击链接打开原文。'),
                ('键盘快捷键', '⌘ O   导入文件          ⌘ Enter   开始抓取          ⌘ Shift S   另存结果'),
            ],
            '工作台': [
                ('链接工作台', '沿用原版浏览器模式。头条、抖音、微博等由无头 Chrome 处理，首次使用需联网准备驱动。“处理速度”可以调整头条并发数。视频号请用微信或混合工作台。'),
                ('小红书网页复核', '原版工作台先使用无头浏览器。遇到访问受限或验证时，使用已登录的 Chrome 复核。请在 Chrome 的“显示 → 开发者”中允许 Apple 事件中的 JavaScript，并按系统提示授权。'),
                ('混合工作台', '先集中处理公众号和视频号，再用应用宝处理小红书，最后处理网页。各组依次运行，组内逐条抓取。表格始终按输入位置回填，不用先排序。'),
                ('重复链接', '相同网址默认抓取一次并填回所有重复行。开启小红书链接修复后，每次出现的笔记单独处理，按行保存进度。'),
            ],
            '小红书': [
                ('准备客户端', '在腾讯应用宝 Mac 版中安装并打开安卓版小红书，建议先登录并停留在首页。支持笔记长链和 xhslink.cn、xhslink.com 官方短链。'),
                ('修复分享链接', '勾选“修复小红书分享链接”，程序会从笔记的分享面板复制官方链接，再展开核对笔记。请开启应用宝剪贴板同步，处理时不要复制其他内容。只需要修复时，选择“只检查状态”并保留修复勾选。'),
                ('使用修复结果', '双击分享链接打开，或用“复制分享链接”复制选中行。未选中时复制全部，缺失行留空。Excel 另存分享链接、展开链接和分享文案。“待核验”表示已复制但尚未核对成功。'),
                ('遇到验证', '先在安卓小红书中完成验证或登录并返回首页，再从任务记录续跑。已删除的笔记不会生成分享链接。'),
            ],
            '微信': [
                ('选择窗口', '登录电脑版微信，打开「搜一搜」内容窗口，收起网址输入框。首次按系统提示允许控制微信，选中带标签栏的内容窗口，按预览放大并标记顶部放大镜。'),
                ('抓取期间', '保持微信窗口在前台，不要点击、切换标签或操作剪贴板。应用会逐条打开链接并清理本条新增的标签。保留原来的搜一搜标签。'),
                ('阅读结果', '公众号文章和视频号均读取点赞、分享、推荐、评论。对应位置只显示按钮文字时记 0，无法辨认留空。删除、隐私限制、账号注销和违规禁播会在说明中注明。'),
                ('窗口变化', '本次运行期间会复用选择。更换窗口或标签栏布局后，可点“重选微信窗口”。若授权刚刚变更，退出并重新打开软件再试。'),
            ],
            '续跑与更新': [
                ('继续上次进度', '在任务记录中载入任务，保持原有处理选项并点击开始。检查失败、需验证和未处理的行会重试。如需刷新全部数据，请取消“继续上次进度”。'),
                ('停止与多选', '停止后等待当前操作完成并保存。勾选多个任务后点击“载入任务 / 继续处理”，软件按记录顺序执行。停止、任务中断或保存失败时取消后续队列。'),
                ('本机数据', '任务记录、日志、分享参数和结果保存在本机，请按需保管。删除任务默认保留 Excel，勾选同时删除才会移除对应文件。'),
                ('更新软件', '左下角显示版本和更新状态。点击“更新”后，软件下载并校验安装包，等待任务保存后再重启。0.8.0 适用于 Apple Silicon Mac，需 macOS 15.2 或更高版本。'),
            ],
        }
        if not IS_MAC:
            topics = {'浏览器抓取': [('添加链接', '粘贴或导入 TXT、CSV、XLSX，选择处理模式后开始抓取。'),
                                   ('小红书', '用 Chrome 加载下方扩展。复核时点击扩展中的“连接抓取工具”。'),
                                   ('继续处理', topics['续跑与更新'][0][1])]}
        tabs = self.frame(card)
        tabs.pack(fill='x', padx=24, pady=(22, 12))
        content = self.frame(card)
        content.pack(fill='both', expand=True, padx=28, pady=(4, 18))
        buttons = {}

        def select(name):
            for key, button in buttons.items():
                button.configure(style='Selected.Tab.TButton' if key == name else 'Tab.TButton')
            for widget in content.winfo_children():
                widget.destroy()
            for i, (title, body) in enumerate(topics[name], 1):
                self.line(content).pack(fill='x', pady=(6, 12))
                line = self.frame(content)
                line.pack(fill='x')
                self.label(line, f'{i:02}', color='accent', bold=True, size=12).pack(side='left', padx=(0, 12))
                self.label(line, title, bold=True, size=14).pack(side='left')
                self.label(content, body, size=12, color='muted', anchor='w', justify='left',
                           wraplength=725).pack(fill='x', padx=(31, 0), pady=(6, 14))
            if not IS_MAC:
                ttk.Button(content, text='打开 Chrome 扩展文件夹', command=self.open_chrome_extension).pack(anchor='w')

        for name in topics:
            buttons[name] = ttk.Button(tabs, text=name, command=lambda n=name: select(n))
            buttons[name].pack(side='left', padx=(0, 6))
        select(next(iter(topics)))

    def open_chrome_extension(self):
        destination = self.data_dir / 'Chrome扩展'
        try:
            shutil.copytree(CHROME_EXTENSION_DIR, destination, dirs_exist_ok=True)
            self.open_path(destination)
        except OSError as exc:
            messagebox.showerror('无法准备 Chrome 扩展', str(exc), parent=self)

    def record_workspace(self, record):
        if not self.clients:
            return 'classic'
        name = record.get('workspace')
        if name in WORKSPACES:
            return name
        # Local preview tasks used native signatures before workspaces were recorded.
        if record['signature'] != engine.opt_signature(record['links'], record['mode']):
            if record['signature'] == engine.opt_signature(record['links'], record['mode'], native=True):
                return 'mixed'
        return 'classic'

    def switch_workspace(self, name):
        if self.result_focus:
            self.toggle_result_focus()
        self.drafts[self.workspace] = (self.input_text.get('1.0', 'end-1c'), self.mode.get(),
                                       self.resume.get(), self.repair.get(), self.task)
        self.workspace = name
        text, mode, resume, repair, task = self.drafts.pop(name, ('', '1', True, name == 'xhs', None))
        if task and self.store.directory(task).is_dir():
            self.load_history_record(task)
        else:
            self.task = None
            self.results, self.run_links, self.log_lines = {}, [], []
            self.output_path, self.export_saved = None, False
            self.timer_text.set('')
            self.log_text.configure(state='normal')
            self.log_text.delete('1.0', 'end')
            self.log_text.configure(state='disabled')
            self.update_stats()
        self.mode.set(mode)
        self.resume.set(resume)
        self.repair.set(repair)
        self.set_input(text)
        self.search.set('')
        self.show_result_view('results')
        self.set_filter('全部')
        self.notice('就绪 · ' + WORKSPACES[name][0])
        self.detail_text.set('选择一条结果查看说明，双击链接打开原文。')

    def configure_columns(self):
        columns = ['index', 'platform', 'url', 'status']
        if self.workspace == 'wechat':
            columns += ['like', 'share', 'recommend', 'comment']
        elif self.workspace == 'xhs':
            columns += ['author', 'like', 'favorite', 'comment']
        else:
            columns += ['like', 'comment', 'favorite', 'share', 'view']
            if self.workspace == 'mixed':
                columns += ['recommend', 'author']
        if self.workspace in ('mixed', 'xhs') and (self.repair.get() or (self.task and self.task.get('repair'))):
            columns.insert(4, 'repaired')
            self.share_button.pack(side='right', padx=(0, 8))
        else:
            self.share_button.pack_forget()
        if tuple(self.tree['displaycolumns']) != tuple(columns):
            self.tree.configure(displaycolumns=columns)
            other_width = sum(self.tree.column(c, 'width') for c in columns if c != 'url')
            self.tree.column('url', width=max(180, self.tree.winfo_width() - other_width - 3))
        self.mode_buttons[1].configure(text='只检查状态，仍修复链接' if self.repair.get() else '只检查状态')
        self.refresh_input()

    def show_page(self, name):
        if name == 'workspace':
            name = self.workspace
        if name in WORKSPACES:
            if name != self.workspace:
                if self.running or (self.task and not self.export_saved):
                    self.notice('请先等待当前任务保存，或另存结果后再切换工作台。', 'warning')
                    return
                self.switch_workspace(name)
            if name in ('mixed', 'xhs'):
                self.repair_button.pack(anchor='w')
            else:
                self.repair_button.pack_forget()
            if name == 'xhs':
                self.advanced_button.pack_forget()
            else:
                if name == 'classic':
                    self.advanced_button.configure(text='处理速度', command=self.show_settings)
                else:
                    self.advanced_button.configure(text='重选微信窗口', command=self.reset_wechat)
                self.advanced_button.pack(side='right')
            self.placeholder.configure(text={
                'classic': '粘贴网页链接或分享文案…\n\n支持 TXT、CSV 和 Excel 文件',
                'mixed': '在这里粘贴多个平台的链接…\n\n无需排序，结果会填回原来的位置',
                'wechat': '粘贴公众号文章或视频号链接…\n\n可混合输入短链和长链',
                'xhs': '粘贴小红书笔记链接或分享文案…\n\n支持官方短链和笔记长链',
            }[name])
            self.configure_columns()
        self.current_page = 'workspace' if name in WORKSPACES else name
        self.pages[self.current_page].tkraise()
        title, subtitle, badge = PAGES[name]
        self.page_title.configure(text=title)
        self.subtitle.configure(text=subtitle)
        self.page_badge.configure(text=badge)
        for key, button in self.nav_buttons.items():
            button.configure(style='Active.Nav.TButton' if key == name else 'Nav.TButton')
        if name == 'history':
            self.refresh_history()

    @staticmethod
    def resize_wrapped_label(label, width):
        target = max(100, width)
        if int(label.cget('wraplength')) != target:
            label.configure(wraplength=target)

    def read_preferences(self):
        try:
            value = json.loads((self.data_dir / 'preferences.json').read_text(encoding='utf-8'))
            return value if isinstance(value, dict) else {}
        except (OSError, ValueError):
            return {}

    def save_preferences(self):
        try:
            write_private_file(self.data_dir / 'preferences.json', json.dumps(dict(
                output_dir=self.output_path_var.get(), mode=self.mode.get(), resume=self.resume.get(),
                workers=self.toutiao_workers.get()), ensure_ascii=False))
        except (OSError, tk.TclError) as exc:
            self.notice(f'设置未保存：{exc}', 'warning')

    def notice(self, text, tone='muted'):
        self.status.set(str(text).replace('\n', ' ')[:190])
        self.status_label.configure(fg=COLORS.get(tone, COLORS['muted']))

    def select_all(self, event):
        if isinstance(event.widget, tk.Text):
            event.widget.tag_add('sel', '1.0', 'end-1c')
            return 'break'

    def on_input_modified(self, _=None):
        if not self.input_text.edit_modified():
            return
        self.input_text.edit_modified(False)
        if self._edit_job:
            self.after_cancel(self._edit_job)
        self._edit_job = self.after(180, self.refresh_input)

    def refresh_input(self):
        self._edit_job = None
        raw = self.input_text.get('1.0', 'end-1c')
        if raw:
            self.placeholder.place_forget()
        else:
            self.placeholder.place(x=12, y=12)
        batch = parse_links(raw)
        scope = SCOPES.get(self.workspace)
        skipped = sum(client_for(url) != scope for url in batch.links) if scope else 0
        platform_count = len([key for key in batch.platforms if key != '不支持'])
        summary = f'{len(batch.links)} 条链接'
        if platform_count:
            summary += f'   ·   {platform_count} 个平台'
        if batch.duplicates:
            summary += f'   ·   含 {batch.duplicates} 条重复'
        if batch.unsupported:
            summary += f'   ·   {batch.unsupported} 条暂不支持'
        self.input_summary.set(summary)
        known = ' / '.join(f'{name} {count}' for name, count in batch.platforms.most_common(5))
        note = known or '支持从分享文案中提取网址，也可以直接粘贴 Excel 单元格。'
        if skipped:
            note = f'其他平台 {skipped} 条将保留原行。全部抓取请选混合工作台。'
        elif self.workspace == 'classic' and batch.platforms['视频号']:
            note = '视频号需要在微信或混合工作台抓取。'
        elif self.workspace == 'mixed':
            if batch.platforms['小红书']:
                note += '  ·  请打开应用宝中的小红书'
            if batch.platforms['微信公众号'] or batch.platforms['视频号']:
                note += '  ·  请打开微信「搜一搜」'
        elif self.workspace == 'xhs' and self.repair.get():
            note = '请开启应用宝剪贴板同步。修复期间请勿复制其他内容。'
        if batch.ignored_lines:
            note += f'  ·  跳过 {batch.ignored_lines} 行非网址内容'
        if batch.unsupported:
            note += '  ·  不支持的网址会保留并标注'
        self.input_note.set(note)
        if not self.running:
            action = '开始修复' if self.workspace == 'xhs' and self.repair.get() and self.mode.get() == '0' else '开始抓取'
            self.start_button.configure(state='normal' if len(batch.links) > skipped else 'disabled',
                                        text=f'{action}  {len(batch.links) - skipped} 条   →' if batch.links else f'{action}   →')
        return batch

    def set_input(self, text):
        if self.result_focus:
            self.toggle_result_focus()
        self.input_text.configure(state='normal')
        self.input_text.delete('1.0', 'end')
        self.input_text.insert('1.0', text)
        self.input_text.edit_reset()
        self.refresh_input()

    def clear_input(self):
        if not self.running:
            self.set_input('')
            self.input_path.set('')
            self.notice('已清空输入；已完成的结果仍保留在任务记录中。')

    def clean_input(self):
        if self.running:
            return
        batch = self.refresh_input()
        if batch.links:
            self.set_input('\n'.join(batch.links))
            self.notice(f'已整理 {len(batch.links)} 条链接，重复行保留；跳过 {batch.ignored_lines} 行非网址内容。', 'accent')

    def paste_clipboard(self):
        if self.running:
            return
        try:
            text = self.clipboard_get()
            if self.input_text.get('1.0', 'end-1c').strip():
                self.input_text.insert('end', '\n')
            self.input_text.insert('end', text)
            self.input_text.see('end')
            self.input_text.focus_set()
            self.refresh_input()
        except tk.TclError:
            self.notice('剪贴板中没有可粘贴的文字。', 'warning')

    def choose_input(self):
        if self.running:
            return
        path = filedialog.askopenfilename(parent=self, title='导入链接文件', filetypes=[('链接文件', '*.txt *.csv *.xlsx'), ('所有文件', '*.*')])
        if path:
            self.import_file(path)

    def import_file(self, path):
        if self.running:
            return
        try:
            values = read_links(path)
            # Extract URLs from cells before display so captions and headers are not sent to the engine.
            imported = parse_links('\n'.join(values), deduplicate=False)
            if not imported.links:
                self.notice('文件中没有找到完整的 http / https 链接，请检查工作表或文件内容。', 'warning')
                return
            text = '\n'.join(imported.links)
            existing = self.input_text.get('1.0', 'end-1c').strip()
            self.set_input(existing + '\n' + text if existing else text)
            self.input_path.set(str(path))
            self.show_page('workspace')
            self.notice(f'已导入 {len(imported.links)} 条网址：{Path(path).name}。原顺序和重复行已保留。', 'accent')
        except Exception as exc:
            self.notice(f'导入失败：{exc}。请确认文件可读取且没有加密。', 'danger')

    def refresh_output_label(self):
        path = Path(self.output_path_var.get()).expanduser()
        try:
            display = '~/' + str(path.relative_to(Path.home()))
        except ValueError:
            display = str(path)
        self.output_label.configure(text=display if len(display) < 64 else '…/' + '/'.join(path.parts[-2:]))

    def choose_output(self):
        if self.running:
            return
        initial = Path(self.output_path_var.get()).expanduser()
        path = filedialog.askdirectory(parent=self, title='选择结果保存文件夹', initialdir=str(initial if initial.is_dir() else Path.home()))
        if path:
            self.output_path_var.set(path)
            self.refresh_output_label()
            self.save_preferences()

    def reset_wechat(self):
        if not self.running and self.clients:
            self.clients.close()
            self.notice('已清除窗口选择，下次抓取微信链接时可重新选择并标记放大镜。', 'accent')

    def show_settings(self):
        if self.running:
            return
        dialog = tk.Toplevel(self)
        dialog.title('更多设置')
        dialog.configure(bg=COLORS['surface'])
        dialog.geometry('470x300')
        dialog.resizable(False, False)
        dialog.transient(self)
        self.label(dialog, '处理速度', size=17, bold=True).pack(anchor='w', padx=26, pady=(24, 16))
        for text, value in (('稳妥 · 头条单页处理', 1), ('标准 · 头条同时处理 2 页（推荐）', 2), ('较快 · 头条同时处理 3 页', 3)):
            ttk.Radiobutton(dialog, text=text, variable=self.toutiao_workers, value=value).pack(anchor='w', padx=26)
        self.label(dialog, '抖音、快手保持单页处理，总浏览器数不超过 4。', size=10, color='muted').pack(anchor='w', padx=26, pady=(7, 12))
        def close():
            self.save_preferences()
            dialog.destroy()
        ttk.Button(dialog, text='完成', style='Primary.TButton', command=close).pack(anchor='e', padx=26)
        dialog.protocol('WM_DELETE_WINDOW', close)
        dialog.grab_set()

    def set_running(self, value):
        self.running = value
        state = 'disabled' if value else 'normal'
        self.input_text.configure(state=state)
        for widget in [self.import_button, self.paste_button, self.clear_button, self.clean_button,
                       self.advanced_button, self.output_button, self.resume_button, self.history_load_button,
                       self.history_delete_button, self.repair_button, self.share_button,
                       *self.mode_buttons]:
            widget.configure(state=state)
        if value:
            self.start_button.configure(state='disabled', text='正在抓取…')
            self.stop_button.configure(state='normal', text='停止')
            self.stop_button.grid()
            self.retry_button.configure(state='disabled')
        else:
            self.stop_button.grid_remove()
            self.refresh_input()
            self.update_result_actions()

    def start(self):
        if self.running:
            return
        batch = self.refresh_input()
        if not batch.links:
            self.notice('请先粘贴链接，或导入包含链接的文件。', 'warning')
            self.input_text.focus_set()
            return
        output_dir = Path(self.output_path_var.get()).expanduser()
        mode = self.mode.get()
        clients = self.clients if self.workspace != 'classic' else None
        scope = SCOPES.get(self.workspace)
        if scope and not any(client_for(url) == scope for url in batch.links):
            self.notice(f'未找到{scope}链接，其他平台可在混合工作台抓取。', 'warning')
            return
        repair = self.repair.get() and self.workspace in ('mixed', 'xhs')
        try:
            workers = 1 if clients else int(self.toutiao_workers.get())
            if workers not in (1, 2, 3):
                raise ValueError('处理速度应为 1、2 或 3')
            output_dir.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryFile(dir=output_dir):
                pass
            self.data_dir.mkdir(parents=True, exist_ok=True)
            if not remove_legacy_captcha_credentials(self.data_dir / 'yzm.txt'):
                raise OSError('无法清理旧版验证码配置')
            signature = engine.opt_signature(batch.links, mode, native=bool(clients), repair=repair, scope=scope)
            previous = self.store.latest_checkpoint(signature) if self.resume.get() else None
            if self.resume.get() and self.task and self.task.get('signature') == signature:
                checkpoint = self.store.directory(self.task) / '链接判断结果_进行中.json'
                previous = checkpoint if checkpoint.is_file() else None
            record = self.store.create(batch.links, mode, signature, output_dir, workspace=self.workspace, repair=repair)
            task_dir = self.store.directory(record)
            write_private_file(task_dir / 'urls.txt', '\n'.join(batch.links) + '\n')
            write_private_file(task_dir / 'settings.txt', f'只判断链接or抓取互动数和链接判断(0/1):{mode}\n')
            if previous:
                shutil.copy2(previous, task_dir / '链接判断结果_进行中.json')
        except (OSError, ValueError, tk.TclError) as exc:
            self.notice(f'无法开始：{exc}。请检查输入及保存目录权限。', 'danger')
            return
        self.save_preferences()
        self.task = record
        self.run_links = list(batch.links)
        self.run_mode = mode
        self.results = {}
        self.output_path = Path(record['output'])
        self.export_saved = False
        self.started_at = time.monotonic()
        self.elapsed = 0
        self.stopping = False
        self.log_lines.clear()
        self.log_text.configure(state='normal')
        self.log_text.delete('1.0', 'end')
        self.log_text.configure(state='disabled')
        self.search.set('')
        self.set_filter('全部')
        self.show_result_view('results')
        self.show_page('workspace')
        self.set_running(True)
        self.update_stats()
        self.progress_text.set(f'准备中 · 0 / {len(batch.links)}')
        self.notice('正在将链接按平台分组，结果将按原位置回填…' if clients else '正在准备浏览器；首次使用可能需要下载组件，请保持联网。', 'accent')
        self.detail_text.set('结果按原顺序回填，点击任意一行查看说明。' if clients else '结果将逐条更新；数值为 0 或未获取的指标显示为“—”，导出 Excel 时留空。')
        self.append_log(f'新任务：{len(batch.links)} 条链接；{"继续上次进度" if self.resume.get() else "重新抓取全部"}。')
        engine.OPT_BASE_DIR = task_dir
        os.environ.setdefault('SE_CACHE_PATH', str(self.data_dir / 'selenium-cache'))
        engine.OPT_STOP_EVENT.clear()
        args = ['--input', str(task_dir / 'urls.txt'), '--output', str(self.output_path),
                '--toutiao-workers', str(workers), '--douyin-workers', '1', '--other-workers', '1', '--checkpoint-every', '10']
        if self.resume.get():
            args.append('--resume')
        self.worker_thread = threading.Thread(target=self.run_engine, args=(args, clients, repair, scope), daemon=True)
        self.worker_thread.start()

    def run_engine(self, args, clients, repair, scope):
        writer = QueueWriter(self.events)
        try:
            with contextlib.redirect_stdout(writer), contextlib.redirect_stderr(writer):
                return_code = engine.opt_main(args, client_session=clients, repair=repair, scope=scope, on_event=lambda kind, payload: self.events.put((kind, payload)))
            self.events.put(('done', return_code))
        except Exception as exc:
            self.events.put(('fatal', f'{type(exc).__name__}: {exc}'))

    def stop(self):
        self._history_queue.clear()
        if self.running and not self.stopping:
            self.stopping = True
            engine.OPT_STOP_EVENT.set()
            self.notice('正在停止，等待当前操作结束后保存已完成结果。', 'warning')
            self.stop_button.configure(state='disabled', text='停止中')
            self.start_button.configure(text='正在停止…')

    def drain_events(self):
        changed = False
        for _ in range(160):
            try:
                event, value = self.events.get_nowait()
            except queue.Empty:
                break
            if event == 'log':
                self.append_log(value)
            elif event == 'prepared':
                self.results = value['restored']
                changed = True
                if self.results:
                    self.append_log(f'恢复了 {len(self.results)} 条结果；这些数据来自上次抓取。')
            elif event == 'result':
                self.results[value['index']] = value['row']
                changed = True
            elif event == 'phase':
                if not self.stopping or value['text'].startswith('正在保存'):
                    self.notice(value['text'], 'accent')
            elif event == 'saved':
                self.export_saved = Path(value['path']).is_file()
            elif event == 'done':
                self.finish(value)
            elif event == 'fatal':
                self.append_log(value)
                self.finish(1, error=value)
            elif event == 'update_progress':
                self.update_status.set(value)
            elif event == 'update_ready':
                self.pending_update = value
                self.update_status.set('准备重启…')
                self.after(3000, self.install_pending_update)
            elif event == 'update_available':
                self.available_release = value
                self.update_busy = False
                self.update_status.set('更新')
                self.update_button.configure(state='normal')
                self.manual_update_button.pack_forget()
            elif event == 'update_finished':
                self.update_busy = False
                self.update_button.configure(state='normal' if value[2] else 'disabled')
                self.update_status.set(('重试更新' if self.available_release else '重试检查')
                                       if value[2] else '已是最新版')
                if value[2]:
                    self.manual_update_button.pack(anchor='w', pady=(3, 0))
                else:
                    self.manual_update_button.pack_forget()
                if value[1]:
                    self.notice(value[0], 'warning' if value[2] else 'accent')
        if changed:
            self.update_stats()
            self.schedule_table()
        self.after(100, self.drain_events)

    def append_log(self, text):
        stamped = f'{time.strftime("%H:%M:%S")}  {text}'
        self.log_lines.append(stamped)
        if len(self.log_lines) > 1200:
            self.log_lines = self.log_lines[-1200:]
        self.log_text.configure(state='normal')
        at_bottom = self.log_text.yview()[1] >= .98
        self.log_text.insert('end', stamped + '\n')
        line_count = int(self.log_text.index('end-1c').split('.')[0])
        if line_count > 1201:
            self.log_text.delete('1.0', f'{line_count - 1200}.0')
        if at_bottom:
            self.log_text.see('end')
        self.log_text.configure(state='disabled')

    def tick(self):
        if self.running and self.started_at is not None:
            self.elapsed = int(time.monotonic() - self.started_at)
            self.timer_text.set(f'已用时 {self.elapsed // 60:02d}:{self.elapsed % 60:02d}')
        self.after(500, self.tick)

    def update_stats(self):
        done = len(self.results)
        total = len(self.run_links)
        infos = [describe_result(row, self.run_mode) for row in self.results.values()]
        counts = (done, sum(info.tone == 'success' for info in infos), sum(info.review for info in infos), max(0, total - done))
        for var, value in zip(self.stat_values, counts):
            var.set(str(value))
        self.progress.configure(maximum=max(1, total), value=done)
        if total:
            self.progress_text.set(f'{round(done / total * 100)}% · {done} / {total}')
        else:
            self.progress_text.set('等待开始')
        self.update_result_actions()

    def finish(self, code, error=None):
        self.elapsed = int(time.monotonic() - self.started_at) if self.started_at else 0
        self.timer_text.set(f'用时 {self.elapsed // 60:02d}:{self.elapsed % 60:02d}')
        self.set_running(False)
        completed, total = len(self.results), len(self.run_links)
        review = sum(describe_result(row, self.run_mode).review for row in self.results.values())
        if error or not self.export_saved:
            state = '结果未保存'
            self.notice(f'未能保存 Excel：{error or "没有收到保存成功确认"}。可点击“另存为”保存当前结果。', 'danger')
        elif self.stopping or completed < total or code:
            state = '已停止' if self.stopping else '部分完成'
            self.notice(f'{state} · 已处理 {completed}/{total} 条，Excel 已保存。可从任务记录继续。', 'warning')
        elif review:
            state = '完成 · 需关注'
            self.notice(f'已完成并保存 · {total} 条链接中有 {review} 条需要关注，可切换筛选查看原因。', 'warning')
        else:
            state = '已完成'
            self.notice(f'已完成 · {total} 条链接的结果已保存，可直接打开 Excel。', 'accent')
        if self.task:
            self.task.update(state=state, completed=completed, saved=self.export_saved,
                             elapsed=self.elapsed, attention=review, finished_at=time.strftime('%Y-%m-%d %H:%M:%S'))
            try:
                self.store.save(self.task)
                write_private_file(self.store.directory(self.task) / '运行日志.txt', '\n'.join(self.log_lines))
            except OSError as exc:
                self.notice(f'{self.status.get()}；任务记录保存失败：{exc}', 'warning')
        self.update_stats()
        self.schedule_table()
        if self.current_page == 'history':
            self.refresh_history()
        if self.close_when_done and self.export_saved:
            self.after_idle(self.close_app)
        self.close_when_done = False
        if self._history_queue:
            if error or not self.export_saved or self.stopping or code or completed < total:
                self._history_queue.clear()
                self.notice(self.status.get() + ' 批量处理已暂停，后续任务未启动。', 'warning')
            else:
                self.continue_history_queue()

    def retry_candidates(self):
        selected = []
        for index, url in enumerate(self.run_links, 1):
            row = self.results.get(index)
            if row is None or row.get('链接状态') in engine.OPT_RETRYABLE_STATUSES:
                selected.append(url)
        return selected

    def update_result_actions(self):
        self.share_button.configure(state='normal' if not self.running and any(
            row.get('分享链接') for row in self.results.values()) else 'disabled')
        self.open_button.configure(state='normal' if self.export_saved and self.output_path and self.output_path.is_file() else 'disabled')
        self.export_button.configure(state='normal' if self.run_links else 'disabled')
        self.retry_button.configure(state='normal' if not self.running and self.retry_candidates() else 'disabled')

    def retry_attention(self):
        if self.running:
            return
        links = self.retry_candidates()
        if not links:
            return
        self.set_input('\n'.join(self.run_links))
        self.mode.set(self.run_mode)
        self.repair.set(bool(self.task and self.task.get('repair')))
        self.configure_columns()
        self.resume.set(True)
        self.notice(f'已保留原任务全部行，点击开始将重试 {len(links)} 条待处理链接。', 'warning')
        self.input_text.focus_set()

    def set_filter(self, value):
        self.current_filter = value
        for key, button in self.filter_buttons.items():
            button.configure(style='Selected.Tab.TButton' if key == value else 'Tab.TButton')
        self.schedule_table()

    def schedule_table(self):
        if not self._table_job:
            self._table_job = self.after(80, self.render_table)

    def render_table(self):
        self._table_job = None
        search = self.search.get().strip().lower()
        visible = []
        for index, url in enumerate(self.run_links, 1):
            row = self.results.get(index, {'链接': url, '链接状态': '未处理'})
            info = describe_result(row, self.run_mode)
            if self.current_filter == '需要关注' and not info.review:
                continue
            if self.current_filter == '已获取数据' and info.tone != 'success':
                continue
            platform_label = platform_name(url)
            share = row.get('分享链接', '')
            if search and search not in f'{url} {platform_label} {info.label} {share} {row.get("作者", "")}'.lower():
                continue
            iid = str(index)
            visible.append(iid)
            if row.get('抓取方式'):
                metrics = tuple(row.get(key) or '—' for key in METRICS)
            else:
                metrics = tuple(metric_text(row.get(key)) for key in METRICS)
            values = (index, platform_label, url, info.label, *metrics)
            if CLIENT_HELPER:
                values += (row.get('推荐') or '—', row.get('作者') or '—', share or '—')
            fingerprint = (values, info.tone)
            if not self.tree.exists(iid):
                self.tree.insert('', 'end', iid=iid, values=values, tags=(info.tone,))
            elif self._rendered.get(iid) != fingerprint:
                self.tree.item(iid, values=values, tags=(info.tone,))
            self._rendered[iid] = fingerprint
        visible_set = set(visible)
        for iid in self.tree.get_children():
            if iid not in visible_set:
                self.tree.delete(iid)
                self._rendered.pop(iid, None)
        for position, iid in enumerate(visible):
            self.tree.move(iid, '', position)
        if visible:
            self.empty_state.place_forget()
        else:
            self.empty_title.configure(text='没有符合条件的结果' if self.run_links else '等待抓取')
            self.empty_caption.configure(text='请调整筛选或搜索内容。' if self.run_links else '粘贴或导入链接后，点击“开始抓取”。')
            self.empty_state.place(relx=.5, rely=.55, anchor='center')

    def show_result_view(self, name):
        self.result_view = name
        self.results_tab.configure(style='Selected.Tab.TButton' if name == 'results' else 'Tab.TButton')
        self.logs_tab.configure(style='Selected.Tab.TButton' if name == 'logs' else 'Tab.TButton')
        if name == 'results':
            self.log_area.grid_remove()
            self.table_area.grid()
        else:
            self.table_area.grid_remove()
            self.log_area.grid()

    def toggle_result_focus(self):
        self.result_focus = not self.result_focus
        if self.result_focus:
            self.input_section.grid_remove()
            self.focus_button.configure(text='返回输入')
        else:
            self.input_section.grid()
            self.focus_button.configure(text='展开结果')

    def selected_urls(self):
        return [self.run_links[i - 1] for i in sorted(map(int, self.tree.selection())) if 0 < i <= len(self.run_links)]

    def on_result_selected(self, _=None):
        selected = self.tree.selection()
        if selected:
            row = self.results.get(int(selected[0]), {'链接状态': '未处理'})
            self.detail_text.set(describe_result(row, self.run_mode).hint)

    def open_selected(self, event=None):
        if event is not None and hasattr(event, 'y') and event.type == tk.EventType.ButtonPress:
            if self.tree.identify_region(event.x, event.y) not in ('cell', 'tree'):
                return
            column = self.tree.identify_column(event.x)
            if column and self.tree.column(column, 'id') == 'repaired':
                iid = self.tree.identify_row(event.y)
                share = self.results.get(int(iid), {}).get('分享链接', '') if iid else ''
                if valid_url(share):
                    webbrowser.open(share)
                return
        urls = self.selected_urls()
        if urls and valid_url(urls[0]):
            webbrowser.open(urls[0])

    def copy_shares(self):
        if self.running:
            return
        indices = sorted(map(int, self.tree.selection())) or range(1, len(self.run_links) + 1)
        links = [self.results.get(i, {}).get('分享链接', '') for i in indices]
        if not any(links):
            self.notice('当前范围没有可复制的分享链接。', 'warning')
            return
        self.clipboard_clear()
        self.clipboard_append('\n'.join(links))
        self.notice(f'已复制 {sum(map(bool, links))} 条分享链接，共 {len(links)} 行，缺失位置保留空行。', 'accent')

    def copy_selected(self):
        urls = self.selected_urls()
        if urls:
            self.clipboard_clear()
            self.clipboard_append('\n'.join(urls))
            self.notice(f'已复制 {len(urls)} 条链接。', 'accent')
        else:
            self.notice('请先在结果表中选择链接。')

    def result_context_menu(self, event):
        iid = self.tree.identify_row(event.y)
        if not iid:
            return
        if iid not in self.tree.selection():
            self.tree.selection_set(iid)
        menu = tk.Menu(self, tearoff=False)
        menu.add_command(label='在浏览器打开', command=self.open_selected)
        menu.add_command(label='复制选中链接', command=self.copy_selected)
        menu.tk_popup(event.x_root, event.y_root)

    def open_path(self, path):
        try:
            path = Path(path)
            if not path.exists():
                self.notice('文件已移动或删除。已有结果可以点击“另存为”重新导出。', 'warning')
                return
            if platform.system() == 'Windows':
                os.startfile(str(path))
            else:
                subprocess.run(['open' if platform.system() == 'Darwin' else 'xdg-open', str(path)], check=True)
            return True
        except (OSError, subprocess.SubprocessError) as exc:
            self.notice(f'无法打开文件：{exc}', 'danger')
        return False

    def open_result(self):
        if self.output_path and self.export_saved:
            self.open_path(self.output_path)

    def open_output_dir(self):
        self.open_path(Path(self.output_path_var.get()).expanduser())

    def save_as(self):
        if not self.run_links:
            return
        path = filedialog.asksaveasfilename(parent=self, title='另存当前结果', defaultextension='.xlsx',
                    initialdir=self.output_path_var.get(), initialfile=f'链接热度结果_{time.strftime("%Y%m%d-%H%M%S")}.xlsx',
                    filetypes=[('Excel 工作簿', '*.xlsx')])
        if not path:
            return
        if self.running and self.output_path and Path(path).resolve() == self.output_path.resolve():
            self.notice('任务仍在运行，请选择另一个文件名保存当前快照。', 'warning')
            return
        try:
            snapshot = {index: dict(row) for index, row in self.results.items()}
            write_result_workbook(path, snapshot, self.run_links, self.run_mode, repair=bool(self.task and self.task.get('repair')))
            if self.task:
                self.store.register_export(self.task, path)
            if not self.running and not self.export_saved:
                self.output_path = Path(path)
                self.export_saved = True
                if self.task:
                    self.task.update(output=str(path), saved=True, state='手动保存')
                    self.store.save(self.task)
                self.update_result_actions()
            self.notice(f'已另存 {len(snapshot)} 条已处理结果；未处理链接也已标注：{Path(path).name}', 'accent')
        except OSError as exc:
            self.notice(f'另存失败：{exc}。请检查文件是否正被 Excel 占用。', 'danger')

    def refresh_history(self):
        selected = self.history_tree.selection()
        self.history_tree.delete(*self.history_tree.get_children())
        records = self.store.records()
        self._history_records = {record['id']: record for record in records}
        for record in records:
            state = record.get('state', '未知')
            if state in ('已完成', '完成 · 需关注'):
                rows = self.store.results(record)
                review = any(describe_result(row, record.get('mode', '1')).review for row in rows.values())
                state = '完成 · 需关注' if review else '已完成'
            if state == '准备中':
                state = '正在处理' if self.running and self.task and record['id'] == self.task['id'] else '可恢复 / 未完成'
            if record.get('saved') and not Path(record.get('output', '')).is_file():
                state = '结果文件已移动'
            self.history_tree.insert('', 'end', iid=record['id'], values=(record['created_at'],
                WORKSPACES[self.record_workspace(record)][0] + (' · 互动' if record['mode'] == '1' else ' · 状态')
                + (' + 修复' if record.get('repair') else ''), record['total'], record['completed'], state, '☐'))
        self.history_tree.selection_set([key for key in selected if key in self._history_records])
        self.sync_history_checks()
        if records:
            self.history_empty.place_forget()
        else:
            self.history_empty.place(relx=.5, rely=.4, anchor='center')

    def sync_history_checks(self, event=None):
        selected = set(self.history_tree.selection())
        children = self.history_tree.get_children()
        for key in children:
            self.history_tree.set(key, 'checked', '☑' if key in selected else '☐')
        self.history_tree.heading('checked', text='取消全选' if children and len(selected) == len(children) else '全选')
        self.history_selection_text.set(f'已选 {len(selected)} 条')

    def toggle_all_history(self):
        children = self.history_tree.get_children()
        self.history_tree.selection_set(() if len(self.history_tree.selection()) == len(children) else children)
        self.sync_history_checks()

    def click_history_checkbox(self, event):
        if self.history_tree.identify_column(event.x) == '#6':
            key = self.history_tree.identify_row(event.y)
            if key:
                self.history_tree.selection_toggle(key)
                self.history_tree.focus(key)
                self.sync_history_checks()
                return 'break'

    def toggle_history_focus(self, event=None):
        key = self.history_tree.focus()
        if key:
            self.history_tree.selection_toggle(key)
            self.sync_history_checks()
        return 'break'

    def double_click_history(self, event):
        if self.history_tree.identify_column(event.x) != '#6' and self.history_tree.identify_row(event.y):
            self.load_history()
        return 'break'

    def selected_history_records(self):
        selected = set(self.history_tree.selection())
        return [self._history_records[key] for key in self.history_tree.get_children()
                if key in selected and key in self._history_records]

    def show_delete_history(self):
        if self.running:
            self.notice('请先停止任务并等待保存，再删除记录。', 'warning')
            return
        records = self.selected_history_records()
        if not records:
            self.notice('请先选择要删除的任务记录，可多选。')
            return
        try:
            files, shared = self.store.deletion_files(records)
        except (OSError, ValueError, RuntimeError) as exc:
            self.notice(f'无法读取删除范围：{exc}', 'danger')
            return
        dialog = tk.Toplevel(self)
        dialog.title('删除任务记录')
        dialog.configure(bg=COLORS['surface'])
        dialog.geometry('720x440')
        dialog.transient(self)
        dialog.columnconfigure(0, weight=1)
        dialog.rowconfigure(3, weight=1)
        self.label(dialog, f'删除 {len(records)} 条任务记录', size=17, bold=True).grid(row=0, column=0, sticky='w', padx=24, pady=(22, 12))
        self.label(dialog, '记录中的链接、进度和日志会一并删除，此操作无法撤销。', size=10, color='muted').grid(row=1, column=0, sticky='w', padx=24)
        delete_files = tk.BooleanVar(dialog, value=False)
        ttk.Checkbutton(dialog, text='同时删除以下 Excel 结果文件', variable=delete_files).grid(row=2, column=0, sticky='w', padx=24, pady=12)
        file_area = self.frame(dialog, 'input')
        file_area.grid(row=3, column=0, sticky='nsew', padx=24)
        file_area.columnconfigure(0, weight=1)
        file_area.rowconfigure(0, weight=1)
        listing = tk.Text(file_area, height=7, wrap='char', font=(self.font_name, 10), bg=COLORS['input'], bd=0, padx=10, pady=10)
        listing.grid(row=0, column=0, sticky='nsew')
        scrollbar = ttk.Scrollbar(file_area, command=listing.yview)
        scrollbar.grid(row=0, column=1, sticky='ns')
        listing.configure(yscrollcommand=scrollbar.set)
        listing.insert('1.0', '\n'.join(str(path) for path in files) or '没有关联的结果文件。')
        listing.configure(state='disabled')
        self.label(dialog, f'另有 {len(shared)} 个文件仍被其他任务引用，将保留。' if shared else '未勾选时保留 Excel 文件。', size=10, color='muted').grid(row=4, column=0, sticky='w', padx=24, pady=10)
        controls = self.frame(dialog)
        controls.grid(row=5, column=0, sticky='e', padx=24, pady=(0, 20))
        ttk.Button(controls, text='取消', command=dialog.destroy).pack(side='left', padx=(0, 10))
        def confirm():
            remove_files = delete_files.get()
            dialog.destroy()
            self.delete_history_records(records, remove_files)
        ttk.Button(controls, text='删除', command=confirm).pack(side='left')
        dialog.grab_set()

    def delete_history_records(self, records, delete_files=False):
        if self.running:
            self.notice('请先停止任务并等待保存，再删除记录。', 'warning')
            return
        try:
            result = self.store.delete_records(records, delete_files)
        except (OSError, ValueError, RuntimeError) as exc:
            self.notice(f'删除失败：{exc}', 'danger')
            return
        for name, draft in list(self.drafts.items()):
            if draft[-1] and draft[-1]['id'] in result['deleted']:
                self.drafts.pop(name)
        if self.task and self.task['id'] in result['deleted']:
            if self.refresh_input().links == self.run_links:
                self.set_input('')
            self.task = None
            self.run_links, self.results = [], {}
            self.output_path, self.export_saved = None, False
            self.log_lines.clear()
            self.log_text.configure(state='normal')
            self.log_text.delete('1.0', 'end')
            self.log_text.configure(state='disabled')
            self.timer_text.set('')
            self.detail_text.set('选择一条结果查看说明；双击链接可在浏览器中打开。')
            self.update_stats()
            self.schedule_table()
        self.refresh_history()
        summary = f'已删除 {len(result["deleted"])} 条记录、{len(result["removed_files"])} 个结果文件。'
        if result['errors']:
            summary += ' 部分删除失败，记录已保留：' + next(iter(result['errors'].values()))
        self.notice(summary, 'danger' if result['errors'] else 'accent')
        return result

    def load_history(self):
        if self.running:
            self.notice('当前任务仍在运行，请先停止并等待保存，再载入其他任务。', 'warning')
            return
        records = self.selected_history_records()
        if not records:
            self.notice('请先勾选任务记录。')
            return
        if len(records) > 1:
            self._history_queue = list(records)
            self.continue_history_queue()
        else:
            self.load_history_record(records[0])

    def continue_history_queue(self):
        record = self._history_queue.pop(0)
        self.load_history_record(record)
        self.start()
        if not self.running:
            self._history_queue.clear()
        elif self._history_queue:
            self.notice(f'正在批量继续处理 · 后续还有 {len(self._history_queue)} 个任务；点击停止可取消后续处理。', 'accent')

    def load_history_record(self, record):
        target = self.record_workspace(record)
        if target != self.workspace:
            self.switch_workspace(target)
        self.task = record
        self.repair.set(bool(record.get('repair')))
        self.run_links = list(record['links'])
        self.run_mode = record['mode']
        self.results = self.store.results(record)
        self.output_path = Path(record['output'])
        self.export_saved = bool(record.get('saved') and self.output_path.is_file())
        self.set_input('\n'.join(self.run_links))
        self.mode.set(self.run_mode)
        self.resume.set(True)
        self.search.set('')
        self.set_filter('全部')
        self.show_result_view('results')
        self.show_page('workspace')
        self.elapsed = record.get('elapsed', 0)
        self.timer_text.set(f'上次用时 {self.elapsed // 60:02d}:{self.elapsed % 60:02d}')
        self.log_text.configure(state='normal')
        self.log_text.delete('1.0', 'end')
        try:
            previous_logs = (self.store.directory(record) / '运行日志.txt').read_text(encoding='utf-8')
        except OSError:
            previous_logs = '此任务尚无已保存的日志。'
        self.log_text.insert('1.0', previous_logs)
        self.log_text.configure(state='disabled')
        self.update_stats()
        self.notice(f'已载入 {record["created_at"]} 的任务。点击开始可继续；更新数据请取消“继续上次进度”。', 'accent')

    def open_history_result(self):
        records = self.selected_history_records()
        if not records:
            self.notice('请先勾选任务记录。')
            return
        opened, missing, failed = set(), 0, 0
        for record in records:
            path = Path(record.get('output', ''))
            if not record.get('saved') or not path.is_file():
                missing += 1
                continue
            if path in opened:
                continue
            try:
                if self.open_path(str(path)):
                    opened.add(path)
                else:
                    failed += 1
            except OSError:
                failed += 1
        self.notice(f'已请求打开 {len(opened)} 个结果文件；{missing} 条记录无可用 Excel，{failed} 个打开失败。',
                    'warning' if missing or failed else 'accent')

    def update_clicked(self):
        if self.available_release is None:
            self.check_updates(manual=True)
        else:
            self.download_update()

    def check_updates(self, manual=False):
        if self.update_busy:
            return
        self.update_busy = True
        self.update_button.configure(state='disabled')
        self.update_status.set('检查中…')

        def worker():
            try:
                release = updater.check_release(APP_VERSION)
                if release is None:
                    self.events.put(('update_finished', ('已是最新版', manual, False)))
                else:
                    self.events.put(('update_available', release))
            except Exception as exc:
                self.events.put(('update_finished', (f'检查更新失败：{exc}', manual, True)))

        threading.Thread(target=worker, name='release-check', daemon=True).start()

    def download_update(self):
        if self.update_busy or self.available_release is None:
            return
        if self.running:
            self.notice('请等待当前抓取任务结束后再点击更新。', 'warning')
            return
        if not getattr(sys, 'frozen', False):
            webbrowser.open(updater.RELEASE_PAGE)
            self.notice('源码运行时请下载并安装正式版。')
            return
        self.update_busy = True
        self.update_button.configure(state='disabled')
        self.update_status.set('下载中…')
        release = self.available_release

        def worker():
            try:
                prepared = updater.prepare_update(release)
                self.events.put(('update_ready', prepared))
            except Exception as exc:
                self.events.put(('update_finished', (f'更新未完成：{exc}', True, True)))

        threading.Thread(target=worker, name='release-download', daemon=True).start()

    def install_pending_update(self):
        if self.pending_update is None:
            return
        if self.running or (self.task and not self.export_saved) or self.grab_current():
            self.update_status.set('等待任务保存')
            self.after(1500, self.install_pending_update)
            return
        try:
            self.save_preferences()
            write_private_file(self.data_dir / 'update-input.txt', self.input_text.get('1.0', 'end-1c'))
            updater.launch_installer(self.pending_update, os.getpid(), self.data_dir)
        except Exception as exc:
            self.update_busy = False
            self.update_button.configure(state='normal')
            self.update_status.set('更新')
            self.notice(f'自动安装失败：{exc}', 'warning')
            if self.pending_update:
                shutil.rmtree(self.pending_update.directory, ignore_errors=True)
                self.pending_update = None
            return
        self.pending_update = None
        self.destroy()

    def close_app(self):
        if self.running:
            if messagebox.askyesno(APP_TITLE, '任务仍在运行。要完成当前页面、保存已有结果后自动退出吗？', parent=self):
                self.close_when_done = True
                self.stop()
            return
        self.save_preferences()
        self.destroy()

    def destroy(self):
        if self.clients:
            self.clients.close()
        # Cancel Tcl timers before destroying widgets, including queued render jobs.
        with contextlib.suppress(tk.TclError):
            for timer in self.tk.splitlist(self.tk.call('after', 'info')):
                self.after_cancel(timer)
        super().destroy()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=APP_TITLE)
    parser.add_argument('--data-dir', type=Path, help=argparse.SUPPRESS)
    parser.add_argument('--output-dir', type=Path, help=argparse.SUPPRESS)
    parser.add_argument('--smoke-test', type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.smoke_test:
        from runtime_smoke import run_smoke_test
        run_smoke_test(UrlHeatApp, args.smoke_test, integrated=bool(CLIENT_HELPER))
    else:
        UrlHeatApp(data_dir=args.data_dir, output_dir=args.output_dir).mainloop()
