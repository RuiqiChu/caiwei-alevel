"""Import a verified Cambridge 0625 Paper 4 handoff into the written-practice bank."""

import argparse
from collections import Counter, defaultdict
from contextlib import closing
from hashlib import file_digest, sha256
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
from tempfile import TemporaryDirectory


HANDOFF = Path('data/raw/Physics/0625/data/Paper4/0625-IGCSE-2016-2026')
RECEIPT = Path('data/working/inventory/raw_layout/0625_paper_layout/verification.json')
OUTPUT = Path('data/working/pilots/0625_p4')
QUESTION = re.compile(r'0625-(20\d{2})-(FM|MJ|ON)-(4[1-3])-Q(\d{2})')
CAPTURE = re.compile(r'(?:qp|ms)-[1-9]\d?\.png')
STATUS = {'READY', 'NEEDS_REVIEW', 'EXCLUDED'}
SEASONS = {'FM': 'Feb/Mar', 'MJ': 'May/Jun', 'ON': 'Oct/Nov'}

SCHEMA = """
PRAGMA foreign_keys=ON;
PRAGMA user_version=2;
CREATE TABLE assets(
    asset_id TEXT PRIMARY KEY, role TEXT NOT NULL, relative_path TEXT NOT NULL,
    original_filename TEXT NOT NULL, page_count INTEGER NOT NULL CHECK(page_count>0),
    sha256 TEXT NOT NULL CHECK(length(sha256)=64)
);
CREATE TABLE papers(
    paper_id TEXT PRIMARY KEY, year INTEGER NOT NULL, season TEXT NOT NULL, component TEXT NOT NULL,
    qp TEXT NOT NULL REFERENCES assets, ms TEXT NOT NULL REFERENCES assets
);
CREATE TABLE topics(
    code TEXT PRIMARY KEY, title_en TEXT NOT NULL,
    syllabus_asset_id TEXT NOT NULL REFERENCES assets, source_page INTEGER NOT NULL
);
CREATE TABLE handoff_questions(
    question_id TEXT PRIMARY KEY, paper_id TEXT NOT NULL REFERENCES papers,
    delivery_status TEXT NOT NULL CHECK(delivery_status IN ('READY','NEEDS_REVIEW','EXCLUDED')),
    scope_status TEXT NOT NULL, marking_status TEXT NOT NULL,
    payload_json TEXT NOT NULL CHECK(json_valid(payload_json))
);
CREATE TABLE bank_questions(
    question_id TEXT PRIMARY KEY REFERENCES handoff_questions, paper_id TEXT NOT NULL REFERENCES papers,
    question_number INTEGER NOT NULL CHECK(question_number>0), marks_total INTEGER NOT NULL CHECK(marks_total>0),
    primary_topic TEXT NOT NULL REFERENCES topics, content_group TEXT NOT NULL,
    marking_status TEXT NOT NULL CHECK(marking_status IN ('MATCHED','NEEDS_REVIEW')),
    payload_json TEXT NOT NULL CHECK(json_valid(payload_json)), UNIQUE(paper_id,question_number)
);
CREATE INDEX bank_questions_topic ON bank_questions(primary_topic);
CREATE TABLE bank_question_topic_links(
    question_id TEXT NOT NULL REFERENCES bank_questions, topic_code TEXT NOT NULL REFERENCES topics,
    topic_role TEXT NOT NULL CHECK(topic_role IN ('PRIMARY','SECONDARY')), PRIMARY KEY(question_id,topic_code)
);
CREATE UNIQUE INDEX bank_question_primary_topic ON bank_question_topic_links(question_id) WHERE topic_role='PRIMARY';
CREATE TABLE captures(
    question_id TEXT NOT NULL REFERENCES bank_questions, kind TEXT NOT NULL CHECK(kind IN ('qp','ms')),
    page INTEGER NOT NULL CHECK(page>0), filename TEXT NOT NULL, sha256 TEXT NOT NULL CHECK(length(sha256)=64),
    PRIMARY KEY(question_id,kind,page)
);
CREATE TABLE review_questions(
    question_id TEXT PRIMARY KEY REFERENCES handoff_questions,
    payload_json TEXT NOT NULL CHECK(json_valid(payload_json))
);
CREATE TABLE review_captures(
    question_id TEXT NOT NULL REFERENCES review_questions, kind TEXT NOT NULL CHECK(kind IN ('qp','ms')),
    page INTEGER NOT NULL CHECK(page>0), filename TEXT NOT NULL, sha256 TEXT NOT NULL CHECK(length(sha256)=64),
    PRIMARY KEY(question_id,kind,page)
);
"""


