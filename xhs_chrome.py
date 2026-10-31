"""macOS Chrome bridge: reuse an existing Xiaohongshu login, never sign in."""
import json
import re
import subprocess
import time
from urllib.parse import urlsplit


_CREATE = '''on run argv
    tell application "Google Chrome"
        if (count of windows) is 0 then error "Open your signed-in Chrome window first"
        set browserWindow to front window
        set previousIndex to active tab index of browserWindow
        set targetTab to make new tab at end of tabs of browserWindow with properties {URL:item 1 of argv}
        set targetId to id of targetTab as string
        set active tab index of browserWindow to previousIndex
        return targetId
    end tell
end run'''
_EXECUTE = r'''on run argv
    tell application "Google Chrome"
        repeat with browserWindow in windows
            repeat with browserTab in tabs of browserWindow
                if (id of browserTab as string) is item 1 of argv then
                    if URL of browserTab does not start with "https://www.xiaohongshu.com/" then return "{\"pendingNavigation\":true}"
                    return execute browserTab javascript (item 2 of argv)
                end if
            end repeat
        end repeat
        error "Capture tab was closed"
    end tell
end run'''
_NAVIGATE = '''on run argv
    tell application "Google Chrome"
        repeat with browserWindow in windows
            repeat with browserTab in tabs of browserWindow
                if (id of browserTab as string) is item 1 of argv then
                    execute browserTab javascript "window.__URLHEAT_NAVIGATING__ = true"
                    set URL of browserTab to item 2 of argv
                    return
                end if
            end repeat
        end repeat
        error "Capture tab was closed"
    end tell
end run'''
_CLOSE = '''on run argv
    tell application "Google Chrome"
        repeat with browserWindow in windows
            repeat with browserTab in tabs of browserWindow
                if (id of browserTab as string) is item 1 of argv then
                    close browserTab
                    return
                end if
            end repeat
        end repeat
    end tell
end run'''
_SNAPSHOT = r'''JSON.stringify((() => {
    const requested = NOTE_ID;
    const match = location.pathname.match(/^\/(?:explore|discovery\/item)\/([a-f0-9]{24})\/?$/i);
    const id = requested || (match ? match[1] : '');
    const note = window.__INITIAL_STATE__?.note?.noteDetailMap?.[id]?.note;
    const root = document.querySelector('#noteContainer');
    const toolbar = root?.querySelector('.interact-container');
    const visible = el => Boolean(el && el.getClientRects().length);
    const text = el => el ? (el.innerText || '').trim() : '';
    const read = selector => text(toolbar?.querySelector(selector));
    return {url:location.href,title:document.title,text:text(document.body),
        readyState:document.readyState,documentId:performance.timeOrigin,
        pendingNavigation:Boolean(window.__URLHEAT_NAVIGATING__),
        note:note?.noteId === id ? note : null,
        content:visible(root?.querySelector('.note-content, .note-scroller')),
        errors:Array.from(document.querySelectorAll('.error-wrapper, .error-container, .error-page, .not-found-wrapper')).filter(visible).map(text).join('\n'),
        domMetrics:[read('.like-wrapper .count'),read('.chat-wrapper .count'),read('.collect-wrapper .count')],
        logged:document.querySelector('#global')?.getAttribute('data-logged') === '1'};
})())'''


def _run(script, *arguments):
    try:
        result = subprocess.run(['osascript', '-e', script, '--', *arguments],
                                capture_output=True, text=True, timeout=25)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise RuntimeError('连接原 Chrome 失败，请确认 Chrome 已打开。') from exc
    if result.returncode:
        # Never include returned page/session values or the command in logs.
        error = result.stderr or ''
        code = re.search(r'\((-?\d+)\)\s*$', error)
        suffix = f'（系统错误 {code[1]}）' if code else f'（退出码 {result.returncode}）'
        if code and code[1] == '-1743':
            raise RuntimeError('系统未允许此应用控制 Chrome，请检查自动化权限。' + suffix)
        if 'JavaScript' in error and any(word in error.lower() for word in ('disabled', 'turned off', '禁用', '关闭', '不允许')):
            raise RuntimeError('Chrome 未允许 Apple 事件中的 JavaScript。' + suffix)
        raise RuntimeError('原 Chrome 页面读取失败' + suffix + '；请确认抓取标签页仍打开。')
    return result.stdout.strip()


