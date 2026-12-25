"""Run the classroom account and Paper 2 APIs behind the same-origin HTTPS proxy."""

import argparse
from collections import deque
from contextlib import closing
from functools import partial
from hashlib import sha256
from http.server import ThreadingHTTPServer
from ipaddress import ip_address
import json
import logging
from os import environ
from pathlib import Path
import re
import secrets
import sqlite3
import sys
from threading import BoundedSemaphore, Lock
import time
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import account_preview as preview
import account_daily
import handwriting_preview as handwriting
import paper2_bank
import paper2_preview


GITHUB_PAGES_ORIGIN = 'https://ruiqichu.github.io'
PAPER4_EMBED_PAGE = '/pages/physics-igcse-paper-4-github.html'
PAPER4_AUTH_PAGE = '/pages/physics-igcse-paper-4-github-auth.html'
PAPER4_EMBED_API = '/api/account/paper4-github/'
PAPER4_TICKET_SECONDS = 3600


def paper4_embed_assets():
    def page(title, content):
        return 'text/html; charset=utf-8', f'''<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{title} · 采薇alevel课堂</title>
<link rel="stylesheet" href="/style.css">
<link rel="stylesheet" href="/paper2-bank.css">
<script src="/paper2-bank.js" defer></script>
</head>
<body>{content}</body>
</html>'''.encode('utf-8')

    worksheet = preview.written_template(paper2_bank.PAPER4, sync_progress=False)
    worksheet = worksheet.replace('id="paper2-bank"', 'id="paper2-bank" data-paper4-embed', 1)
    auth = '''<header><a href="/">采薇alevel课堂</a></header>
<main>
<h1>授权 Paper 4 批改</h1>
<button type="button" class="primary-button" id="p4-embed-authorize">授权此 GitHub Pages 答题页</button>
<p id="p4-embed-auth-status" role="status"></p>
</main>'''
    return page('IGCSE Physics Paper 4', f'<main>{worksheet}</main>'), page('教师批改授权', auth)


class ProductionStore(preview.AccountStore):
    def __init__(self, database):
        super().__init__(database)
        with closing(self.connect()) as db:
            db.executescript('''BEGIN IMMEDIATE;
                CREATE TABLE IF NOT EXISTS paper2_progress (
                    account_id TEXT NOT NULL REFERENCES accounts(id), question_id TEXT NOT NULL,
                    completed_at INTEGER NOT NULL, grade_json TEXT, PRIMARY KEY (account_id, question_id));
                CREATE TABLE IF NOT EXISTS grading_usage (
                    day INTEGER NOT NULL, scope TEXT NOT NULL, count INTEGER NOT NULL,
                    PRIMARY KEY (day, scope));
                ''' + account_daily.SCHEMA + '''
                CREATE INDEX IF NOT EXISTS attempts_account_revision ON attempts(account_id,revision);
                CREATE INDEX IF NOT EXISTS attempts_account_date ON attempts(account_id,answered_at);
                COMMIT;''')

    def set_teacher(self, username, password):
        salt = secrets.token_bytes(16)
        digest = preview.password_hash(password, salt)
        with closing(self.connect()) as db, db:
            db.execute('BEGIN IMMEDIATE')
            existing = db.execute('SELECT id, role FROM accounts WHERE username=?', (username,)).fetchone()
            if existing is None:
                db.execute('INSERT INTO accounts VALUES (?, ?, ?, ?, ?)',
                           (str(uuid4()), username, salt, digest, 'teacher'))
            else:
                account_id, role = existing
                if role != 'teacher':
                    raise ValueError('That username belongs to a student account')
                db.execute('UPDATE accounts SET salt=?, password_hash=? WHERE id=?', (salt, digest, account_id))
                db.execute('DELETE FROM sessions WHERE account_id=?', (account_id,))

    def progress(self, account_id, qid=None):
        with closing(self.connect()) as db:
            if qid is None:
                return {'completed': [row[0] for row in db.execute(
                    'SELECT question_id FROM paper2_progress WHERE account_id=?', (account_id,))]}
            row = db.execute('SELECT completed_at, grade_json FROM paper2_progress WHERE account_id=? AND question_id=?',
                             (account_id, qid)).fetchone()
        return {'completed': bool(row), 'result': json.loads(row[1]) if row and row[1] else None}

    def complete(self, account_id, qid, grade=None):
        # The result is generated here by the grader. Do not retain raw images or student transcription.
        if grade:
            grade = {**grade, 'parts': [{k: v for k, v in part.items() if k != 'transcription'} for part in grade['parts']]}
        with closing(self.connect()) as db, db:
            db.execute('''INSERT INTO paper2_progress VALUES (?, ?, ?, ?)
                ON CONFLICT(account_id, question_id) DO UPDATE SET completed_at=excluded.completed_at,
                grade_json=COALESCE(excluded.grade_json,paper2_progress.grade_json)''',
                       (account_id, qid, int(time.time()), json.dumps(grade, ensure_ascii=False) if grade else None))

    def reserve_grade(self, account_id, client):
        day = (int(time.time()) + 8*3600) // 86400
        limits = [('account:'+account_id, 20), ('ip:'+client, 160), ('site', 600)]
        with closing(self.connect()) as db, db:
            db.execute('BEGIN IMMEDIATE')
            db.execute('DELETE FROM grading_usage WHERE day < ?', (day,))
            for scope, limit in limits:
                row = db.execute('SELECT count FROM grading_usage WHERE day=? AND scope=?', (day, scope)).fetchone()
                if row and row[0] >= limit:
                    raise handwriting.GradeError(429, '今日 AI 批改用量已达上限，仍可完成作答并查看评分标准。')
                db.execute('''INSERT INTO grading_usage VALUES (?, ?, 1)
                    ON CONFLICT(day, scope) DO UPDATE SET count=count+1''', (day, scope))


