import json
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from openpyxl import load_workbook

import engine
from native_clients import ClientSession
from ui_model import parse_links, platform_name


@unittest.skipUnless(sys.platform == 'darwin', 'macOS client helper')
class IntegratedTests(unittest.TestCase):
    def setUp(self):
        root = TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.root = Path(root.name)
        self.enterContext(patch.object(engine, 'OPT_BASE_DIR', self.root))
        engine.OPT_STOP_EVENT.clear()
        self.addCleanup(engine.OPT_STOP_EVENT.clear)
        self.helper = self.root / 'MacOS' / 'HeatClients'
        self.helper.parent.mkdir()
        self.helper.write_text(f'#!{sys.executable}\n' + """
import json, sys
for line in sys.stdin:
    if line.strip() == "stop":
        continue
    job = json.loads(line)
    with open("calls", "a") as log:
        print(line.strip(), file=log)
    for item in job["items"]:
        if "denied" in item["url"]:
            print(json.dumps({"error": "取消微信窗口设置"}))
            break
        row = {"链接状态": "正常"}
        if job['repair']:
            row['分享链接'] = 'https://xhslink.cn/a/repaired-' + str(item['index'])
            row['展开链接'] = 'https://www.xiaohongshu.com/explore/' + 'a' * 24
            row['分享文案'] = '=plain text'
        if 'deleted' in item['url']:
            row = {'链接状态': '已删除'}
        if 'invalid' in item['url']:
            row = {'链接状态': '已失效'}
        if job["metrics"]:
            row["点赞"] = "0"
            if job["client"] == "微信":
                row["推荐"] = "3"
            else:
                row["作者"] = "=name"
        print(json.dumps({"index": item["index"], "row": row}))
    print('{"done":true}', flush=True)
""")
        self.helper.chmod(0o700)
        self.session = ClientSession(self.helper)
        self.addCleanup(self.session.close)
        self.web = 'https://weibo.com/1/1'
        self.wx = 'https://mp.weixin.qq.com/s/article'
        self.xhs = 'https://xhslink.cn/a/abc'
        self.video = 'https://weixin.qq.com/sph/video'

    def capture(self, urls, mode='1', resume=False, stop_at=None, repair=False, scope=None):
        (self.root / 'settings.txt').write_text('mode:' + mode)
        (self.root / 'urls.txt').write_text('\n'.join(urls))
        rows = {}
        def event(kind, data):
            if kind == 'result':
                rows[data['index']] = data['row']
                if data['index'] == stop_at:
                    engine.OPT_STOP_EVENT.set()
        def browser(bucket, group, driver, mode, system, config, callback):
            for i, url in bucket:
                self.assertIn(group, ('other', 'douyin'))
                callback(i, engine.opt_result_row(url, metrics=('9', '', '', '', '')))
        with patch('engine.opt_worker', browser), patch('engine.concurrent.futures.ThreadPoolExecutor',
                                                        side_effect=AssertionError('must be serial')):
            code = engine.opt_main(['--output', 'out.xlsx'] + (['--resume'] if resume else []),
                                   on_event=event, client_session=self.session, repair=repair, scope=scope)
        return code, rows

    def test_mixed_order_and_export(self):
        urls = [self.wx, self.web, self.xhs, self.video, 'https://www.douyin.com/video/123', self.video, self.xhs + '2', self.wx + '2']
        code, rows = self.capture(urls)
        self.assertEqual(code, 0)
        self.assertEqual([rows[i]['链接'] for i in sorted(rows)], urls)
        self.assertEqual(list(rows), [1, 4, 6, 8, 3, 7, 5, 2])
        calls = [json.loads(line) for line in (self.root / 'calls').read_text().splitlines()]
        self.assertEqual([job['client'] for job in calls], ['微信', '小红书'])
        self.assertEqual([row['index'] for job in calls for row in job['items']], [1, 4, 8, 3, 7])
        book = load_workbook(self.root / 'out.xlsx')
        self.addCleanup(book.close)
        sheet = book.active
        self.assertEqual([cell.value for cell in sheet['B'][1:]], urls)
        self.assertEqual(sheet['D2'].value, '0')
        self.assertEqual(sheet['I5'].value, '3')
        self.assertEqual(sheet['J4'].data_type, 's')
        self.assertEqual(sheet['K3'].value, '无头浏览器')
        self.assertEqual(sheet['I7'].value, '3')

    def test_failed_client_does_not_block_other_routes_and_can_resume(self):
        urls = [self.wx + 'denied', self.web, self.video, self.xhs]
        code, rows = self.capture(urls)
        self.assertEqual(code, 1)
        self.assertEqual(list(rows), [1, 3, 4, 2])
        self.assertEqual(rows[3]['说明'], '取消微信窗口设置')
        self.assertEqual(rows[4]['抓取方式'], '小红书')
        self.assertEqual(len((self.root / 'calls').read_text().splitlines()), 2)
        self.assertEqual(list(self.capture(urls, resume=True)[1]), [1, 3])

    def test_repair_duplicates_and_skipped_rows_stay_in_place(self):
        urls = [self.web, self.xhs, self.xhs + 'deleted', self.xhs, self.video, self.xhs + 'invalid']
        code, rows = self.capture(urls, mode='0', repair=True, scope='小红书')
        self.assertEqual(code, 0)
        self.assertEqual([rows[i]['链接状态'] for i in range(1, 7)],
                         ['非本平台', '正常', '已删除', '正常', '非本平台', '已失效'])
        jobs = [json.loads(line) for line in (self.root / 'calls').read_text().splitlines()]
        self.assertEqual(len(jobs), 1)
        self.assertEqual([i['index'] for i in jobs[0]['items']], [2, 3, 4, 6])
        self.assertTrue(jobs[0]['repair'])
        self.assertFalse(jobs[0]['metrics'])
        book = load_workbook(self.root / 'out.xlsx')
        self.addCleanup(book.close)
        sheet = book.active
        self.assertEqual([c.value for c in sheet['B'][1:]], urls)
        self.assertEqual([c.value for c in sheet['M'][1:]], [None, 'https://xhslink.cn/a/repaired-2',
                         None, 'https://xhslink.cn/a/repaired-4', None, None])
        self.assertEqual(sheet['M3'].hyperlink.target, rows[2]['分享链接'])
        self.assertEqual(sheet['O3'].data_type, 's')
        self.assertEqual(self.capture(urls, mode='0', repair=True, scope='小红书', resume=True)[1], {})
        self.assertEqual(self.capture(urls, mode='0', scope='微信', resume=True)[1][5]['抓取方式'], '微信')

    def test_window_session_survives_another_batch_and_can_be_reset(self):
        self.assertEqual(self.capture([self.wx])[0], 0)
        helper = self.session.process
        self.assertEqual(self.capture([self.video])[0], 0)
        self.assertIs(self.session.process, helper)
        self.session.close()
        self.assertIsNotNone(helper.poll())
        self.assertEqual(self.capture([self.wx])[0], 0)
        self.assertIsNot(self.session.process, helper)

    def test_status_only_and_stop_before_next_client(self):
        code, rows = self.capture([self.xhs, self.web, self.wx], mode='0', stop_at=3)
        self.assertEqual((code, list(rows)), (1, [3]))
        self.assertEqual(rows[3]['点赞'], '')
        self.assertEqual(len((self.root / 'calls').read_text().splitlines()), 1)

    def test_exact_domains_and_mixed_share_text(self):
        self.assertEqual(platform_name('https://channels.weixin.qq.com/platform/post/123'), '视频号')
        self.assertEqual(platform_name('https://weixin.qq.com/sph/'), '不支持')
        self.assertEqual(platform_name('https://weixin.qq.com.example.com/sph/abc'), '不支持')
        self.assertEqual(parse_links(self.xhs + '，' + self.wx).links, [self.xhs, self.wx])
