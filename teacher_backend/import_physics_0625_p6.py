"""Import only the audited 0625 P6 v2 handoff. No local PDF substitutions."""
from collections import Counter, defaultdict
from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
import re
import sqlite3
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from import_chemistry_0620_p6 import verify_bank, JSON_FILES
from import_physics_paper4 import build_verified_bank, digest, indexed, read_json


RAW = Path('data/raw/Physics/0625')
HANDOFF = RAW / 'data/Paper6/0625-IGCSE-2017-2026-P6-v2-data.zip'
SHA256 = 'bf128fdb1c109e09f6bc2466805544d1965811ebdc0b756a385b7e16e371d562'
OUTPUT = Path('data/working/pilots/0625_p6')
QUESTION = re.compile(r'0625-(20[0-9]{2})-(FM|MJ|ON)-(6[123])-Q([0-9]{2})')


def sources(workspace, assets):
    local = {p.name: p for p in (workspace / RAW / 'source').rglob('*.pdf')}
    records, differences = {}, {}
    for aid, asset in assets.items():
        file = local.get(asset['original_filename'])
        actual = digest(file) if file else None
        if actual == asset['sha256']:
            path = file.relative_to(workspace).as_posix()
        else:
            # This is a manifest reference, never claim a local PDF with another digest.
            path = 'manifest-only:' + asset['relative_path']
            differences[aid] = dict(expected=asset['sha256'], actual=actual,
                                    local=file.relative_to(workspace).as_posix() if file else None,
                                    original=asset['relative_path'], pages=asset['page_count'])
        records[aid] = {'path': path}
    return records, differences


def import_bank(workspace):
    target = workspace / OUTPUT
    if digest(workspace / HANDOFF) != SHA256:
        raise ValueError('Unexpected Physics P6 batch checksum')
    with ZipFile(workspace / HANDOFF) as archive:
        manifest, audit, raw_questions, _ = (json.loads(archive.read(n)) for n in JSON_FILES)
        if (manifest['format_version'], manifest['subject'], manifest['bank_level']) != (
                'cambridge-structured-handoff-v1', 'Physics', 'IGCSE'):
            raise ValueError('Unexpected Physics Paper 6 metadata')
        questions = indexed(raw_questions, 'question_id')
        assets = indexed(manifest['assets'], 'asset_id')
        captures = indexed(audit['captures'], 'relative_path')
        statuses = Counter(q['delivery_status'] for q in questions.values())
        if statuses != {'READY': 263, 'NEEDS_REVIEW': 7}:
            raise ValueError(f'Unexpected Paper 6 counts: {statuses}')
        evidence, discrepancies = sources(workspace, assets)
        references = set()
        for q in questions.values():
            ready = q['delivery_status'] == 'READY'
            if ready != (q['grading_mode'] == 'OFFICIAL_MS'):
                raise ValueError(f"Unexpected grading route: {q['question_id']}")
        advice = json.loads(archive.read('local_rubrics.json'))
        if len(advice) != 7 or any(a['official'] or a['auto_grade'] for a in advice):
            raise ValueError('Invalid manual review flags')
        totals = defaultdict(Counter)
        for qid,q in questions.items():
            totals[qid.rsplit('-Q', 1)[0]].update(questions=1, marks=q['marks_total'])
        coverage = indexed(audit['coverage'], 'paper_id')
        if (len(coverage) != 67 or coverage.keys() != totals.keys()
                or any((row['pair_status'], row['recorded_question_count'], row['paper_max_marks'])
                       != ('PAIRED', totals[pid]['questions'], totals[pid]['marks']) for pid, row in coverage.items())):
            raise ValueError('Paper 6 question totals differ from the paired exams')
        refs = {p for q in questions.values() for field in ('question_capture_paths', 'mark_scheme_capture_paths') for p in q[field]}
        if refs != captures.keys() or sorted(refs) != sorted(m.filename for m in archive.infolist() if m.filename.endswith('.png')):
            raise ValueError('Paper 6 archive and audit list different screenshots')
        receipt = {'source_check': discrepancies, 'handoff_sha256': digest(workspace / HANDOFF),
                   'questions': len(questions), 'papers': len(coverage), 'source_assets': len(assets),
                   **statuses, 'skills': json.loads(archive.read('experimental_skills.json'))}
        if target.exists():
            checks = verify_bank(target, questions, captures, assets, evidence, references, paper_count=67)
            if read_json(target / 'import_report.json') != {**receipt, **checks}:
                raise ValueError('Existing Paper 6 import receipt differs from the verified source')
            return {'status': 'already_imported', **receipt, **checks}
        with TemporaryDirectory(dir=target.parent, prefix='physics-p6-') as tmp:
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
            with closing(sqlite3.connect(staging / 'bank.sqlite')) as db, db:
                # Keep Chinese experiment names searchable without exposing any marking text.
                for qid, q in questions.items():
                    if q['delivery_status'] == 'READY':
                        db.execute("UPDATE bank_questions SET payload_json=json_set(payload_json,'$.title_cn',?) "
                                   "WHERE question_id=?", (q['title_cn'], qid))
            checks = verify_bank(staging, questions, captures, assets, evidence, references, paper_count=67)
            (staging / 'import_report.json').write_text(json.dumps({**receipt, **checks}, indent=2) + '\n', 'utf-8')
            staging.rename(target)
        return {'status': 'imported', **receipt, **checks}


if __name__ == '__main__':
    report = import_bank(Path.cwd().resolve())
    print(json.dumps({k: v for k, v in report.items() if k not in ('source_check', 'skills')}, indent=2))