def production_assets(site, pilot, workspace, bank, paper4=None, *, extra_banks=()):
    assets = preview.preview_assets(site, pilot, workspace, bank, paper4=paper4, extra_banks=extra_banks,
                                    standalone_account_ui=True)
    mime, javascript = assets['/app.js']
    script = javascript.decode('utf-8')
    daily = (preview.HERE / 'account_daily.js').read_text(encoding='utf-8')
    edits = {
        'function renderAccuracyRadar(': daily + '\nfunction renderAccuracyRadar(',
        '    mountAccountUi(this);': "    if(this.account?.role==='student'&&this.persistent)this.accountDaily=createAccountDailySync(this);\n    mountAccountUi(this);",
        "      status.textContent='答题记录与错题已同步。';": "      if(this.accountDaily)await this.accountDaily.pull();\n      status.textContent='答题记录与错题已同步。';",
        'async function changeDailyRows(progress,change){': 'async function changeDailyRows(progress,change){\n  if(progress.accountDaily)return progress.accountDaily.change(change);',
        'function dailyToday(){\n  const date=new Date();\n  return [date.getFullYear(),date.getMonth()+1,date.getDate()].map(number=>String(number).padStart(2,\'0\')).join(\'-\');\n}':
            "function dailyToday(){return new Date(Date.now()+8*3600*1000).toISOString().slice(0,10);}",
    }
    for old, new in edits.items():
        if script.count(old) != 1:
            raise ValueError(f'Calendar template differs from published release: {old}')
        script = script.replace(old, new)
    assets['/app.js'] = mime, script.replace('答题和错题可同步到试用账号。', '答题和错题随账号同步。').encode('utf-8')
    path = paper2_preview.PAGE_URL
    content_type, body = assets[path]
    body = body.replace(b'id="paper2-bank"', b'id="paper2-bank" data-account-progress')
    assets[path] = content_type, body.replace(b'<p><a href="/pages/physics-as-paper-2-pilot.html">' + '打开原单题试点'.encode() + b'</a></p>', b'')
    assets.pop('/pages/physics-as-paper-2-pilot.html', None)
    assets.pop(handwriting.PAGE_PATH, None)
    for path in paper2_preview.source_images(pilot, workspace):
        assets.pop(path, None)
    for page in sorted((site / 'pages').glob('*.html')):
        path = '/pages/' + page.name
        if page.name.endswith('_Offline.html') or not preview.PAGE_ASSET.fullmatch(path):
            continue
        if path not in assets:
            assets[path] = ('text/html; charset=utf-8', page.read_bytes())
    if paper4:
        embedded, authorization = paper4_embed_assets()
        assets[PAPER4_AUTH_PAGE] = authorization
    add_account_ui(assets, extra_specs=[bank.spec for bank in extra_banks if bank.spec.page in assets])
    if paper4:
        assets[PAPER4_EMBED_PAGE] = embedded
    return assets


