import json
import unittest
from unittest.mock import Mock, patch

import engine
import xhs_chrome

NOTE = '1234567890abcdef12345678'
URL = 'https://www.xiaohongshu.com/explore/' + NOTE
SECOND = 'https://www.xiaohongshu.com/discovery/item/abcdef1234567890abcdef12'


def page(url=URL, likes=13):
    return dict(url=url, title='正常笔记', logged=True,
                note={'noteId':url.rsplit('/', 1)[-1],
                      'interactInfo':dict(likedCount=likes, commentCount=11, collectedCount=0)})


class ChromeBridgeTests(unittest.TestCase):
    def setUp(self):
        engine.OPT_STOP_EVENT.clear()

    def capture(self, snapshot, timeout=5):
        chrome = xhs_chrome.OriginalChrome.__new__(xhs_chrome.OriginalChrome)
        chrome.tab_id = '123'
        chrome.requested_url = URL
        clock = [0.0]
        def sleep(seconds):
            clock[0] += seconds
        with patch.object(chrome, '_snapshot', side_effect=lambda _: snapshot(clock[0])), \
                patch.object(xhs_chrome.time, 'monotonic', side_effect=lambda: clock[0]), \
                patch.object(xhs_chrome.time, 'sleep', side_effect=sleep):
            result = chrome.read_page(URL, timeout)
        return result, clock[0]

    def test_waits_through_redirect_before_returning_metrics(self):
        def snapshot(now):
            if now < 1.2:
                return page(likes=999)
            if now < 2:
                return {'pendingNavigation': True}
            return dict(page(likes=5), readyState='complete', documentId=2)
        result, elapsed = self.capture(snapshot)
        self.assertEqual(result['note']['interactInfo']['likedCount'], 5)
        self.assertGreaterEqual(elapsed, 3.5)

    def test_timeout_does_not_reuse_page_from_before_navigation(self):
        with self.assertRaisesRegex(RuntimeError, '尚未稳定'):
            self.capture(lambda now: page() if now < 0.4 else {'pendingNavigation': True})

    def test_stable_content_without_metrics_gets_time_to_load_counts(self):
        result, elapsed = self.capture(lambda _: {'url': URL, 'content': True})
        self.assertTrue(result['content'])
        self.assertGreaterEqual(elapsed, 6.5)

    def test_read_errors_report_safe_system_code_without_page_values(self):
        for stderr, expected in (
            ('Not authorized (-1743)', '自动化权限'),
            ('private-page-token (-1728)', '系统错误 -1728'),
        ):
            with self.subTest(stderr=stderr), patch.object(xhs_chrome.subprocess, 'run',
                    return_value=Mock(returncode=1, stderr=stderr)):
                with self.assertRaisesRegex(RuntimeError, expected) as error:
                    xhs_chrome._run('script')
                self.assertNotIn('private-page-token', str(error.exception))

    def test_rejects_unrelated_origin_before_browser_access(self):
        for url in ('https://example.org/', 'https://www.xiaohongshu.com.example.org/', 'file:///tmp/test'):
            with self.subTest(url=url), patch.object(xhs_chrome, '_run') as run:
                with self.assertRaises(ValueError):
                    xhs_chrome.OriginalChrome(url)
                run.assert_not_called()

    def test_navigation_never_returns_previous_note(self):
        chrome = xhs_chrome.OriginalChrome.__new__(xhs_chrome.OriginalChrome)
        chrome.tab_id = '123'
        chrome.requested_url = SECOND
        old = page(SECOND)
        pending = dict(page(), pendingNavigation=True)
        current = page()
        responses = iter(['', json.dumps(pending), json.dumps(old)])
        clock = [0.0]
        def sleep(seconds):
            clock[0] += seconds
        with patch.object(xhs_chrome, '_run', side_effect=lambda *args: next(responses, json.dumps(current))), \
                patch.object(xhs_chrome.time, 'monotonic', side_effect=lambda: clock[0]), \
                patch.object(xhs_chrome.time, 'sleep', side_effect=sleep):
            self.assertEqual(chrome.read_page(URL, 5), current)

    def test_only_original_tab_is_used_without_exporting_a_session(self):
        chrome = Mock(spec=xhs_chrome.OriginalChrome)
        chrome.read_page.side_effect = [page(), page(SECOND, 5)]
        rows = []
        with patch.object(xhs_chrome, 'OriginalChrome', return_value=chrome), patch.object(engine, 'opt_create_driver') as create, patch.object(engine.OPT_STOP_EVENT, 'wait'):
            engine.opt_xhs_original_worker([(1, URL), (2, SECOND)], '1', 'Darwin', engine.OptimizedConfig(), lambda i, row: rows.append((i, row)))
        create.assert_not_called()
        chrome.close.assert_called_once()
        self.assertEqual([row['点赞'] for _, row in rows], ['13', '5'])
        self.assertEqual([row['收藏'] for _, row in rows], ['0', '0'])

    def test_restriction_does_not_launch_a_separate_browser(self):
        chrome = Mock(spec=xhs_chrome.OriginalChrome)
        chrome.read_page.return_value = {'url': URL, 'text': 'IP存在风险'}
        callback = Mock()
        with patch.object(xhs_chrome, 'OriginalChrome', return_value=chrome), patch.object(engine, 'opt_create_driver') as create:
            engine.opt_xhs_original_worker([(1, URL)], '1', 'Darwin', engine.OptimizedConfig(), callback)
        create.assert_not_called()
        self.assertEqual(callback.call_args.args[1]['链接状态'], '访问受限')
        chrome.close.assert_called_once()

    def test_permission_failure_does_not_create_another_login(self):
        chrome = Mock(spec=xhs_chrome.OriginalChrome)
        chrome.read_page.side_effect = RuntimeError('需要页面权限')
        callback = Mock()
        with patch.object(xhs_chrome, 'OriginalChrome', return_value=chrome), patch.object(engine, 'opt_create_driver') as create:
            engine.opt_xhs_original_worker([(1, URL)], '1', 'Darwin', engine.OptimizedConfig(), callback)
        create.assert_not_called()
        chrome.close.assert_called_once()
        self.assertEqual(callback.call_args.args[1]['链接状态'], '处理失败')

    def test_stop_closes_owned_tab_and_leaves_later_items_pending(self):
        chrome = Mock(spec=xhs_chrome.OriginalChrome)
        chrome.read_page.return_value = page()
        rows = []
        def stop(index, row):
            rows.append(index)
            engine.OPT_STOP_EVENT.set()
        try:
            with patch.object(xhs_chrome, 'OriginalChrome', return_value=chrome):
                engine.opt_xhs_original_worker([(1, URL), (2, SECOND)], '1', 'Darwin', engine.OptimizedConfig(), stop)
            self.assertEqual(rows, [1])
            chrome.close.assert_called_once()
        finally:
            engine.OPT_STOP_EVENT.clear()

    def test_headless_driver_closes_before_original_chrome_review_on_both_platforms(self):
        for system, create_name, bridge_name in (
            ('Windows', 'opt_create_driver_with_retry', 'xhs_windows.WindowsChrome'),
            ('Darwin', 'opt_create_driver', 'xhs_chrome.OriginalChrome'),
        ):
            with self.subTest(system=system):
                events = []
                driver = Mock()
                driver.quit.side_effect = lambda: events.append('headless closed')
                chrome = Mock(spec=xhs_chrome.OriginalChrome)
                chrome.read_page.return_value = page()
                def open_review(*args, **kwargs):
                    events.append('review opened')
                    return chrome
                callback = Mock()
                with patch(bridge_name, side_effect=open_review), \
                     patch.object(engine, create_name, return_value=driver) as create, \
                     patch.object(engine, 'opt_process_one', return_value=engine.opt_result_row(URL, status='访问受限')):
                    engine.opt_worker([(1, URL)], 'xiaohongshu', None, '1', system, engine.OptimizedConfig(), callback)
                create.assert_called_once()
                self.assertEqual(events, ['headless closed', 'review opened'])
                self.assertEqual(callback.call_count, 1)
                self.assertEqual(callback.call_args.args[1]['点赞'], '13')
                chrome.close.assert_called_once()

    def test_only_restricted_and_verification_rows_are_reviewed_after_entire_first_pass(self):
        urls = [URL + '?item=' + str(i) for i in range(1, 7)]
        bucket = list(enumerate(urls, 1))
        initial = [
            engine.opt_result_row(urls[0], metrics=('13', '11', '1', '', '')),
            engine.opt_result_row(urls[1]),
            engine.opt_result_row(urls[2], status='已删除'),
            engine.opt_result_row(urls[3], status='访问受限'),
            engine.opt_result_row(urls[4], status='需验证'),
            engine.opt_result_row(urls[5], metrics=('0', '0', '0', '', '')),
        ]
        events = []
        rows = {}
        def first(items, group, driver_path, mode, system, config, callback):
            for (index, url), row in zip(items, initial):
                events.append(('first', index))
                callback(index, row)
            events.append(('first done',))
        def review(items, mode, system, config, callback):
            self.assertEqual(events[-1], ('first done',))
            self.assertEqual([i for i, _ in items], [4, 5])
            for index, url in items:
                callback(index, engine.opt_result_row(url, metrics=('7', '', '', '', '')))
        with patch.object(engine, 'opt_selenium_worker', side_effect=first), \
             patch.object(engine, 'opt_xhs_original_worker', side_effect=review) as original:
            engine.opt_worker(bucket, 'xiaohongshu', None, '1', 'Darwin', engine.OptimizedConfig(), lambda i, row: rows.__setitem__(i, row))
        original.assert_called_once()
        self.assertEqual(set(rows), set(range(1, 7)))
        self.assertEqual(rows[1]['点赞'], '13')
        self.assertEqual(rows[6]['点赞'], '0')
        self.assertEqual(rows[2]['点赞'], '')
        self.assertEqual(rows[2]['链接状态'], '')
        self.assertEqual(rows[3]['链接状态'], '已删除')
        self.assertEqual([rows[i]['点赞'] for i in (4, 5)], ['7'] * 2)

    def test_no_data_deleted_and_zero_results_never_open_original_chrome(self):
        for row in (engine.opt_result_row(URL),
                    engine.opt_result_row(URL, status='已删除'),
                    engine.opt_result_row(URL, metrics=('0', '0', '0', '', ''))):
            for mode in ('0', '1'):
                with self.subTest(row=row, mode=mode):
                    def first(items, group, driver_path, mode, system, config, callback):
                        callback(1, row)
                    callback = Mock()
                    with patch.object(engine, 'opt_selenium_worker', side_effect=first), \
                         patch.object(engine, 'opt_xhs_original_worker') as original:
                        engine.opt_worker([(1, URL)], 'xiaohongshu', None, mode, 'Windows', engine.OptimizedConfig(), callback)
                    original.assert_not_called()
                    callback.assert_called_once_with(1, row)

    def test_review_requires_restriction_or_verification_status(self):
        for status in ('', '正常', '已删除', '处理失败', '不支持', '访问受限', '需验证'):
            with self.subTest(status=status):
                self.assertEqual(engine.opt_xhs_needs_review(engine.opt_result_row(URL, status=status)),
                                 status in ('访问受限', '需验证'))

    def test_stop_before_review_does_not_finalize_provisional_restriction(self):
        def first(items, group, driver_path, mode, system, config, callback):
            callback(1, engine.opt_result_row(URL, status='访问受限'))
            engine.OPT_STOP_EVENT.set()
        callback = Mock()
        try:
            with patch.object(engine, 'opt_selenium_worker', side_effect=first), \
                 patch.object(engine, 'opt_xhs_original_worker') as original:
                engine.opt_worker([(1, URL)], 'xiaohongshu', None, '1', 'Darwin', engine.OptimizedConfig(), callback)
            original.assert_not_called()
            callback.assert_not_called()
        finally:
            engine.OPT_STOP_EVENT.clear()

    def test_failed_review_does_not_finalize_first_pass_restriction(self):
        def first(items, group, driver_path, mode, system, config, callback):
            callback(1, engine.opt_result_row(URL, status='访问受限'))
        def review(items, mode, system, config, callback):
            callback(1, engine.opt_result_row(URL, status='处理失败'))
        callback = Mock()
        with patch.object(engine, 'opt_selenium_worker', side_effect=first), \
             patch.object(engine, 'opt_xhs_original_worker', side_effect=review):
            engine.opt_worker([(1, URL)], 'xiaohongshu', None, '1', 'Windows', engine.OptimizedConfig(), callback)
        callback.assert_called_once()
        self.assertEqual(callback.call_args.args[1]['链接状态'], '处理失败')

    def test_original_chrome_normal_page_without_metrics_is_no_data(self):
        chrome = Mock(spec=xhs_chrome.OriginalChrome)
        chrome.read_page.return_value = {'url': URL, 'content': True}
        callback = Mock()
        with patch.object(xhs_chrome, 'OriginalChrome', return_value=chrome):
            engine.opt_xhs_original_worker([(1, URL)], '1', 'Darwin', engine.OptimizedConfig(), callback)
        self.assertEqual(callback.call_args.args[1]['链接状态'], '')
        self.assertFalse(engine.opt_xhs_needs_review(callback.call_args.args[1]))


if __name__ == '__main__':
    unittest.main()