def _check_url(url):
    parsed = urlsplit(url)
    if parsed.scheme not in ('http', 'https') or parsed.hostname not in (
        'www.xiaohongshu.com', 'xiaohongshu.com', 'xhslink.cn', 'www.xhslink.cn',
        'xhslink.com', 'www.xhslink.com',
    ):
        raise ValueError('只能在小红书抓取标签页中打开小红书链接。')


class OriginalChrome:
    def __init__(self, url, stop_event=None):
        _check_url(url)
        self.tab_id = _run(_CREATE, url)
        self.requested_url = url

    def _navigate(self, url):
        _run(_NAVIGATE, self.tab_id, url)

    def _snapshot(self, note_id):
        script = _SNAPSHOT.replace('NOTE_ID', json.dumps(note_id))
        return json.loads(_run(_EXECUTE, self.tab_id, script))

    def read_page(self, url, timeout, stop_event=None):
        _check_url(url)
        if url != self.requested_url:
            self._navigate(url)
            self.requested_url = url
        match = re.fullmatch(r'/(?:explore|discovery/item)/([a-fA-F0-9]{24})/?', urlsplit(url).path)
        note_id = match[1] if match else ''
        deadline = time.monotonic() + max(timeout, 20.0)
        page = None
        previous = None
        stable_since = time.monotonic()
        content_since = None
        while True:
            if stop_event and stop_event.is_set():
                return dict(url=url, title='', text='')
            try:
                current = self._snapshot(note_id)
                # Navigation can briefly expose the previous document. Never reuse it.
                actual = urlsplit(current.get('url', ''))
                if (actual.hostname == 'www.xiaohongshu.com'
                        and not current.get('pendingNavigation')
                        and current.get('readyState') != 'loading'
                        and (not match or actual.path.rstrip('/').endswith('/' + match[1]) or actual.path in ('/404', '/login', '/website-login/error'))):
                    page = current
                else:
                    page = None
            except RuntimeError as exc:
                page = None
                # Permission failures cannot be fixed by waiting for a redirect.
                if '权限' in str(exc) or '未允许' in str(exc) or time.monotonic() >= deadline:
                    raise
            now = time.monotonic()
            signature = None
            if page:
                info = (page.get('note') or {}).get('interactInfo') or {}
                has_counts = any(info.get(key) not in (None, '') for key in ('likedCount', 'commentCount', 'collectedCount'))
                has_counts = has_counts or any(re.search(r'\d', value) for value in page.get('domMetrics', []))
                status_text = page.get('title', '') + page.get('text', '')
                blocked = tuple(marker for marker in (
                    'IP存在风险', '安全限制', '访问频繁', '网络存在风险', '请完成验证', '验证码'
                ) if marker in status_text)
                content_ready = bool(page.get('note') or page.get('content'))
                terminal_path = actual.path in ('/404', '/login', '/website-login/error')
                signature = (page.get('url'), page.get('documentId'), page.get('readyState'),
                             (page.get('note') or {}).get('noteId'),
                             page.get('content'), page.get('errors'), blocked,
                             json.dumps(info, sort_keys=True), tuple(page.get('domMetrics', [])))
                if signature != previous:
                    stable_since = now
                    content_since = None
                usable = bool(content_ready or page.get('errors') or terminal_path or blocked)
                stable = now - stable_since >= 1.5
                if usable and stable and content_since is None:
                    content_since = now
                terminal = bool(page.get('errors') or terminal_path or not content_ready)
                if usable and stable and (has_counts or terminal or now - content_since >= timeout):
                    return page
            else:
                stable_since = now
                content_since = None
            previous = signature
            if now >= deadline:
                raise RuntimeError('小红书页面跳转或内容加载尚未稳定，本次未读取互动数据。')
            if stop_event:
                stop_event.wait(0.4)
            else:
                time.sleep(0.4)

    def close(self):
        if self.tab_id:
            tab_id, self.tab_id = self.tab_id, None
            _run(_CLOSE, tab_id)
