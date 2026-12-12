"""Loopback-only account and answer-sync preview for the existing release."""

import argparse
from collections import deque
from contextlib import closing
import hashlib
import hmac
from http.cookies import CookieError, SimpleCookie
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import json
import logging
from pathlib import Path
import re
import secrets
import sqlite3
from threading import BoundedSemaphore, Lock
import time
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import handwriting_preview
import paper2_bank
import paper2_preview


HERE = Path(__file__).resolve().parent
PAGES = HERE.parent
WORKSPACE_SERVICE = HERE.name == 'services'
CHAPTER_ASSET = re.compile(r'/data/[a-z0-9-]+/[A-Za-z0-9]+(?:\.[A-Za-z0-9]+)+\.json')
PAGE_ASSET = re.compile(r'/pages/[A-Za-z0-9_-]+\.(?:html|zip)')
BANKS = {('0625', '2'): '0625', ('9702', '1'): '9702-as', ('0620', '2'): '0620',
         ('9701', '1'): '9701-as', ('0455', '1'): '0455', ('9708', '1'): '9708-as', ('9708', '3'): '9708-a2'}
API = '/api/account/'
COOKIE = 'caiwei_account_preview'
SESSION_SECONDS = 7 * 24 * 60 * 60
STUDENT_ACCOUNTS_PAGE_SIZE = 25
USERNAME = re.compile(r'[a-z0-9][a-z0-9_-]{2,31}')
TEACHER_USERNAME = re.compile(r'[\u3400-\u9fff]{3,32}')
TOKEN = re.compile(r'[A-Za-z0-9_-]{43}')
EVENT_ID = re.compile(r'[a-f0-9]{8}-[a-f0-9]{4}-4[a-f0-9]{3}-[89ab][a-f0-9]{3}-[a-f0-9]{12}')
PASSWORD_SLOTS = BoundedSemaphore(2)
ACCOUNT_ROLE = "role TEXT NOT NULL DEFAULT 'student' CHECK (role IN ('student', 'teacher'))"
RATINGS_SCHEMA = """CREATE TABLE IF NOT EXISTS account_ratings (
    account_id TEXT NOT NULL REFERENCES accounts(id), bank TEXT NOT NULL,
    question_id TEXT NOT NULL, score INTEGER NOT NULL CHECK (score BETWEEN 1 AND 5),
    PRIMARY KEY (account_id, bank, question_id)
)"""


class RequestError(ValueError):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


def load_answer_key(database, site):
    catalogue = (site / 'questions.js').read_text(encoding='utf-8').strip()
    if not catalogue.startswith('const webCatalogue = ') or not catalogue.endswith(';'):
        raise ValueError('Unrecognized question catalogue')
    release = json.loads(catalogue.removeprefix('const webCatalogue = ').removesuffix(';'))
    banks = release['banks']
    if set(banks) != set(BANKS.values()):
        raise ValueError('Unrecognized question banks')
    expected = {bank: {row['question_id'] for row in data['questions']} for bank, data in banks.items()}
    answers = {bank: {} for bank in BANKS.values()}
    if database is None:
        for bank, data in banks.items():
            for code, file in data['chapter_files'].items():
                if file != f'data/{bank}/{code}.json' or not CHAPTER_ASSET.fullmatch('/' + file):
                    raise ValueError(f'Invalid published chapter path: {file}')
                chapter_path = (site / file).resolve()
                if not chapter_path.is_relative_to(site):
                    raise ValueError(f'Chapter outside the release: {file}')
                chapter = json.loads(chapter_path.read_text(encoding='utf-8'))
                if (chapter['bank'], chapter['code'], chapter['revision']) != (bank, code, release['revision']):
                    raise ValueError(f'Chapter differs from the published catalogue: {file}')
                for qid, row in chapter['questions'].items():
                    answer = row['correct_option']
                    if row['question_id'] != qid or qid in answers[bank] or answer not in ('A', 'B', 'C', 'D'):
                        raise ValueError(f'Invalid published answer for {qid}')
                    answers[bank][qid] = answer
    else:
        read_sqlite_answers(database, expected, answers)
    if {bank: set(rows) for bank, rows in answers.items()} != expected:
        raise ValueError('The read-only answer key differs from the published catalogue')
    return answers


def read_sqlite_answers(database, expected, answers):
    with closing(sqlite3.connect(database.resolve().as_uri() + '?mode=ro', uri=True)) as connection:
        rows = connection.execute("""SELECT q.question_id, p.qualification_id, substr(p.component_code, 1, 1), a.correct_option
            FROM questions q JOIN papers p USING(paper_id) JOIN answers a USING(question_id)
            WHERE q.inclusion_status='INCLUDED' AND a.answer_type='OFFICIAL_MS_REFERENCE'""")
        for qid, qualification, paper, answer in rows:
            bank = BANKS.get((qualification, paper))
            if bank in expected and qid in expected[bank]:
                if answer not in ('A', 'B', 'C', 'D') or qid in answers[bank]:
                    raise ValueError(f'Invalid official answer for {qid}')
                answers[bank][qid] = answer