def add_account_ui(assets, extra_specs=()):
    nav = (preview.HERE / 'account_nav.html').read_text(encoding='utf-8').replace(
        'id="classroom-account"', 'id="classroom-account" data-account-shell')
    dialogs = (preview.HERE / 'account_preview.html').read_text(encoding='utf-8')
    for old, new in (
        ('本地账号试用', '课堂账号'), ('注册测试账号', '注册'),
        ('用同一个测试账号在两个浏览器练习，查看答题记录和错题同步。', '登录同一账号即可在其他设备继续练习。'),
        ('每日任务、学习计划和笔记保存在当前浏览器。', '同步作答、错题、每日任务和学习计划。'),
        ('<option value="9702-as">9702 AS 物理</option>', '<option value="9702-as">9702 AS 物理 Paper 1</option>\n'
         '            <option value="9702-as-paper2">9702 AS 物理 Paper 2</option>'),
    ):
        dialogs = dialogs.replace(old, new, 1)
    if paper2_bank.PAPER4.page in assets and b'data-paper-api="/api/paper4/"' in assets[paper2_bank.PAPER4.page][1]:
        dialogs = dialogs.replace('<option value="0625">0625 IGCSE 物理</option>',
                                  '<option value="0625">0625 IGCSE 物理 Paper 2</option>\n'
                                  '            <option value="0625-paper4">0625 IGCSE 物理 Paper 4</option>', 1)
    for spec in extra_specs:
        label = f'9709 数学 · {spec.label}' if spec in paper2_bank.MATHS else f'{spec.subject_code} {spec.label}'
        dialogs = dialogs.replace('</select>',
                                  f'  <option value="{spec.bank_id}">{label}</option>\n          </select>', 1)
    for extension, mime in (('js', 'text/javascript'), ('css', 'text/css')):
        assets['/account-ui.' + extension] = (mime + '; charset=utf-8',
                                             (preview.HERE / ('account_ui.' + extension)).read_bytes())
    revision = {name: sha256(assets[name][1]).hexdigest()[:12]
                for name in ('/account-ui.js', '/account-ui.css', '/app.js')}
    for path, (mime, body) in tuple(assets.items()):
        if not mime.startswith('text/html'):
            continue
        html = body.decode('utf-8')
        header_end = html.find('</header>')
        body_end = html.rfind('</body>')
        if min(header_end, body_end) < 0 or '</head>' not in html:
            raise ValueError(f'Cannot attach the account header to {path}')
        extra = (f'\n<link rel="stylesheet" href="/account-ui.css?v={revision["/account-ui.css"]}">\n'
                 f'<script src="/account-ui.js?v={revision["/account-ui.js"]}" defer></script>\n')
        if 'href="/teacher-preview.css"' not in html:
            extra += '<link rel="stylesheet" href="/teacher-preview.css">\n'
        html = html[:body_end] + dialogs + html[body_end:]
        html = html[:header_end] + nav + html[header_end:]
        html = html.replace('</head>', extra + '</head>', 1)
        if path in ('/', '/index.html'):
            html = re.sub(r'(src="(?:\./)?app\.js)\?v=[^"&]+"',
                          lambda m: f'{m[1]}?v={revision["/app.js"]}"', html, count=1)
        if 'class="topbar classroom-topbar"' in html:
            html = html.replace('class="topbar classroom-topbar"', 'class="topbar classroom-topbar account-topbar"', 1)
        else:
            html = html.replace('<header>', '<header class="account-topbar account-lab-topbar">', 1)
        assets[path] = (mime, html.encode('utf-8'))