def read_json(path):
    return json.loads(path.read_text('utf-8'))


def digest(path):
    with path.open('rb') as source:
        return file_digest(source, 'sha256').hexdigest()


def packed(data):
    return json.dumps(data, ensure_ascii=False, separators=(',', ':'))


def indexed(rows, key):
    records = {item[key]: item for item in rows}
    if len(records) != len(rows):
        raise ValueError(f'Duplicate {key} in the handoff')
    return records


def verified_sources(workspace, assets):
    evidence = indexed(read_json(workspace / RECEIPT)['source_assets'], 'asset_id')
    for aid, asset in assets.items():
        record = evidence[aid]
        path = (workspace / record['path']).resolve(strict=True)
        if (not path.is_relative_to(workspace / 'data/raw/Physics/0625/source')
                or record['page_count'] != asset['page_count']
                or digest(path) != asset['sha256']):
            raise ValueError(f'Original source verification failed: {aid}')
    return evidence


def rubric_parts(question, ms_id, ms_pages):
    result = []
    parts = indexed(question['parts'], 'part_id')
    for part in parts.values():
        official = part['official_mark_scheme']
        if not official or not official['marks_max']:
            continue
        if (official['answer_type'] != 'OFFICIAL_MS_REFERENCE' or official['ms_asset_id'] != ms_id
                or not official['ms_pdf_pages'] or not set(official['ms_pdf_pages']) <= set(ms_pages)
                or not official['content_text'].strip()):
            raise ValueError(f'Unmatched official marking row: {part["part_id"]}')
        parent = parts.get(part['parent_part_id'])
        prompt = '\n'.join(text for text in (
            parent['prompt_en'] if parent else '', part['prompt_en']) if text)
        label = (''.join(f'({component})' for component in part['printed_path'].split('.'))
                 if 'printed_path' in part else part['label'] or '整题')
        result.append({'label': label, 'part_id': part['part_id'], 'marks': official['marks_max'],
                       'prompt': prompt, 'rubric': official})
    if not result or sum(part['marks'] for part in result) != question['marks_total']:
        raise ValueError(f'Marking maximum differs from QP: {question["question_id"]}')
    return result


def full_pages(question, role, catalog, capture_index, handoff, target, db, *, review=False, private_pages=()):
    qid = question['question_id']
    source = question['source']
    pages = capture_pages(source, role)
    paths = question['question_capture_paths' if role == 'qp' else 'mark_scheme_capture_paths']
    aid = source[role + '_asset_id']
    if not pages or len(set(pages)) != len(pages) or len(pages) != len(paths):
        raise ValueError(f'Incomplete {role} page evidence: {qid}')
    visible = []
    for page, name in zip(pages, paths, strict=True):
        expected = f'{role}-{page}.png'
        receipt = capture_index[name]
        if (name != f'captures/{qid}/{expected}' or not CAPTURE.fullmatch(expected)
                or receipt['question_id'] != qid or receipt['source_asset_id'] != aid
                or receipt['source_pdf_page'] != page or receipt['crop_box'] != [0, 0, 1, 1]
                or not 1 <= page <= catalog[aid]['page_count']):
            raise ValueError(f'Capture does not match the original full page: {name}')
        source_file = (handoff / name).resolve(strict=True)
        if not source_file.is_relative_to(handoff / 'captures') or digest(source_file) != receipt['sha256']:
            raise ValueError(f'Capture hash mismatch: {name}')
        if not review and (aid, page) in private_pages:
            if role == 'qp':
                raise ValueError(f'A public question page contains a pending review question: {qid}, {page}')
            continue
        output = target / ('review_captures' if review else 'bank_captures') / qid / expected
        output.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source_file, output)
        sql = 'INSERT INTO review_captures VALUES (?,?,?,?,?)' if review else 'INSERT INTO captures VALUES (?,?,?,?,?)'
        db.execute(sql, (qid, role, page, expected, receipt['sha256']))
        visible.append(page)
    return visible