def credentials(payload, *, registering=False, teacher=False):
    user = payload.get('username')
    password = payload.get('password')
    user = user.strip().lower() if isinstance(user, str) else ''
    valid_name = USERNAME.fullmatch(user) or ((teacher or not registering) and TEACHER_USERNAME.fullmatch(user))
    if not valid_name or not isinstance(password, str) or not 12 <= len(password) <= 128:
        if registering:
            raise RequestError(400, '用户名须为 3–32 位字母、数字、下划线或连字符，密码须为 12–128 个字符。')
        raise RequestError(401, '用户名或密码不正确。')
    return user, password


def password_hash(password, salt):
    with PASSWORD_SLOTS:
        return hashlib.scrypt(password.encode('utf-8'), salt=salt, n=2**16, r=8, p=2, maxmem=96*1024*1024)


def token_hash(token):
    return hashlib.sha256(token.encode('ascii')).digest()


def summarize_attempts(rows):
    records = {}
    for qid, option, correct, remove_correct in rows:
        record = records.setdefault(qid, {'id': qid, 'attempts': 0, 'correct': 0, 'firstCorrect': bool(correct),
                                         'inWrongBook': False, 'repeatAttempts': 0, 'repeatCorrect': 0})
        if record['attempts']:
            record['repeatAttempts'] += 1
            record['repeatCorrect'] += correct
        record['attempts'] += 1
        record['correct'] += correct
        record['lastOption'] = option
        record['lastCorrect'] = bool(correct)
        record['inWrongBook'] = not correct or (record['inWrongBook'] and not remove_correct)
    return list(records.values())


