"""Build the 0620 Alternative to Practical bank from the verified Paper 6 archives."""

from collections import Counter, defaultdict
from contextlib import closing
from hashlib import file_digest, sha256
import json
from pathlib import Path, PurePosixPath
import re
import sqlite3
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from import_physics_paper4 import build_verified_bank, capture_pages, digest, indexed, read_json


RAW = Path('data/raw/Chemistry/0620')
HANDOFF = RAW / 'data/P6/0620-IGCSE-2015-2026-data.zip'
SOURCE = RAW / 'source/P6/0620-IGCSE-2015-2026-sources.zip'
OUTPUT = Path('data/working/pilots/chemistry_0620_p6')
QUESTION = re.compile(r'0620-(20\d{2})-(FM|MJ|ON)-(6[123])-Q(\d{2})')
JSON_FILES = ('manifest.json', 'audit.json', 'questions.json', 'syllabus_topics.json')


def originals(archive, assets):
    paths = [a['relative_path'] for a in assets.values()]
    if sorted(paths) != sorted(m.filename for m in archive.infolist() if not m.is_dir()):
        raise ValueError('Paper 6 archive differs from the PDF manifest')
    evidence = {}
    for aid, asset in assets.items():
        name = asset['relative_path']
        path = PurePosixPath(name)
        folder = {'SYLLABUS': 'syllabus', 'QP': 'Pastpaper', 'MS': 'Pastpaper'}[asset['role']]
        if path.parts[:2] != ('0620', folder) or '..' in path.parts or path.name != asset['original_filename']:
            raise ValueError(f'Invalid PDF path: {name}')
        with archive.open(name) as stream:
            if file_digest(stream, 'sha256').hexdigest() != asset['sha256']:
                raise ValueError(f'Changed original PDF: {name}')
        evidence[aid] = {'path': f'{SOURCE.as_posix()}!/{name}'}
    return evidence


def public_reference_pages(questions):
    pages = defaultdict(set)
    for question in questions.values():
        src = question['source']
        support = src['supporting_qp_pdf_pages']
        for page in capture_pages(src, 'qp'):
            pages[src['qp_asset_id'], page].add(page in support)
    # Only pages used exclusively as the common qualitative analysis appendix
    # can be shared with a review question.
    return {key for key, usage in pages.items() if usage == {True}}


def verify_bank(target, questions, captures, assets, evidence, references, *, paper_count=81):
    private = {(c['source_asset_id'], c['source_pdf_page']) for c in captures.values()
               if questions[c['question_id']]['delivery_status'] == 'NEEDS_REVIEW'} - references
    expected = {'captures': set(), 'review_captures': set()}
    for row in captures.values():
        qid, page = row['question_id'], row['source_pdf_page']
        role = {'QUESTION_PAGE': 'qp', 'MARK_SCHEME_PAGE': 'ms'}[row['usage_role']]
        review = questions[qid]['delivery_status'] == 'NEEDS_REVIEW'
        if not review and role == 'ms' and (row['source_asset_id'], page) in private:
            continue
        expected['review_captures' if review else 'captures'].add((qid, role, page, f'{role}-{page}.png', row['sha256']))
    uri = (target / 'bank.sqlite').resolve().as_uri() + '?mode=ro'
    with closing(sqlite3.connect(uri, uri=True)) as db:
        if db.execute('PRAGMA integrity_check').fetchone() != ('ok',) or db.execute('PRAGMA foreign_key_check').fetchone():
            raise ValueError('Paper 6 SQLite integrity check failed')
        handoff = {qid: json.loads(raw) for qid, raw in db.execute('SELECT question_id,payload_json FROM handoff_questions')}
        if handoff != questions or db.execute('SELECT count(*) FROM papers').fetchone() != (paper_count,):
            raise ValueError('Stored Paper 6 records differ from the handoff')
        if set(db.execute('SELECT * FROM assets')) != {
            (aid, row['role'], evidence[aid]['path'], row['original_filename'], row['page_count'], row['sha256'])
            for aid, row in assets.items()
        }:
            raise ValueError('Paper 6 provenance differs from the source manifest')
        for table, images, folder, status in (
            ('bank_questions', 'captures', 'bank_captures', 'READY'),
            ('review_questions', 'review_captures', 'review_captures', 'NEEDS_REVIEW'),
        ):
            ids = {qid for qid, q in questions.items() if q['delivery_status'] == status}
            if {qid for qid, in db.execute(f'SELECT question_id FROM {table}')} != ids:
                raise ValueError(f'Paper 6 delivery status mapping differs in {table}')
            rows = set(db.execute(f'SELECT * FROM {images}'))
            found = {(f.parent.name, f.name, digest(f)) for f in (target / folder).glob('*/*.png')}
            if rows != expected[images] or found != {(qid, name, checksum) for qid, _, _, name, checksum in rows}:
                raise ValueError(f'Paper 6 capture hashes differ in {folder}')
    return {'practice_captures': len(expected['captures']), 'review_captures': len(expected['review_captures'])}


