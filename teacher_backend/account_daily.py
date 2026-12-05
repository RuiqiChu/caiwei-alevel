"""Account calendar and learning plans. Daily counts are derived from recorded MCQ attempts."""

from collections import defaultdict
from contextlib import closing
from datetime import date, datetime, timedelta, timezone
import json
import re

from account_preview import EVENT_ID, RequestError


LEVELS = {'0625': 'IGCSE', '0620': 'IGCSE', '0455': 'IGCSE', '9702-as': 'AS',
          '9701-as': 'AS', '9708-as': 'AS', '9708-a2': 'A2'}
GOALS = {'IGCSE': 20, 'AS': 10, 'A2': 10}
SUBJECTS = {'IGCSE': {'physics','chemistry','economics'}, 'AS': {'physics','chemistry','economics'}, 'A2': {'economics'}}
LOCAL_TZ = timezone(timedelta(hours=8))
EMPTY = {'history': [], 'plans': [], 'repairs': {}}
SCHEMA = '''CREATE TABLE IF NOT EXISTS account_daily (
    account_id TEXT PRIMARY KEY REFERENCES accounts(id), version INTEGER NOT NULL, settings TEXT NOT NULL);'''


def iso_day(value):
    if not isinstance(value, str) or not re.fullmatch(r'\d{4}-\d{2}-\d{2}', value):
        raise ValueError
    return date.fromisoformat(value)


def read_settings(db, account):
    row = db.execute('SELECT version,settings FROM account_daily WHERE account_id=?', (account,)).fetchone()
    return (row[0], json.loads(row[1])) if row else (0, {**EMPTY})


def clean_settings(payload, today, previous):
    history, plans = payload.get('history'), payload.get('plans')
    if not isinstance(history, list) or not isinstance(plans, list) or max(len(history), len(plans)) > 100:
        raise ValueError
    cleaned_history = []
    dates = []
    for item in history:
        day, level = iso_day(item['from']), item['level']
        if level not in GOALS or day > today + timedelta(days=1):
            raise ValueError
        dates.append(day)
        cleaned_history.append({'from': day.isoformat(), 'level': level})
    if dates != sorted(set(dates)):
        raise ValueError
    clean_plans = []
    plan_ids = set()
    for item in plans:
        id_, level, duration, goals = (item[k] for k in ('id', 'level', 'duration', 'goals'))
        start, end = iso_day(item['start']), iso_day(item['end'])
        if (not isinstance(id_, str) or not EVENT_ID.fullmatch(id_) or id_ in plan_ids or level not in GOALS
                or type(duration) is not int or duration != (end-start).days+1 or duration < 1 or start > today
                or not isinstance(goals, dict) or not goals or not goals.keys() <= SUBJECTS[level]
                or any(type(value) is not int or not 1 <= value < 2**53 for value in goals.values())):
            raise ValueError
        plan = {'id': id_, 'level': level, 'duration': duration, 'goals': goals, 'start': start.isoformat(), 'end': end.isoformat()}
        if 'stopped' in item:
            stopped = iso_day(item['stopped']['date'])
            count = item['stopped']['completedDays']
            if not start <= stopped <= min(today,end) or type(count) is not int or not 0 <= count <= duration:
                raise ValueError
            plan['stopped'] = {'date': stopped.isoformat(), 'completedDays': count}
        plan_ids.add(id_)
        clean_plans.append(plan)
    return {'history': cleaned_history, 'plans': clean_plans, 'repairs': previous['repairs']}


def repair(db, account, state, payload, today):
    target, source = (iso_day(payload[k]) for k in ('target','source'))
    repairs = state['repairs']
    if not target < source <= today or target.isoformat() in repairs or source.isoformat() in repairs.values():
        raise ValueError
    def level_for(day):
        return next((entry['level'] for entry in reversed(state['history']) if entry['from'] <= day.isoformat()), None)
    level = level_for(target)
    if not level or level_for(source) != level:
        raise ValueError
    def count(day):
        midnight = datetime.combine(day, datetime.min.time(), LOCAL_TZ)
        start = int(midnight.timestamp()*1000)
        count = 0
        for bank, number in db.execute('''SELECT bank, COUNT(DISTINCT question_id) FROM attempts
            WHERE account_id=? AND answered_at>=? AND answered_at<? GROUP BY bank''', (account, start, start+86400000)):
            if LEVELS.get(bank) == level:
                count += number
        return count
    if count(target) >= GOALS[level] or count(source) < 2*GOALS[level]:
        raise ValueError
    return {**state, 'repairs': {**repairs, target.isoformat(): source.isoformat()}}


def update(store, account, payload):
    with closing(store.connect()) as db, db:
        db.execute('BEGIN IMMEDIATE')
        version, settings = read_settings(db, account)
        if type(payload.get('version')) is not int or payload['version'] != version:
            raise RequestError(409, '计划或日历已在另一设备更新，请查看最新状态后重试。')
        today = datetime.now(LOCAL_TZ).date()
        try:
            if payload.get('action') == 'settings':
                settings = clean_settings(payload, today, settings)
            elif payload.get('action') == 'repair':
                settings = repair(db, account, settings, payload, today)
            else:
                raise ValueError
        except (ValueError, TypeError, KeyError, OverflowError):
            raise RequestError(400, '学习计划或补救规则无法核实。') from None
        db.execute('''INSERT INTO account_daily VALUES (?, ?, ?)
            ON CONFLICT(account_id) DO UPDATE SET version=excluded.version,settings=excluded.settings''',
                   (account, version+1, json.dumps(settings, separators=(',',':'))))


def pull(store, account, cursor):
    if not isinstance(cursor, str) or not re.fullmatch(r'\d{1,18}', cursor):
        raise RequestError(400, '日历同步位置无效。')
    position = int(cursor)
    with closing(store.connect()) as db:
        db.execute('BEGIN')
        version, settings = read_settings(db, account)
        rows = db.execute('''SELECT revision, bank, question_id, answered_at FROM attempts
            WHERE account_id=? AND revision>? ORDER BY revision LIMIT 1501''', (account, position)).fetchall()
    days = defaultdict(dict)
    for revision, bank, qid, at in rows[:1500]:
        day = datetime.fromtimestamp(at/1000, LOCAL_TZ).date().isoformat()
        days[day][qid] = bank
        position = revision
    return {'version': version, 'settings': settings, 'cursor': position, 'days': days, 'more': len(rows)>1500}