class AccountStore:
    def __init__(self, database):
        self.database = database
        database.parent.mkdir(parents=True, exist_ok=True)
        with closing(self.connect()) as connection:
            version = connection.execute('PRAGMA user_version').fetchone()[0]
            if version == 0:
                connection.executescript(f"""
                    PRAGMA journal_mode=WAL;
                    BEGIN IMMEDIATE;
                    CREATE TABLE IF NOT EXISTS accounts (
                        id TEXT PRIMARY KEY, username TEXT UNIQUE NOT NULL, salt BLOB NOT NULL, password_hash BLOB NOT NULL,
                        {ACCOUNT_ROLE}
                    );
                    CREATE TABLE IF NOT EXISTS sessions (
                        token_hash BLOB PRIMARY KEY, account_id TEXT NOT NULL REFERENCES accounts(id), expires_at INTEGER NOT NULL
                    );
                    CREATE TABLE IF NOT EXISTS attempts (
                        revision INTEGER PRIMARY KEY, account_id TEXT NOT NULL REFERENCES accounts(id),
                        event_id TEXT NOT NULL, bank TEXT NOT NULL, question_id TEXT NOT NULL,
                        answer TEXT NOT NULL, correct INTEGER NOT NULL CHECK (correct IN (0, 1)),
                        remove_correct INTEGER NOT NULL CHECK (remove_correct IN (0, 1)),
                        answered_at INTEGER NOT NULL, UNIQUE(account_id, event_id)
                    );
                    CREATE INDEX IF NOT EXISTS attempts_bank_revision ON attempts(account_id, bank, revision);
                    CREATE INDEX IF NOT EXISTS attempts_question_date ON attempts(account_id, bank, question_id, answered_at, event_id);
                    {RATINGS_SCHEMA};
                    PRAGMA user_version=2;
                    COMMIT;
                """)
            elif version == 1:
                with connection:
                    connection.execute('BEGIN IMMEDIATE')
                    if connection.execute('PRAGMA user_version').fetchone()[0] == 1:
                        connection.execute(f'ALTER TABLE accounts ADD COLUMN {ACCOUNT_ROLE}')
                        connection.execute(RATINGS_SCHEMA)
                        connection.execute('PRAGMA user_version=2')
            elif version != 2:
                raise ValueError('Unsupported account database version')

    def connect(self):
        connection = sqlite3.connect(self.database, timeout=5)
        connection.execute('PRAGMA foreign_keys=ON')
        return connection

    def register(self, username, password, *, role='student'):
        account = {'id': str(uuid4()), 'username': username, 'role': role}
        salt = secrets.token_bytes(16)
        digest = password_hash(password, salt)
        with closing(self.connect()) as connection, connection:
            try:
                connection.execute('INSERT INTO accounts(id,username,salt,password_hash,role) VALUES (?, ?, ?, ?, ?)',
                                   (account['id'], username, salt, digest, role))
            except sqlite3.IntegrityError:
                raise RequestError(409, '这个用户名已被使用。') from None
        return account

    def authenticate(self, username, password):
        with closing(self.connect()) as connection:
            row = connection.execute('SELECT id, salt, password_hash, role FROM accounts WHERE username=?', (username,)).fetchone()
        salt, digest = (row[1], row[2]) if row else (bytes(16), bytes(64))
        if not hmac.compare_digest(password_hash(password, salt), digest) or not row:
            raise RequestError(401, '用户名或密码不正确。')
        return {'id': row[0], 'username': username, 'role': row[3]}

    def new_session(self, account_id, previous_token):
        token = secrets.token_urlsafe(32)
        now = int(time.time())
        with closing(self.connect()) as connection, connection:
            connection.execute('DELETE FROM sessions WHERE expires_at<=? OR token_hash=?', (now, token_hash(previous_token)))
            connection.execute('INSERT INTO sessions VALUES (?, ?, ?)', (token_hash(token), account_id, now + SESSION_SECONDS))
        return token

    def session(self, token):
        if not token:
            return None
        with closing(self.connect()) as connection:
            row = connection.execute("""SELECT a.id, a.username, a.role FROM sessions s JOIN accounts a ON a.id=s.account_id
                WHERE s.token_hash=? AND s.expires_at>?""", (token_hash(token), int(time.time()))).fetchone()
        return {'id': row[0], 'username': row[1], 'role': row[2]} if row else None

    def logout(self, token):
        with closing(self.connect()) as connection, connection:
            connection.execute('DELETE FROM sessions WHERE token_hash=?', (token_hash(token),))

    def rating(self, account_id, bank, question_id, score=None):
        with closing(self.connect()) as connection, connection:
            if score is not None:
                connection.execute("""INSERT INTO account_ratings VALUES (?, ?, ?, ?)
                    ON CONFLICT(account_id,bank,question_id) DO UPDATE SET score=excluded.score""",
                    (account_id, bank, question_id, score))
            count, average, mine = connection.execute("""SELECT COUNT(*), AVG(score), MAX(CASE WHEN account_id=? THEN score END)
                FROM account_ratings WHERE bank=? AND question_id=?""", (account_id, bank, question_id)).fetchone()
        return {'count': count, 'average': average, 'myScore': mine}

    def teacher_rankings(self, bank):
        with closing(self.connect()) as connection, connection:
            connection.execute('BEGIN')
            mistakes = connection.execute("""WITH first_answers AS (
                SELECT t.bank, t.question_id, t.correct, ROW_NUMBER() OVER (
                    PARTITION BY t.account_id,t.bank,t.question_id ORDER BY t.answered_at,t.event_id
                ) AS position FROM attempts t JOIN accounts a ON a.id=t.account_id
                WHERE a.role='student' AND (? IS NULL OR t.bank=?)
            ) SELECT bank,question_id,COUNT(*) AS students,SUM(1-correct) AS wrong
            FROM first_answers WHERE position=1 GROUP BY bank,question_id
            HAVING wrong>0 ORDER BY wrong*1.0/students DESC,students DESC,question_id LIMIT 50""", (bank, bank)).fetchall()
            difficulty = connection.execute("""SELECT r.bank,r.question_id,COUNT(*) AS votes,AVG(r.score) AS average
                FROM account_ratings r JOIN accounts a ON a.id=r.account_id WHERE a.role='student' AND (? IS NULL OR r.bank=?)
                GROUP BY r.bank,r.question_id ORDER BY average DESC,votes DESC,r.question_id LIMIT 50""", (bank, bank)).fetchall()
        return {
            'mistakes': [{'bank': b, 'questionId': q, 'students': n, 'wrong': w} for b, q, n, w in mistakes],
            'difficulty': [{'bank': b, 'questionId': q, 'votes': n, 'average': s} for b, q, n, s in difficulty],
        }

    def student_accounts(self, offset):
        per_page = STUDENT_ACCOUNTS_PAGE_SIZE
        with closing(self.connect()) as connection, connection:
            connection.execute('BEGIN')
            total = connection.execute("SELECT COUNT(*) FROM accounts WHERE role='student'").fetchone()[0]
            offset = min(offset, max(0, (total - 1) // per_page * per_page))
            rows = connection.execute("""SELECT username FROM accounts WHERE role='student'
                ORDER BY username LIMIT ? OFFSET ?""", (per_page, offset)).fetchall()
        return {'total': total, 'offset': offset, 'pageSize': per_page, 'usernames': [row[0] for row in rows]}

    def sync(self, account_id, bank, cursor, events):
        with closing(self.connect()) as connection, connection:
            connection.execute('BEGIN IMMEDIATE' if events else 'BEGIN')
            for event in events:
                written = connection.execute("""INSERT INTO attempts
                    (account_id,event_id,bank,question_id,answer,correct,remove_correct,answered_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT(account_id,event_id) DO NOTHING""",
                    (account_id, event[0], bank, *event[1:])).rowcount
                if not written:
                    previous = connection.execute("""SELECT bank,question_id,answer,correct,remove_correct,answered_at
                        FROM attempts WHERE account_id=? AND event_id=?""", (account_id, event[0])).fetchone()
                    if previous != (bank, *event[1:]):
                        raise RequestError(409, '同一作答编号对应不同内容，请重新打开试用页面。')
            latest = connection.execute('SELECT COALESCE(MAX(revision),0) FROM attempts WHERE account_id=? AND bank=?',
                                        (account_id, bank)).fetchone()[0]
            sent_questions = sorted({event[1] for event in events})
            placeholders = ','.join('?' for _ in sent_questions)
            rows = connection.execute(f"""SELECT question_id,answer,correct,remove_correct FROM attempts
                WHERE account_id=? AND bank=? AND (question_id IN (
                    SELECT question_id FROM attempts WHERE account_id=? AND bank=? AND revision>?
                ){f' OR question_id IN ({placeholders})' if sent_questions else ''})
                ORDER BY question_id,answered_at,event_id""",
                (account_id, bank, account_id, bank, cursor if cursor <= latest else 0, *sent_questions))
            return {'cursor': latest, 'records': summarize_attempts(rows), 'accepted': [event[0] for event in events]}


def validate_sync(payload, answer_key):
    bank = payload.get('bank')
    cursor = payload.get('cursor')
    incoming = payload.get('attempts')
    if not isinstance(bank, str) or bank not in answer_key or type(cursor) is not int or not 0 <= cursor < 2**63:
        raise RequestError(400, '无效的题库或同步位置。')
    if not isinstance(incoming, list) or len(incoming) > 50:
        raise RequestError(400, '每批最多同步 50 条作答。')
    rows = []
    for item in incoming:
        if not isinstance(item, dict):
            raise RequestError(400, '作答格式无效。')
        event, qid = item.get('id'), item.get('questionId')
        option, remove, at = item.get('option'), item.get('removeCorrect'), item.get('at')
        if (not isinstance(event, str) or not EVENT_ID.fullmatch(event) or not isinstance(qid, str)
                or qid not in answer_key[bank] or option not in ('A', 'B', 'C', 'D')
                or type(remove) is not bool or type(at) is not int or not 0 < at <= int(time.time()*1000)+300_000):
            raise RequestError(400, '作答编号、题库、选项或时间无效。')
        rows.append((event, qid, option, int(option == answer_key[bank][qid]), int(remove), at))
    return bank, cursor, rows


def written_template(spec, *, sync_progress):
    template = (HERE / 'paper2_bank.html').read_text('utf-8')
    controls = ' data-account-progress' if sync_progress else ''
    template = template.replace('id="paper2-bank"', f'id="paper2-bank"{controls} data-paper-api="{spec.api}" '
                                f'data-subject-code="{spec.subject_code}" data-review-api="{spec.review_api}"', 1)
    template = template.replace(paper2_bank.PAPER2.label, spec.label)
    template = '\n'.join(line for line in template.splitlines() if 'physics-as-paper-2-pilot.html' not in line)
    if spec.introduction:
        template = f'<p class="subject-availability">{spec.introduction}</p>\n' + template
    return template


def chemistry_preview_navigation(html, *, active=False):
    chemistry_menu = re.compile(r'(?P<indent>^[ \t]*)<a href="(?:\./|\.\./)\?bank=0620" '
                                r'data-site-bank="0620"[^>]*>IGCSE</a>', re.MULTILINE)
    current = ' aria-current="page"' if active else ''
    page = paper2_bank.CHEMISTRY_P4.page
    return chemistry_menu.sub(lambda match: match[0] + '\n' + match['indent'] +
                              f'<a href="{page}"{current}>IGCSE Paper 4</a>', html, count=1)


def add_written_page(assets, site, spec, *, sync_progress):
    page_path = site / spec.page.lstrip('/')
    local_chemistry = spec == paper2_bank.CHEMISTRY_P4 and not sync_progress and not page_path.is_file()
    if local_chemistry:
        page_path = site / paper2_bank.A2_PHYSICS_PAPER4.page.lstrip('/')
    if not page_path.is_file():
        return
    page = page_path.read_text('utf-8')
    marker = re.compile(rf'<p class="subject-availability" id="{page_path.stem}-availability">[^\n]*?</p>')
    if len(marker.findall(page)) != 1:
        raise ValueError(f'The published site lacks the practice placeholder for {spec.label}.')
    template = written_template(spec, sync_progress=sync_progress)
    page = marker.sub(lambda _: template, page, count=1)
    if local_chemistry:
        page = page.replace(paper2_bank.A2_PHYSICS_PAPER4.label, spec.label).replace(' aria-current="page"', '')
        page = chemistry_preview_navigation(page, active=True)
    page = page.replace('</head>', '  <link rel="stylesheet" href="/paper2-bank.css">\n'
                        '  <script src="/paper2-bank.js" defer></script>\n</head>', 1)
    assets[spec.page] = 'text/html; charset=utf-8', page.encode('utf-8')
    assets['/paper2-bank.css'] = 'text/css; charset=utf-8', (HERE / 'paper2_bank.css').read_bytes()
    assets['/paper2-bank.js'] = 'text/javascript; charset=utf-8', (HERE / 'paper2_bank.js').read_bytes()


def preview_assets(site, paper2=None, paper2_workspace=None, bank=None, *, paper4=None, extra_banks=(), standalone_account_ui=False):
    def replace_once(source, before, after):
        if source.count(before) != 1:
            raise ValueError(f'The account preview template differs from the release: {before}')
        return source.replace(before, after)

    app = (site / 'app.js').read_text(encoding='utf-8')
    controller = (HERE / 'account_preview.js').read_text(encoding='utf-8')
    if not standalone_account_ui:
        controller = (HERE / 'account_ui.js').read_text(encoding='utf-8') + '\n' + controller
    app = replace_once(app, 'function renderAccuracyRadar(', controller + '\n\nfunction renderAccuracyRadar(')
    app = replace_once(app, 'new PracticeProgress(progressChanged,pageBank)', 'new AccountPreviewProgress(progressChanged,pageBank)')
    app = replace_once(app, "const storageNote=progress.persistent?'进度保存在当前浏览器。'",
                       "const storageNote=progress.account?'答题和错题可同步到试用账号。':progress.persistent?'进度保存在当前浏览器。'")
    app = replace_once(app, "ratingEndpoint:configuredRatingEndpoint||(useLocalRatingDemo?null:'/api/ratings'),",
                       "ratingEndpoint:()=>progress.account?.role==='student'?'/api/account/ratings':null,")
    app = replace_once(app, 'state.selected=progress.lastId;', """const linkedQuestion=new URLSearchParams(location.search).get('question');
    state.selected=catalogue.items.some(row=>row.question_id===linkedQuestion)?linkedQuestion:progress.lastId;""")
    html = (site / 'index.html').read_text(encoding='utf-8')
    controls = ((HERE / 'account_nav.html').read_text(encoding='utf-8')
                + (HERE / 'account_preview.html').read_text(encoding='utf-8'))
    controls = controls.replace('登录 / 注册', '账号试用', 1)
    assets = {}
    if paper2:
        controls = replace_once(
            controls, '      <p id="account-sync-status"',
            '      <button id="handwriting-open" class="secondary-button" type="button" '
            'aria-haspopup="dialog">AS Physics Paper 2</button>\n      <p id="account-sync-status"')
        dialog = (HERE / 'handwriting_preview.html').read_text(encoding='utf-8')
        dialog = dialog.replace('{{grading_provider}}', handwriting_preview.MODELSCOPE.name)
        paper_dialog = paper2_preview.render_dialog(dialog, paper2)
        script = f'  <script src="{handwriting_preview.PAGE_PATH}" defer></script>\n'
        if bank:
            controls = replace_once(controls,
                                    '<button id="handwriting-open" class="secondary-button" type="button" aria-haspopup="dialog">AS Physics Paper 2</button>',
                                    f'<a class="secondary-button" href="{paper2_preview.PAGE_URL}">AS Physics Paper 2</a>')
            controls = replace_once(controls, '<option value="9702-as">9702 AS 物理</option>',
                                    '<option value="9702-as">9702 AS 物理 Paper 1</option>\n'
                                    '            <option value="9702-as-paper2">9702 AS 物理 Paper 2</option>')
        else:
            controls += paper_dialog
            html = replace_once(html, 'img-src data:;', "img-src 'self' data:;")
            html = replace_once(html, '</head>', script + '</head>')
        assets[handwriting_preview.PAGE_PATH] = (
            'text/javascript; charset=utf-8', (HERE / 'handwriting_preview.js').read_bytes())
        assets.update(paper2_preview.source_images(paper2, paper2_workspace))
        paper_page = site / paper2_preview.PAGE_URL.lstrip('/')
        if paper_page.is_file():
            paper_html = paper_page.read_text(encoding='utf-8')
            opened_dialog = replace_once(paper_dialog, '<dialog id="handwriting-dialog"',
                                         '<dialog id="handwriting-dialog" data-open-on-load')
            paper_html = replace_once(
                paper_html,
                '<p class="subject-availability" id="physics-as-paper-2-availability">问答题题库目前可在本地试用版练习。</p>',
                '<button id="handwriting-open" class="primary-button" type="button" aria-haspopup="dialog">打开试题</button>\n'
                + opened_dialog)
            paper_html = replace_once(paper_html, '</head>', script
                                      + '  <link rel="stylesheet" href="/teacher-preview.css">\n</head>')
            assets[paper2_preview.PAGE_URL] = ('text/html; charset=utf-8', paper_html.encode('utf-8'))
            if bank:
                assets['/pages/physics-as-paper-2-pilot.html'] = assets[paper2_preview.PAGE_URL]
                page = replace_once(paper_page.read_text(encoding='utf-8'),
                                    '<p class="subject-availability" id="physics-as-paper-2-availability">问答题题库目前可在本地试用版练习。</p>',
                                    (HERE / 'paper2_bank.html').read_text(encoding='utf-8'))
                page = replace_once(page, '</head>',
                                    '  <link rel="stylesheet" href="/paper2-bank.css">\n'
                                    '  <script src="/paper2-bank.js" defer></script>\n</head>')
                assets[paper2_preview.PAGE_URL] = ('text/html; charset=utf-8', page.encode('utf-8'))
                assets['/paper2-bank.css'] = ('text/css; charset=utf-8', (HERE / 'paper2_bank.css').read_bytes())
                assets['/paper2-bank.js'] = ('text/javascript; charset=utf-8', (HERE / 'paper2_bank.js').read_bytes())
    for written in (paper4, *extra_banks):
        if written:
            add_written_page(assets, site, written.spec, sync_progress=standalone_account_ui)
    if paper2_bank.CHEMISTRY_P4.page in assets:
        html = chemistry_preview_navigation(html)
    if not standalone_account_ui:
        html = replace_once(html, '<main>', '<main>\n' + controls)
    html = replace_once(html, '</head>', '  <link rel="stylesheet" href="/teacher-preview.css">\n</head>')
    assets.update({path: (mime, body.encode('utf-8')) for path, mime, body in (
        ('/', 'text/html; charset=utf-8', html),
        ('/index.html', 'text/html; charset=utf-8', html),
        ('/app.js', 'text/javascript; charset=utf-8', app),
        ('/teacher-preview.css', 'text/css; charset=utf-8', (HERE / 'teacher_preview.css').read_text(encoding='utf-8')),
    )})
    return assets


class PreviewHandler(SimpleHTTPRequestHandler):
    cookie_name = COOKIE
    cookie_scope = f'Path={API}; HttpOnly; SameSite=Strict'

    def __init__(self, request, client_address, server):
        super().__init__(request, client_address, server, directory=str(server.site))

    def local_host(self):
        return self.headers.get('Host') == f'127.0.0.1:{self.server.server_port}'

    def local_mutation(self):
        return self.local_host() and self.headers.get('Origin') == f'http://127.0.0.1:{self.server.server_port}'

    def send_body(self, status, content_type, body, cookie=None):
        self.send_response(status)
        self.send_header('Content-Type', content_type)
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        if cookie is not None:
            self.send_header('Set-Cookie', f'{self.cookie_name}={cookie}; {self.cookie_scope}; '
                             f'Max-Age={SESSION_SECONDS if cookie else 0}')
        self.end_headers()
        if self.command != 'HEAD':
            self.wfile.write(body)

    def reply(self, status, payload, cookie=None):
        encoded = json.dumps(payload, separators=(',', ':'), ensure_ascii=False).encode('utf-8')
        self.send_body(status, 'application/json; charset=utf-8', encoded, cookie)

    def current_token(self):
        try:
            cookies = SimpleCookie(self.headers.get('Cookie', ''))
            token = cookies[self.cookie_name].value if self.cookie_name in cookies else ''
        except CookieError:
            return ''
        return token if TOKEN.fullmatch(token) else ''

    def body_json(self):
        try:
            length = int(self.headers.get('Content-Length', '0'))
            if not 1 <= length <= 16384 or self.headers.get_content_type() != 'application/json':
                raise ValueError
            payload = json.loads(self.rfile.read(length).decode('utf-8'))
            if not isinstance(payload, dict):
                raise ValueError
            return payload
        except (ValueError, UnicodeError):
            raise RequestError(400, '无法读取请求。') from None

    def auth_allowed(self):
        with self.server.auth_lock:
            now = time.monotonic()
            attempts = self.server.auth_attempts
            while attempts and attempts[0] <= now - 60:
                attempts.popleft()
            if len(attempts) >= 30:
                return False
            attempts.append(now)
            return True

    def require_role(self, *roles):
        account = self.server.store.session(self.current_token())
        if not account:
            raise RequestError(401, '请先登录试用账号。')
        if account['role'] not in roles:
            raise RequestError(403, '此账号没有访问权限。')
        return account

    def rating_request(self, *, write=False):
        account = self.require_role('student')
        questions = parse_qs(urlsplit(self.path).query).get('question', [])
        if len(questions) != 1 or questions[0] not in self.server.question_banks:
            raise RequestError(404, '找不到该题目。')
        question = questions[0]
        score = None
        if write:
            score = self.body_json().get('score')
            if type(score) is not int or not 1 <= score <= 5:
                raise RequestError(400, '无效的难度评分。')
        return self.reply(200, self.server.store.rating(account['id'], self.server.question_banks[question], question, score))

    def written_banks(self):
        banks = getattr(self.server, 'written_banks', None)
        if banks is not None:
            return banks
        return tuple(bank for name in ('paper2_bank', 'paper4_bank') if (bank := getattr(self.server, name, None)))

    def do_GET(self):
        if not self.local_host():
            return self.reply(403, {'error': '请使用本机预览地址。'})
        request = urlsplit(self.path)
        path = request.path
        try:
            written = {bank.spec: bank for bank in self.written_banks()}
            for spec in (paper2_bank.PAPER4, *paper2_bank.EXTRA_WRITTEN_BANKS):
                if path.startswith(spec.review_api):
                    return paper2_bank.review_response(self, path, request.query, spec, written.get(spec))
                if spec in written and path.startswith((spec.api, spec.image)):
                    return paper2_bank.bank_response(self, path, request.query, written[spec])
            if path.startswith((paper2_bank.API, paper2_bank.IMAGE)):
                return paper2_bank.bank_response(self, path, request.query)
            if path == API + 'session':
                return self.reply(200, {'account': self.server.store.session(self.current_token())})
            if path == API + 'ratings':
                return self.rating_request()
            if path == API + 'teacher-students':
                self.require_role('teacher')
                offsets = parse_qs(request.query, keep_blank_values=True).get('offset', ['0'])
                if len(offsets) != 1 or not re.fullmatch(r'[0-9]{1,9}', offsets[0]):
                    raise RequestError(400, '无效的账号页码。')
                return self.reply(200, self.server.store.student_accounts(int(offsets[0])))
            if path == API + 'teacher-rankings':
                self.require_role('teacher')
                banks = parse_qs(urlsplit(self.path).query).get('bank', ['all'])
                written_ids = {spec.bank_id for spec in written}
                known_bank = banks and (banks[0] in self.server.answer_key or banks[0] in written_ids)
                if len(banks) != 1 or (banks[0] != 'all' and not known_bank):
                    raise RequestError(400, '无效的题库。')
                return self.reply(200, self.server.store.teacher_rankings(None if banks[0] == 'all' else banks[0]))
        except RequestError as error:
            return self.reply(error.status, {'error': str(error)})
        except sqlite3.Error:
            logging.exception('Local account read failed')
            return self.reply(503, {'error': '本地账号服务暂不可用。'})
        asset = self.server.assets.get(path)
        if asset:
            return self.send_body(200, *asset)
        if path not in ('/questions.js', '/style.css') and not (
                CHAPTER_ASSET.fullmatch(path) or PAGE_ASSET.fullmatch(path)):
            return self.send_error(404)
        if not (self.server.site / path[1:]).resolve().is_relative_to(self.server.site):
            return self.send_error(404)
        if self.command == 'HEAD':
            return super().do_HEAD()
        return super().do_GET()

    def do_HEAD(self):
        return self.do_GET()

    def do_PUT(self):
        if not self.local_mutation():
            return self.reply(403, {'error': '请从本机预览页面提交。'})
        if urlsplit(self.path).path != API + 'ratings':
            return self.reply(404, {'error': '找不到该接口。'})
        try:
            return self.rating_request(write=True)
        except RequestError as error:
            return self.reply(error.status, {'error': str(error)})
        except sqlite3.Error:
            logging.exception('Local difficulty vote failed')
            return self.reply(503, {'error': '本地账号服务暂不可用。'})

    def grade_handwriting(self, query):
        question = self.server.paper2
        if question is None:
            return self.reply(404, {'error': '找不到 Paper 2 试点题库。'})
        params = parse_qs(query)
        part_ids = {str(part['ordinal']) for part in question['parts']}
        submitted = params.get('answered', [''])[0].split(',')
        if params.get('question') != [question['question_id']] or not set(submitted) <= part_ids:
            return self.reply(400, {'error': '题目编号或小问无效。'})
        try:
            length = int(self.headers.get('Content-Length', '0'))
        except ValueError:
            length = 0
        if not 1 <= length <= handwriting_preview.MAX_IMAGE_BYTES:
            return self.reply(400, {'error': '答题图片为空或超过试用大小限制。'})
        if self.headers.get_content_type() != 'image/png':
            return self.reply(415, {'error': '请从答题区提交 PNG 图片。'})
        try:
            evaluation = handwriting_preview.grade(self.rfile.read(length), question, set(map(int, submitted)))
        except handwriting_preview.GradeError as error:
            return self.reply(error.status, {'error': str(error)})
        return self.reply(200, evaluation)

    def do_POST(self):
        request = urlsplit(self.path)
        path = request.path
        if not self.local_mutation():
            return self.reply(403, {'error': '请从本机预览页面提交。'})
        if path == handwriting_preview.GRADE_PATH:
            return self.grade_handwriting(request.query)
        if path == paper2_bank.API + 'grade':
            return paper2_bank.grade_request(self, request.query)
        for bank in self.written_banks():
            if path == bank.spec.api + 'grade' and bank.spec != paper2_bank.PAPER2:
                return paper2_bank.grade_request(self, request.query, bank=bank)
            if path == bank.spec.api + 'recognize':
                return paper2_bank.grade_request(self, request.query, bank=bank, recognize_only=True)
        store = self.server.store
        try:
            payload = self.body_json()
            token = self.current_token()
            if path in (API + 'register', API + 'login'):
                if not self.auth_allowed():
                    raise RequestError(429, '请求较多，请一分钟后重试。')
                registering = path == API + 'register'
                user, password = credentials(payload, registering=registering)
                account = store.register(user, password) if registering else store.authenticate(user, password)
                return self.reply(201 if registering else 200, {'account': account}, store.new_session(account['id'], token))
            if path == API + 'logout':
                store.logout(token)
                return self.reply(200, {'account': None}, '')
            if path == API + 'sync':
                account = store.session(token)
                if not account:
                    raise RequestError(401, '请重新登录测试账号。')
                if payload.get('accountId') != account['id']:
                    raise RequestError(409, '账号已切换，请刷新后再同步。')
                bank, cursor, events = validate_sync(payload, self.server.answer_key)
                return self.reply(200, store.sync(account['id'], bank, cursor, events))
            raise RequestError(404, '找不到该接口。')
        except RequestError as error:
            return self.reply(error.status, {'error': str(error)})
        except (sqlite3.Error, UnicodeError):
            logging.exception('Local account request failed')
            return self.reply(503, {'error': '本地账号服务暂不可用。'})

    def list_directory(self, _path):
        self.send_error(404)

    def log_request(self, code='-', size='-'):
        self.log_message('"%s %s" %s %s', self.command, urlsplit(self.path).path, str(code), str(size))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--port', type=int, default=8891)
    parser.add_argument('--site', type=Path, default=PAGES / 'full_release' if WORKSPACE_SERVICE else PAGES)
    parser.add_argument('--database', type=Path, required=not WORKSPACE_SERVICE,
                        default=PAGES / 'previews' / 'account_preview_data' / 'accounts.sqlite' if WORKSPACE_SERVICE else None)
    parser.add_argument('--question-db', type=Path,
                        default=PAGES.parent / 'pilots' / '0625_p2_6_1' / 'pilot.sqlite' if WORKSPACE_SERVICE else None)
    parser.add_argument('--paper2-workspace', type=Path, help='Private project folder containing the Paper 2 pilot data')
    parser.add_argument('--paper2-pilot-only', action='store_true', help='Open the original single-question Paper 2 page')
    accounts = parser.add_mutually_exclusive_group()
    accounts.add_argument('--new-test-account', action='store_true')
    accounts.add_argument('--new-teacher-account', action='store_true')
    args = parser.parse_args()
    site, database = args.site.resolve(), args.database.resolve()
    if database.is_relative_to(site) or (args.question_db and database == args.question_db.resolve()):
        parser.error('Use a separate account database outside the website directory')
    store = AccountStore(database)
    if args.new_test_account or args.new_teacher_account:
        role = 'teacher' if args.new_teacher_account else 'student'
        username = ('teacher-' if role == 'teacher' else 'test-') + secrets.token_hex(4)
        password = secrets.token_urlsafe(16)
        store.register(username, password, role=role)
        print(json.dumps({'username': username, 'password': password}), flush=True)
        return
    answer_key = load_answer_key(args.question_db, site)
    paper2_workspace = args.paper2_workspace or (PAGES.parents[2] if WORKSPACE_SERVICE else None)
    paper2 = paper2_preview.load_question(paper2_workspace) if paper2_workspace else None
    if args.paper2_workspace and paper2 is None:
        parser.error('The selected workspace does not contain a built Paper 2 pilot')
    bank = None if args.paper2_pilot_only else paper2_bank.open_bank(paper2_workspace)
    paper4 = paper2_bank.open_bank(paper2_workspace, paper2_bank.PAPER4)
    extra_banks = tuple(item for spec in paper2_bank.EXTRA_WRITTEN_BANKS
                        if (item := paper2_bank.open_bank(paper2_workspace, spec)))
    assets = preview_assets(site, paper2, paper2_workspace, bank, paper4=paper4, extra_banks=extra_banks)
    with ThreadingHTTPServer(('127.0.0.1', args.port), PreviewHandler) as server:
        server.store = store
        server.site = site
        server.assets = assets
        server.paper2 = paper2
        server.paper2_bank = bank
        server.paper4_bank = paper4
        server.written_banks = tuple(item for item in (bank, paper4, *extra_banks) if item)
        server.answer_key = answer_key
        server.question_banks = {qid: bank for bank, questions in answer_key.items() for qid in questions}
        for written in server.written_banks:
            server.question_banks.update({row[0]: written.spec.bank_id
                                          for row in written.query('SELECT question_id FROM bank_questions')})
        server.auth_attempts = deque()
        server.auth_lock = Lock()
        print(f'Listening at http://127.0.0.1:{server.server_port}/', flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            return


if __name__ == '__main__':
    main()