class ProductionServer(ThreadingHTTPServer):
    def __init__(self, port, host, site, workspace, store):
        super().__init__(('127.0.0.1', port), ProductionHandler)
        self.host = host
        self.origin = f'https://{host}'
        self.site_link = site
        self.workspace = workspace
        self.store = store
        self.site = None
        self.reload_lock = Lock()
        self.auth_lock = Lock()
        self.auth_attempts = deque()
        self.paper4_tickets = {}
        self.grade_gate = BoundedSemaphore(1)
        self.request_slots = BoundedSemaphore(24)
        self.paper2 = paper2_preview.load_question(workspace)
        self.paper2_bank = paper2_bank.open_bank(workspace)
        self.paper4_bank = paper2_bank.open_bank(workspace, paper2_bank.PAPER4)
        self.extra_banks = tuple(bank for spec in paper2_bank.EXTRA_WRITTEN_BANKS
                                 if (bank := paper2_bank.open_bank(workspace, spec)))
        if not self.paper2 or not self.paper2_bank:
            raise ValueError('The Paper 2 bank and original pilot are required')
        self.written_banks = tuple(bank for bank in (self.paper2_bank, self.paper4_bank, *self.extra_banks) if bank)
        self.written_ids = {
            bank.spec.bank_id: {row[0] for row in bank.query('SELECT question_id FROM bank_questions')}
            for bank in self.written_banks
        }
        self.refresh()

    def refresh(self):
        with self.reload_lock:
            site = self.site_link.resolve(strict=True)
            if site == self.site:
                return
            answer_key = preview.load_answer_key(None, site)
            assets = production_assets(site, self.paper2, self.workspace, self.paper2_bank, self.paper4_bank,
                                       extra_banks=self.extra_banks)
            question_banks = {qid: bank for bank, questions in answer_key.items() for qid in questions}
            self.answer_key = answer_key
            self.question_banks = {**question_banks, **{qid: key for key, ids in self.written_ids.items() for qid in ids}}
            self.assets = assets
            self.site = site

    def get_request(self):
        connection, address = super().get_request()
        connection.settimeout(25)
        return connection, address

    def process_request(self, request, client_address):
        if not self.request_slots.acquire(blocking=False):
            try:
                request.sendall(b'HTTP/1.0 503 Service Unavailable\r\nRetry-After: 2\r\nContent-Length: 0\r\n\r\n')
            except OSError:
                pass
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self.request_slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.request_slots.release()