def import_bank(workspace):
    target = workspace / OUTPUT
    with ZipFile(workspace / HANDOFF) as archive, ZipFile(workspace / SOURCE) as source:
        manifest, audit, raw_questions, _ = (json.loads(archive.read(n)) for n in JSON_FILES)
        if (manifest['format_version'], manifest['subject'], manifest['bank_level']) != (
                'cambridge-structured-handoff-v1', 'Chemistry', 'IGCSE'):
            raise ValueError('Unexpected Chemistry Paper 6 metadata')
        questions = indexed(raw_questions, 'question_id')
        assets = indexed(manifest['assets'], 'asset_id')
        captures = indexed(audit['captures'], 'relative_path')
        statuses = Counter(q['delivery_status'] for q in questions.values())
        if statuses != {'READY': 327, 'NEEDS_REVIEW': 12}:
            raise ValueError(f'Unexpected Paper 6 counts: {statuses}')
        evidence = originals(source, assets)
        references = public_reference_pages(questions)
        totals = defaultdict(Counter)
        for qid,q in questions.items():
            totals[qid.rsplit('-Q', 1)[0]].update(questions=1, marks=q['marks_total'])
        coverage = indexed(audit['coverage'], 'paper_id')
        if (len(coverage) != 81 or coverage.keys() != totals.keys()
                or any((row['pair_status'], row['recorded_question_count'], row['paper_max_marks'])
                       != ('PAIRED', totals[pid]['questions'], totals[pid]['marks']) for pid, row in coverage.items())):
            raise ValueError('Paper 6 question totals differ from the paired exams')
        refs = {p for q in questions.values() for field in ('question_capture_paths', 'mark_scheme_capture_paths') for p in q[field]}
        if refs != captures.keys() or sorted(refs) != sorted(m.filename for m in archive.infolist() if m.filename.endswith('.png')):
            raise ValueError('Paper 6 archive and audit list different screenshots')
        receipt = {'source_sha256': digest(workspace / SOURCE), 'handoff_sha256': digest(workspace / HANDOFF),
                   'questions': len(questions), 'papers': len(coverage), 'source_assets': len(assets),
                   **statuses}
        if target.exists():
            checks = verify_bank(target, questions, captures, assets, evidence, references)
            if read_json(target / 'import_report.json') != {**receipt, **checks}:
                raise ValueError('Existing Paper 6 import receipt differs from the verified source')
            return {'status': 'already_imported', **receipt, **checks}
        with TemporaryDirectory(dir=target.parent, prefix='chemistry-p6-') as tmp:
            handoff, staging = Path(tmp) / 'handoff', Path(tmp) / 'bank'
            handoff.mkdir()
            for name in JSON_FILES:
                (handoff / name).write_bytes(archive.read(name))
            for name, row in captures.items():
                qid, page = row['question_id'], row['source_pdf_page']
                role = {'QUESTION_PAGE': 'qp', 'MARK_SCHEME_PAGE': 'ms'}[row['usage_role']]
                if not QUESTION.fullmatch(qid) or type(page) is not int or page < 1 or name != f'captures/{qid}/{role}-{page}.png':
                    raise ValueError(f'Invalid Paper 6 screenshot path: {name}')
                binary = archive.read(name)
                if sha256(binary).hexdigest() != row['sha256']:
                    raise ValueError(f'Paper 6 screenshot hash differs: {name}')
                path = handoff / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(binary)
            build_verified_bank(handoff, staging, manifest, evidence, question_pattern=QUESTION, paper_number='6',
                                public_reference_pages=references)
            checks = verify_bank(staging, questions, captures, assets, evidence, references)
            (staging / 'import_report.json').write_text(json.dumps({**receipt, **checks}, indent=2) + '\n', 'utf-8')
            staging.rename(target)
        return {'status': 'imported', **receipt, **checks}


if __name__ == '__main__':
    print(json.dumps(import_bank(Path.cwd().resolve()), indent=2))
