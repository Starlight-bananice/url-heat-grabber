"""One serial helper per app instance. Keep the selected WeChat window across tasks."""
import json
import subprocess
import threading
from contextlib import suppress

from ui_model import platform_name


def client_for(url):
    name = platform_name(url)
    if name == '小红书':
        return '小红书'
    if name in ('微信公众号', '视频号'):
        return '微信'
    return None


class ClientSession:
    def __init__(self, helper):
        self.helper = helper
        self.process = None

    def close(self):
        child, self.process = self.process, None
        if child is None:
            return
        with suppress(BrokenPipeError):
            child.stdin.close()
        try:
            child.wait(timeout=2)
        except subprocess.TimeoutExpired:
            child.kill()
            child.wait()
        child.stdout.close()

    def _request(self, request, stop):
        if self.process is None or self.process.poll() is not None:
            self.close()
            self.process = subprocess.Popen([str(self.helper)], cwd=self.helper.parent.parent,
                                            stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                            text=True, encoding='utf-8')
        child = self.process
        child.stdin.write(json.dumps(request, ensure_ascii=False) + '\n')
        child.stdin.flush()
        finished = threading.Event()

        def watch():
            while not finished.wait(0.15):
                if stop.is_set():
                    with suppress(BrokenPipeError):
                        child.stdin.write('stop\n')
                        child.stdin.flush()
                    if not finished.wait(30):
                        child.kill()
                    return

        watcher = threading.Thread(target=watch, daemon=True)
        watcher.start()
        try:
            for line in child.stdout:
                event = json.loads(line)
                if event.get('done'):
                    return
                yield event
            raise OSError('抓取组件意外退出，请重新开始。')
        finally:
            finished.set()
            watcher.join()

    def collect(self, client, bucket, mode, stop, callback, *, repair=False):
        pending = dict(bucket)
        error = None
        request = dict(client=client, metrics=mode == '1', repair=repair and client == '小红书',
                       items=[dict(index=index, url=url) for index, url in bucket])
        try:
            for event in self._request(request, stop):
                if 'error' in event:
                    error = event['error']
                elif 'message' in event:
                    print(f"{client} · {event['message']}")
                else:
                    index = event['index']
                    url = pending.pop(index)
                    callback(index, dict(event['row'], 链接=url, 抓取方式=client))
        except (OSError, ValueError, KeyError) as exc:
            self.close()
            error = f'{client}组件调用失败：{exc}'
        if stop.is_set():
            return
        if pending or error:
            error = error or f'{client}未返回全部结果，请检查客户端后重试。'
            print(f'{client} · {error}')
            for index, url in pending.items():
                callback(index, {'链接': url, '抓取方式': client, '链接状态': '处理失败', '说明': error})
            return error