class ProductionHandler(preview.PreviewHandler):
    cookie_name = '__Host-caiwei_account'
    cookie_scope = 'Path=/; Secure; HttpOnly; SameSite=Strict'

    def local_host(self):
        return self.headers.get_all('Host') == [self.server.host]

    def local_mutation(self):
        return self.local_host() and self.headers.get_all('Origin') == [self.server.origin]

    def end_headers(self):
        path = getattr(self, 'path', '').partition('?')[0]
        if path == PAPER4_EMBED_PAGE:
            self.send_header('Content-Security-Policy', f"frame-ancestors 'self' {GITHUB_PAGES_ORIGIN}")
        elif path == PAPER4_AUTH_PAGE:
            self.send_header('Content-Security-Policy', "frame-ancestors 'none'")
        super().end_headers()

    def client_ip(self):
        try:
            return str(ip_address(self.headers.get('X-Caiwei-Client', '')))
        except ValueError:
            return self.client_address[0]

    def auth_allowed(self):
        client = self.client_ip()
        with self.server.auth_lock:
            now = time.monotonic()
            attempts = self.server.auth_attempts
            while attempts and attempts[0][0] <= now-60:
                attempts.popleft()
            if len(attempts) >= 120 or sum(ip == client for _, ip in attempts) >= 35:
                return False
            attempts.append((now, client))
            return True

    def reply(self, status, payload, cookie=None):
        if 'error' in payload:
            replacements = {'请先登录试用账号。': '请先登录课堂账号。', '请重新登录测试账号。': '请重新登录课堂账号。',
                            '请从本机预览页面提交。': '请在课堂网页内提交。', '本地账号服务暂不可用。': '账号服务暂不可用。'}
            payload = {**payload, 'error': replacements.get(payload['error'], payload['error'])}
        return super().reply(status, payload, cookie)

    def refresh(self):
        try:
            self.server.refresh()
        except (OSError, ValueError, sqlite3.Error):
            logging.exception('New static release could not be loaded')

    def do_GET(self):
        if not self.local_host():
            return self.reply(403, {'error': '请使用正式域名访问。'})
        self.refresh()
        request = urlsplit(self.path)
        if request.path == '/api/account/health':
            return self.reply(200, {'ready': bool(self.server.site), 'release': self.server.site.name,
                                    'paper2': bool(self.server.written_ids[paper2_bank.PAPER2.bank_id]),
                                    'paper4': bool(self.server.written_ids.get(paper2_bank.PAPER4.bank_id)),
                                    'physicsA2Paper4': bool(self.server.written_ids.get(paper2_bank.A2_PHYSICS_PAPER4.bank_id)),
                                    'chemistryPaper4': bool(self.server.written_ids.get(paper2_bank.CHEMISTRY_P4.bank_id)),
                                    'physicsPaper6': bool(self.server.written_ids.get(paper2_bank.PHYSICS_P6.bank_id)),
                                    'chemistryPaper6': bool(self.server.written_ids.get(paper2_bank.CHEMISTRY_P6.bank_id)),
                                    'chemistry9701Paper2': bool(self.server.written_ids.get(paper2_bank.ALEVEL_CHEMISTRY[0].bank_id)),
                                    'chemistry9701Paper4': bool(self.server.written_ids.get(paper2_bank.ALEVEL_CHEMISTRY[1].bank_id)),
                                    **{f'maths{spec.subject_code}Paper{spec.bank_id[-1]}': bool(self.server.written_ids.get(spec.bank_id))
                                       for spec in (*paper2_bank.IGCSE_MATHS, *paper2_bank.FURTHER_MATHS)},
                                    'economicsPaper2': bool(self.server.written_ids.get(paper2_bank.ECONOMICS[0].bank_id)),
                                    'economicsPaper4': bool(self.server.written_ids.get(paper2_bank.ECONOMICS[1].bank_id)),
                                    'economicsIGCSEPaper2': bool(self.server.written_ids.get('0455-paper2')),
                                    'mathsPaper1': bool(self.server.written_ids.get('9709-paper1')),
                                    'mathsPaper3': bool(self.server.written_ids.get('9709-paper3')),
                                    'mathsPaper4': bool(self.server.written_ids.get('9709-paper4')),
                                    'mathsPaper5': bool(self.server.written_ids.get('9709-paper5')),
                                    'grading': bool(handwriting.configured_key()),
                                    'gradingModel': handwriting.MODELSCOPE.model})
        for bank in self.server.written_banks:
            if request.path == bank.spec.api + 'progress':
                return self.written_progress(request.query, bank)
        if request.path == '/api/account/daily':
            return self.daily_progress(request.query)
        return super().do_GET()

    def do_PUT(self):
        if not self.local_mutation():
            return self.reply(403, {'error': '请在课堂网页内提交。'})
        self.refresh()
        return super().do_PUT()

    def do_POST(self):
        if not self.local_mutation():
            return self.reply(403, {'error': '请在课堂网页内提交。'})
        self.refresh()
        request = urlsplit(self.path)
        if self.server.paper4_bank and request.path.startswith(PAPER4_EMBED_API):
            operation = request.path.removeprefix(PAPER4_EMBED_API)
            try:
                if operation == 'authorize':
                    return self.authorize_paper4_embed()
                if operation in ('grade', 'recognize'):
                    account = self.paper4_embed_account()
                    return self.grade_for_account(request.query, self.server.paper4_bank, embedded_account=account,
                                                  recognize_only=operation == 'recognize')
            except preview.RequestError as error:
                if operation in ('grade', 'recognize'):
                    return self.reject_grade(error.status, str(error))
                return self.reply(error.status, {'error': str(error)})
            except sqlite3.Error:
                logging.exception('Paper 4 GitHub authorization failed')
                return self.reply(503, {'error': '教师授权服务暂不可用。'})
        for bank in self.server.written_banks:
            if request.path == bank.spec.api + 'complete':
                return self.written_progress(request.query, bank, complete=True)
            if request.path == bank.spec.api + 'grade':
                return self.grade_for_account(request.query, bank)
            if request.path == bank.spec.api + 'recognize':
                return self.grade_for_account(request.query, bank, recognize_only=True)
        if request.path == '/api/account/daily':
            return self.daily_progress(request.query, write=True)
        if request.path == handwriting.GRADE_PATH:
            return self.reply(404, {'error': '请从 Paper 2 题库提交答案。'})
        return super().do_POST()

    def authorize_paper4_embed(self):
        self.require_role('teacher')
        token = secrets.token_urlsafe(32)
        now = time.monotonic()
        with self.server.auth_lock:
            tickets = self.server.paper4_tickets
            for digest, (_, expires) in tuple(tickets.items()):
                if expires <= now:
                    del tickets[digest]
            if len(tickets) >= 128:
                del tickets[next(iter(tickets))]
            tickets[preview.token_hash(token)] = self.current_token(), now + PAPER4_TICKET_SECONDS
        return self.reply(200, {'token': token})

    def paper4_embed_account(self):
        scheme, _, token = self.headers.get('Authorization', '').partition(' ')
        if scheme != 'Bearer' or not preview.TOKEN.fullmatch(token):
            raise preview.RequestError(401, '请重新授权教师批改。')
        digest = preview.token_hash(token)
        with self.server.auth_lock:
            entry = self.server.paper4_tickets.get(digest)
            if entry and entry[1] <= time.monotonic():
                del self.server.paper4_tickets[digest]
                entry = None
        account = self.server.store.session(entry[0]) if entry else None
        if not account or account['role'] != 'teacher':
            raise preview.RequestError(401, '请重新授权教师批改。')
        return account

    def daily_progress(self, query, *, write=False):
        try:
            account = self.require_role('student')
            if write:
                account_daily.update(self.server.store, account['id'], self.body_json())
                return self.reply(200, {'saved': True})
            position = parse_qs(query).get('cursor', ['0'])[0]
            return self.reply(200, account_daily.pull(self.server.store, account['id'], position))
        except preview.RequestError as error:
            return self.reply(error.status, {'error': str(error)})
        except sqlite3.Error:
            logging.exception('Account calendar unavailable')
            return self.reply(503, {'error': '日历暂时无法同步。'})

    def written_progress(self, query, bank, *, complete=False):
        try:
            account = self.require_role('student')
            qid = parse_qs(query).get('id', [None])[0]
            ids = self.server.written_ids[bank.spec.bank_id]
            if (complete or qid is not None) and qid not in ids:
                raise preview.RequestError(404, '找不到该题。')
            if complete:
                self.server.store.complete(account['id'], qid)
            result = self.server.store.progress(account['id'], qid)
            if qid is None:
                result['completed'] = [key for key in result['completed'] if key in ids]
            return self.reply(200, result)
        except preview.RequestError as error:
            return self.reply(error.status, {'error': str(error)})
        except sqlite3.Error:
            logging.exception('Written practice progress unavailable')
            return self.reply(503, {'error': '进度暂时无法保存或读取。'})

    def reject_grade(self, status, message):
        length = self.headers.get('Content-Length', '')
        if re.fullmatch(r'[0-9]{1,7}', length) and int(length) <= paper2_bank.MAX_REQUEST:
            # Read the pending upload so closing the connection cannot reset the error response.
            self.rfile.read(int(length))
        return self.reply(status, {'error': message})

    def grade_for_account(self, query, bank, *, embedded_account=None, recognize_only=False):
        try:
            account = embedded_account or self.require_role('student', 'teacher')
        except preview.RequestError as error:
            return self.reject_grade(error.status, str(error))
        if not self.server.grade_gate.acquire(blocking=False):
            return self.reject_grade(429, '正在批改另一份答案，请稍后再试。')
        try:
            if account['role'] == 'teacher':
                return paper2_bank.grade_request(self, query, bank=bank, recognize_only=recognize_only)
            save_grade = None if recognize_only else partial(self.server.store.complete, account['id'])
            return paper2_bank.grade_request(self, query, bank=bank,
                before=lambda: self.server.store.reserve_grade(account['id'], self.client_ip()),
                after=save_grade, recognize_only=recognize_only)
        except sqlite3.Error:
            logging.exception('Written practice grading write failed')
            return self.reply(503, {'error': '批改结果暂时无法保存。'})
        finally:
            self.server.grade_gate.release()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--host', default='caiweialevel.cn')
    parser.add_argument('--port', default=18991, type=int)
    parser.add_argument('--site', required=True, type=Path)
    parser.add_argument('--workspace', required=True, type=Path)
    parser.add_argument('--database', required=True, type=Path)
    parser.add_argument('--check', action='store_true')
    teacher = parser.add_mutually_exclusive_group()
    teacher.add_argument('--create-teacher')
    teacher.add_argument('--set-teacher')
    args = parser.parse_args()
    if args.database.resolve().is_relative_to(args.site.resolve()):
        parser.error('The account database needs a separate state directory.')
    store = ProductionStore(args.database.resolve())
    if args.create_teacher:
        user, password = preview.credentials({'username': args.create_teacher, 'password': environ.get('CAIWEI_TEACHER_PASSWORD')},
                                             registering=True, teacher=True)
        store.register(user, password, role='teacher')
        return
    if args.set_teacher:
        user, password = preview.credentials({'username': args.set_teacher, 'password': sys.stdin.readline().rstrip('\r\n')},
                                             registering=True, teacher=True)
        store.set_teacher(user, password)
        if store.authenticate(user, password)['role'] != 'teacher':
            raise ValueError('Teacher login verification failed')
        print('Teacher account verified')
        return
    with ProductionServer(0 if args.check else args.port, args.host, args.site, args.workspace, store) as server:
        print(f'Loaded written banks {[(key, len(ids)) for key, ids in server.written_ids.items()]}; '
              f'listening on 127.0.0.1:{server.server_port}', flush=True)
        if not args.check:
            server.serve_forever()


if __name__ == '__main__':
    main()