def capture_pages(source, role):
    pages = source[role + '_pdf_pages']
    return pages + source.get('supporting_qp_pdf_pages', []) if role == 'qp' else pages


def review_record(question, source, assets, topics, issues):
    if not issues:
        raise ValueError(f'Pending review question lacks an audit reason: {question["question_id"]}')
    codes = [question['primary_objective'], *question['secondary_objectives']]
    return {
        'id': question['question_id'], 'year': question['exam_year'], 'season': SEASONS[question['session_code']],
        'component': str(question['component_code']), 'number': question['original_question_number'],
        'marks': question['marks_total'], 'qp_file': assets[source['qp_asset_id']]['original_filename'],
        'ms_file': assets[source['ms_asset_id']]['original_filename'],
        'qp_pages': capture_pages(source, 'qp'), 'ms_pages': source['ms_pdf_pages'],
        'topics': [{'code': code, 'title': topics[code]['label_en']} for code in codes if code in topics],
        'issues': [{'reason': issue['description_cn'], 'next_step': issue['next_step_cn']} for issue in issues],
        'classification_note': question['classification_note_cn'],
    }


def build_verified_bank(handoff, output, manifest, evidence, *, question_pattern=QUESTION,
                        paper_number='4', public_reference_pages=()):
    questions = indexed(read_json(handoff / 'questions.json'), 'question_id')
    assets = indexed(manifest['assets'], 'asset_id')
    topics = indexed(read_json(handoff / 'syllabus_topics.json'), 'reference_code')
    versions = indexed(manifest['syllabus_versions'], 'syllabus_version_id')
    audit = read_json(handoff / 'audit.json')
    captures = indexed(audit['captures'], 'relative_path')
    issues = defaultdict(list)
    for issue in audit['issues']:
        issues[issue['question_id']].append(issue)
    private_pages = {(capture['source_asset_id'], capture['source_pdf_page']) for capture in captures.values()
                     if questions[capture['question_id']]['delivery_status'] == 'NEEDS_REVIEW'}
    private_pages.difference_update(public_reference_pages)
    if output.exists():
        raise FileExistsError(f'Build into a new destination: {output}')
    output.parent.mkdir(parents=True, exist_ok=True)
    statuses = Counter()
    withheld = 0
    with TemporaryDirectory(dir=output.parent, prefix='paper4-build-') as temporary:
        target = Path(temporary) / 'release'
        target.mkdir()
        with closing(sqlite3.connect(target / 'bank.sqlite')) as db, db:
            db.executescript(SCHEMA)
            db.executemany('INSERT INTO assets VALUES (?,?,?,?,?,?)', [
                (aid, asset['role'], evidence[aid]['path'], asset['original_filename'],
                 asset['page_count'], asset['sha256']) for aid, asset in assets.items()
            ])
            db.executemany('INSERT INTO topics VALUES (?,?,?,?)', [
                (code, topic['label_en'], versions[topic['syllabus_version_id']]['asset_id'], topic['source_pdf_page'])
                for code, topic in topics.items()
            ])
            paper_sources = {}
            for qid, question in questions.items():
                match = question_pattern.fullmatch(qid)
                status = question['delivery_status']
                if not match or status not in STATUS or str(question['paper_number']) != paper_number:
                    raise ValueError(f'Unexpected paper question: {qid}')
                year, session, component, number = match.groups()
                if (int(year), session, component, int(number)) != (
                        question['exam_year'], question['session_code'], str(question['component_code']),
                        question['original_question_number']):
                    raise ValueError(f'ID does not match its exam coordinates: {qid}')
                paper = qid.rsplit('-Q', 1)[0]
                source = question['source']
                qp_id, ms_id = (source[role + '_asset_id'] for role in ('qp', 'ms'))
                if paper not in paper_sources:
                    db.execute('INSERT INTO papers VALUES (?,?,?,?,?,?)', (paper, int(year), session, component, qp_id, ms_id))
                    paper_sources[paper] = (qp_id, ms_id)
                if paper_sources[paper] != (qp_id, ms_id):
                    raise ValueError(f'Inconsistent QP/MS source for {paper}')
                db.execute('INSERT INTO handoff_questions VALUES (?,?,?,?,?,?)',
                           (qid, paper, status, question['scope_status'], question['marking_status'], packed(question)))
                statuses.update([status])
                if status == 'NEEDS_REVIEW':
                    review = review_record(question, source, assets, topics, issues[qid])
                    db.execute('INSERT INTO review_questions VALUES (?,?)', (qid, packed(review)))
                    for role in ('qp', 'ms'):
                        full_pages(question, role, assets, captures, handoff, target, db, review=True)
                if status != 'READY':
                    continue
                if question['scope_status'] != 'CURRENT' or question['marking_status'] != 'MATCHED':
                    raise ValueError(f'Question released before scope and marking verification: {qid}')
                codes = [question['primary_objective'], *question['secondary_objectives']]
                if len(set(codes)) != len(codes) or any(code not in topics for code in codes):
                    raise ValueError(f'Unknown or repeated syllabus link: {qid}')
                parts = rubric_parts(question, ms_id, source['ms_pdf_pages'])
                wording = ' '.join(' '.join([question['stem_en'], *(part['prompt_en'] for part in question['parts'])]).split())
                group = sha256(wording.encode()).hexdigest()
                body = dict(id=qid, year=int(year), season=SEASONS[session], component=component,
                            number=int(number), marks=question['marks_total'], text=wording,
                            qp_file=assets[qp_id]['original_filename'], ms_file=assets[ms_id]['original_filename'],
                            qp_pages=capture_pages(source, 'qp'), ms_pages=source['ms_pdf_pages'],
                            syllabus_version=question['syllabus_version_id'],
                            topics=[{'code': code, 'title': topics[code]['label_en'],
                                     'role': 'PRIMARY' if i == 0 else 'SECONDARY'} for i, code in enumerate(codes)],
                            classification='VERIFIED', issues=[], parts=parts, marking_rules=question['marking_rules'])
                db.execute('INSERT INTO bank_questions VALUES (?,?,?,?,?,?,?,?)',
                           (qid, paper, int(number), body['marks'], codes[0], group, 'MATCHED', packed(body)))
                db.executemany('INSERT INTO bank_question_topic_links VALUES (?,?,?)',
                               [(qid, topic['code'], topic['role']) for topic in body['topics']])
                full_pages(question, 'qp', assets, captures, handoff, target, db, private_pages=private_pages)
                public_ms_pages = full_pages(question, 'ms', assets, captures, handoff, target, db,
                                             private_pages=private_pages)
                hidden_ms_pages = set(body['ms_pages']) - set(public_ms_pages)
                if hidden_ms_pages:
                    body['ms_image_pages'] = public_ms_pages
                    body['official_ms_rows'] = [
                        {'label': part['label'], 'text': part['rubric']['content_text'],
                         'pages': part['rubric']['ms_pdf_pages']}
                        for part in parts if hidden_ms_pages.intersection(part['rubric']['ms_pdf_pages'])
                    ]
                    if not body['official_ms_rows']:
                        raise ValueError(f'Public marking text is missing for a restricted page: {qid}')
                    withheld += len(hidden_ms_pages)
                    db.execute('UPDATE bank_questions SET payload_json=? WHERE question_id=?', (packed(body), qid))
            if db.execute('PRAGMA foreign_key_check').fetchone() or db.execute('PRAGMA integrity_check').fetchone() != ('ok',):
                raise ValueError('Paper 4 SQLite integrity check failed')
            stats = dict(statuses, papers=len(paper_sources), source_assets=len(assets),
                         captures=db.execute('SELECT count(*) FROM captures').fetchone()[0],
                         review_captures=db.execute('SELECT count(*) FROM review_captures').fetchone()[0],
                         restricted_public_ms_captures=withheld)
        (target / 'import_report.json').write_text(json.dumps(stats, indent=2) + '\n', encoding='utf-8')
        os.rename(target, output)
    print(json.dumps(stats, ensure_ascii=False))


def import_bank(workspace, output):
    handoff = (workspace / HANDOFF).resolve(strict=True)
    manifest = read_json(handoff / 'manifest.json')
    evidence = verified_sources(workspace, indexed(manifest['assets'], 'asset_id'))
    build_verified_bank(handoff, output, manifest, evidence)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--workspace', type=Path, default=Path.cwd())
    parser.add_argument('--output', type=Path)
    args = parser.parse_args()
    workspace = args.workspace.resolve()
    import_bank(workspace, (args.output or workspace / OUTPUT).resolve())
