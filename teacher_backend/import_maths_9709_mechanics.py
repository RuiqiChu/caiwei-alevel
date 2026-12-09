"""Build the local 9709 Mechanics written-practice bank from the checked intake."""

import argparse
from collections import Counter, defaultdict
from contextlib import closing
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import sqlite3
from tempfile import TemporaryDirectory
import unicodedata
from zipfile import ZipFile

import pypdfium2
from pypdfium2.raw import FPDFText_GetCharIndexFromTextIndex

from import_physics_paper4 import SCHEMA, SEASONS, digest, packed, read_json


INTAKE = Path('data/working/inventory/9709_p4/intake_manifest.json')
OUTPUT = Path('data/working/pilots/9709_p4')
QP_HEADING = re.compile(r'(?m)^[ \t]*([1-9])(?=[ \t\r\n]|$)')
MS_HEADING = re.compile(r'(?m)^[ \t]*Q?([1-9])([ \t]*(?:\([a-z]+\)[ \t]*)*)(?=[ \t\r\n]|$)', re.I)
LABEL = re.compile(r'\(([a-z]+)\)', re.I)
MARK = re.compile(r'(?<![\w])[*(]?(?:D)?[MAB]\d+(?!\w)', re.I)
QP_MARK = re.compile(r'\[\s*(\d{1,2})\s*\]')
SCOPE_FLAGS = re.compile(
    r'\b(?:impulses?|coefficient of restitution|moments? of (?:the |a )?force|'
    r'take moments|centre of mass|center of mass|projectiles?|centripetal acceleration)\b', re.I)
PAGE_FOOTER = re.compile(r'9709\s*/\s*4[1-5]\s*/|©|^\s*\d+\s*$|^\s*\.{5,}|turn over|papacambridge', re.I)
BOOK_HEADER = re.compile(r'Topic\s+(\d+)\s*\|\s*Question\s+(\d+)', re.I)


class PDFs:
    def __init__(self, workspace, assets):
        self.workspace = workspace
        self.assets = assets
        self.open_documents = {}
        self.text = {}

    def close(self):
        for document in self.open_documents.values():
            document.close()
        self.open_documents.clear()

    def document(self, asset_id):
        if asset_id not in self.open_documents:
            path = self.workspace / self.assets[asset_id]['relative_path']
            document = pypdfium2.PdfDocument(path)
            if len(document) != self.assets[asset_id]['page_count']:
                document.close()
                raise ValueError(f'Source page count differs: {asset_id}')
            self.open_documents[asset_id] = document
        return self.open_documents[asset_id]

    def page_text(self, asset_id, number, role):
        key = asset_id, number, role
        if key not in self.text:
            page = self.document(asset_id)[number - 1]
            layer = page.get_textpage()
            try:
                width, height = page.get_size()
                text = layer.get_text_range(0, layer.count_chars(), errors='replace')
                pattern = QP_HEADING if role == 'qp' else MS_HEADING
                headings = []
                if role != 'book':
                    for match in pattern.finditer(text):
                        position = match.start(1)
                        # PDFium stores text offsets separately from character-box indices.
                        text_index = len(text[:position].encode('utf-16-le')) // 2
                        char_index = FPDFText_GetCharIndexFromTextIndex(layer, text_index)
                        if char_index < 0:
                            continue
                        left, _, _, top = layer.get_charbox(char_index)
                        x, y = left / width, top / height
                        if role == 'qp':
                            accepted = 0.065 <= x <= 0.135 and 0.07 < y < 0.96
                        else:
                            accepted = 0.050 <= x <= 0.175 and 0.05 < y < 0.94
                        if accepted:
                            label = match.group(2).strip() if role == 'ms' else ''
                            headings.append((int(match[1]), label, position, x))
                self.text[key] = text, headings
            finally:
                layer.close()
                page.close()
        return self.text[key]

    def render(self, asset_id, number, target):
        page = self.document(asset_id)[number - 1]
        bitmap = page.render(scale=1.65)
        try:
            bitmap.to_pil().save(target, format='PNG', compress_level=2)
        finally:
            bitmap.close()
            page.close()


def verify_assets(workspace, assets):
    for asset_id, asset in assets.items():
        path, _, member = asset['relative_path'].partition('!/')
        source = workspace / path
        if member:
            with ZipFile(source) as archive:
                actual = sha256(archive.read(member)).hexdigest()
        else:
            actual = digest(source)
        if actual != asset['sha256']:
            raise ValueError(f'Intake asset SHA-256 differs: {asset_id}')


def qp_text(pdfs, row):
    source = row['source']
    pages = source['qp_evidence']['pdf_pages']
    original = source['qp_asset_id']
    number = row['original_question_number']
    chunks = []
    column = None
    for page in pages:
        text, headings = pdfs.page_text(original, page, 'qp')
        start = 0
        if column is None:
            candidates = [entry for entry in headings if entry[0] == number]
            if not candidates:
                return ''
            _, _, start, column = min(candidates, key=lambda entry: entry[3])
        following = [offset for n, _, offset, x in headings
                     if n == number + 1 and abs(x - column) < 0.008 and offset > start]
        text = text[start:min(following, default=len(text))]
        lines = [' '.join(line.split()) for line in text.splitlines() if not PAGE_FOOTER.search(line)]
        chunks.extend(line for line in lines if line)
    return re.sub(r'^\d+\s*', '', ' '.join(chunks)).strip()


def book_header(pdfs, row, role, page):
    book = row['booklet']
    text, _ = pdfs.page_text(book[f'{role}_asset_id'], page, 'book')
    headers = BOOK_HEADER.findall(text)
    return (str(int(book['chapter'])), str(book['row_number'])) in [
        (str(int(chapter)), str(int(number))) for chapter, number in headers
    ], text


def score_evidence(pdfs, row, parts):
    """Record official page references and clearly labelled small-question text."""
    source = row['source']
    number = row['original_question_number']
    labels = {item['label'].replace(' ', '').lower() for item in parts}
    extracted = defaultdict(list)
    book_target_found = False
    headers_ok = True
    exam = f"{row['exam_year']} {SEASONS[row['session_code']]} Paper {row['component_code']} Q{number}"
    target_line = re.compile(rf'(?mi)^[ \t]*Q?{number}(?:\([a-z]+\)|[ \t]+[a-z(])')
    for original_page, booklet_page in zip(source['ms_pdf_pages'], row['booklet']['answer_pdf_pages'], strict=True):
        identified, booklet_text = book_header(pdfs, row, 'answer', booklet_page)
        source_caption = f'Official Mark Scheme {exam} | MS p.{original_page}'
        validated = identified and source_caption in ' '.join(booklet_text.split())
        headers_ok &= validated
        # The appendix caption identifies the source page. Find the question row in its contents.
        book_target_found |= validated and bool(target_line.search(booklet_text))
        text, anchors = pdfs.page_text(source['ms_asset_id'], original_page, 'ms')
        for i, (qnumber, label, offset, _) in enumerate(anchors):
            normalized = label.replace(' ', '').lower()
            if qnumber != number or normalized not in labels:
                continue
            end = anchors[i + 1][2] if i + 1 < len(anchors) else len(text)
            block = text[offset:end].strip()
            if not block or not MARK.search(block):
                continue
            extracted[normalized].append({'pdf_page': original_page, 'content_text': block,
                                          'score_codes_as_printed': MARK.findall(block)})
    for part in parts:
        key = part['label'].replace(' ', '').lower()
        if key in extracted:
            part['official_rows_for_review'] = extracted[key]
    return headers_ok, book_target_found, bool(extracted)


def prepare_question(pdfs, row):
    qid = row['question_id']
    source = row['source']
    book = row['booklet']
    issues = []
    text = qp_text(pdfs, row)
    marks = source['qp_evidence']['printed_mark_annotations']
    if not text or [int(mark) for mark in QP_MARK.findall(text)] != [item['marks'] for item in marks]:
        issues.append('QP_TEXT_BOUNDARY_UNVERIFIED')
    flagged = sorted({match.group().lower() for match in SCOPE_FLAGS.finditer(text)})
    if flagged:
        issues.append('CHECK_SYLLABUS_SCOPE')
    if not all(book_header(pdfs, row, 'question', page)[0] for page in book['question_pdf_pages']):
        issues.append('QUESTION_BOOKLET_HEADER_UNVERIFIED')
    parts = []
    label_counts = Counter(item['printed_label'] for item in marks)
    for item in marks:
        label = item['printed_label'] or ''
        path = '.'.join(LABEL.findall(label)) if label else 'whole'
        stable_id = f'{qid}:{path}' if label_counts[item['printed_label']] == 1 and path else None
        parts.append({'label': label, 'part_id': stable_id, 'marks': item['marks'], 'qp_pdf_page': item['pdf_page']})
    headers_ok, found_in_booklet, has_rows = score_evidence(pdfs, row, parts)
    if not headers_ok:
        issues.append('ANSWER_BOOKLET_HEADER_UNVERIFIED')
    if row['source_status'] != 'SOURCE_LINKED' and not found_in_booklet:
        issues.append('OFFICIAL_MS_ROW_UNVERIFIED')
    if sum(part['marks'] for part in parts) != row['booklet_marks_total']:
        raise ValueError(f'Printed parts do not match the indexed marks: {qid}')
    return {'intake': row, 'issues': issues, 'scope_terms_for_review': flagged, 'text': text, 'parts': parts,
            'has_transcribed_official_rows': has_rows, 'booklet_ms_row_found': found_in_booklet}


def group_and_protect(prepared):
    fingerprint_groups = defaultdict(list)
    ms_owners = defaultdict(set)
    for qid, question in prepared.items():
        text = ''.join(unicodedata.normalize('NFC', question['text']).casefold().split())
        if len(text) > 80 and not text.count('\ufffd'):
            fingerprint_groups[sha256(text.encode()).hexdigest()].append(qid)
        source = question['intake']['source']
        for page in source['ms_pdf_pages']:
            ms_owners[source['ms_asset_id'], page].add(qid)
    duplicate_candidates = [sorted(ids) for ids in fingerprint_groups.values() if len(ids) > 1]
    for ids in duplicate_candidates:
        for qid in ids:
            prepared[qid]['content_group_candidate'] = ids
    # A protected whole MS page cannot be sent to a practice client. Move questions
    # with no safe full solution into review, including any neighbours now affected.
    pending = {qid for qid, question in prepared.items() if question['issues']}
    while True:
        adjacent = set().union(*(owners for owners in ms_owners.values() if owners & pending)) - pending
        if not adjacent:
            break
        for qid in adjacent:
            prepared[qid]['issues'].append('MS_PAGE_SHARED_WITH_REVIEW')
        pending.update(adjacent)
    return duplicate_candidates


REASONS = {
    'QP_TEXT_BOUNDARY_UNVERIFIED': '原卷文字层无法独立划清本题边界，需对照原题及分册。',
    'CHECK_SYLLABUS_SCOPE': '题面出现需核对考纲边界的术语，按实际设问复核。',
    'QUESTION_BOOKLET_HEADER_UNVERIFIED': '题目册的题号或页眉未能自动核实。',
    'ANSWER_BOOKLET_HEADER_UNVERIFIED': '答案册的题号或页眉未能自动核实。',
    'OFFICIAL_MS_ROW_UNVERIFIED': '评分标准页面已登记，原题评分行待核对。',
    'MS_PAGE_SHARED_WITH_REVIEW': '官方评分页与待复核题共页，需要核对本题评分条目后再开放。',
}
SCOPE_REVIEW = {'CHECK_SYLLABUS_SCOPE', 'QP_TEXT_BOUNDARY_UNVERIFIED'}


def payload(question, assets, topics):
    row = question['intake']
    qid, source = row['question_id'], row['source']
    code = row['indexed_primary_objective']
    return {'id': qid, 'year': row['exam_year'], 'season': SEASONS[row['session_code']],
            'component': row['component_code'], 'number': row['original_question_number'],
            'marks': row['booklet_marks_total'], 'qp_file': assets[source['qp_asset_id']]['original_filename'],
            'ms_file': assets[source['ms_asset_id']]['original_filename'],
            'qp_pages': row['booklet']['question_pdf_pages'], 'qp_page_label': '题目册',
            'qp_source_pages': source['qp_evidence']['pdf_pages'], 'ms_pages': source['ms_pdf_pages'],
            'answer_space_pages': [], 'text': question['text'],
            'topics': [{'code': code, 'title': topics[code]['label_en'], 'role': 'PRIMARY'}],
            'classification': 'NEEDS_REVIEW' if SCOPE_REVIEW.intersection(question['issues']) else 'INDEXED',
            'parts': [], 'answer_parts': question['parts'],
            'issues': [{'reason': REASONS[issue], 'next_step': '对照原卷、评分标准和指定考纲复核。'}
                       for issue in question['issues']]}


def save_images(db, target, pdfs, row, review):
    qid, book, source = row['question_id'], row['booklet'], row['source']
    directory = target / ('review_captures' if review else 'bank_captures') / qid
    directory.mkdir(parents=True)
    table = 'review_captures' if review else 'captures'
    question_pages = book['question_pdf_pages']
    for kind, asset, booklet_pages, display_pages in (
            ('qp', book['question_asset_id'], question_pages, question_pages),
            ('ms', book['answer_asset_id'], book['answer_pdf_pages'], source['ms_pdf_pages'])):
        for booklet_page, display_page in zip(booklet_pages, display_pages, strict=True):
            name = f'{kind}-{display_page}.png'
            file = directory / name
            pdfs.render(asset, booklet_page, file)
            db.execute(f'INSERT INTO {table} VALUES (?,?,?,?,?)', (qid, kind, display_page, name, digest(file)))


def build(workspace, output):
    if output.exists():
        raise FileExistsError(f'Build into a new destination: {output}')
    intake = read_json(workspace / INTAKE)
    assets, topics = intake['assets'], intake['syllabus_topics']
    verify_assets(workspace, assets)
    output.parent.mkdir(parents=True, exist_ok=True)
    pdfs = PDFs(workspace, assets)
    try:
        prepared = {}
        for row in intake['questions']:
            qid = row['question_id']
            if qid in prepared:
                raise ValueError(f'Duplicate stable question ID: {qid}')
            prepared[qid] = prepare_question(pdfs, row)
        if len(prepared) != 575 or len(intake['papers']) != 83:
            raise ValueError('Incoming Mechanics batch does not match its checked counts')
        candidates = group_and_protect(prepared)
        print(f'Checked {len(prepared)} original question and score references', flush=True)
        with TemporaryDirectory(dir=output.parent, prefix='mechanics-p4-build-') as temporary:
            target = Path(temporary) / 'release'
            target.mkdir()
            counts = Counter(practice=0, teacher_review=0, questions_with_transcribed_official_rows=0,
                             previously_unlocated_ms_rows_verified=0)
            with closing(sqlite3.connect(target / 'bank.sqlite')) as db, db:
                db.executescript(SCHEMA)
                db.executemany('INSERT INTO assets VALUES (?,?,?,?,?,?)', [
                    (key, value['role'], value['relative_path'], value['original_filename'],
                     value['page_count'], value['sha256']) for key, value in assets.items()
                ])
                db.executemany('INSERT INTO topics VALUES (?,?,?,?)', [
                    (code, topic['label_en'], topic['syllabus_version_id'], topic['source_pdf_page'])
                    for code, topic in topics.items()
                ])
                for p in intake['papers']:
                    paper = p['paper_id']
                    _, year, season, component = paper.split('-')
                    db.execute('INSERT INTO papers VALUES (?,?,?,?,?,?)', (
                        paper, int(year), season, component, p['source_assets']['QP'], p['source_assets']['MS']))
                for qid, question in prepared.items():
                    row = question['intake']
                    review = bool(question['issues'])
                    body = payload(question, assets, topics)
                    scope = 'NEEDS_REVIEW' if SCOPE_REVIEW.intersection(question['issues']) else 'INDEXED'
                    # Grading remains in review until dependencies, alternatives and mathematical text are checked.
                    db.execute('INSERT INTO handoff_questions VALUES (?,?,?,?,?,?)',
                               (qid, row['paper_id'], 'NEEDS_REVIEW', scope, 'NEEDS_REVIEW', packed(question)))
                    if review:
                        db.execute('INSERT INTO review_questions VALUES (?,?)', (qid, packed(body)))
                    else:
                        code = row['indexed_primary_objective']
                        db.execute('INSERT INTO bank_questions VALUES (?,?,?,?,?,?,?,?)',
                                   (qid, row['paper_id'], body['number'], body['marks'], code, qid, 'NEEDS_REVIEW', packed(body)))
                        db.execute('INSERT INTO bank_question_topic_links VALUES (?,?,?)', (qid, code, 'PRIMARY'))
                    save_images(db, target, pdfs, row, review)
                    counts['teacher_review' if review else 'practice'] += 1
                    counts['questions_with_transcribed_official_rows'] += int(question['has_transcribed_official_rows'])
                    if row['source_status'] != 'SOURCE_LINKED' and question['booklet_ms_row_found']:
                        counts['previously_unlocated_ms_rows_verified'] += 1
                if db.execute('PRAGMA foreign_key_check').fetchone() or db.execute('PRAGMA integrity_check').fetchone() != ('ok',):
                    raise ValueError('Mechanics database integrity check failed')
                counts['practice_captures'] = db.execute('SELECT count(*) FROM captures').fetchone()[0]
                counts['review_captures'] = db.execute('SELECT count(*) FROM review_captures').fetchone()[0]
            report = {**counts, 'papers': 83, 'questions': 575, 'ai_grading': 0,
                      'duplicate_candidates': candidates, 'database_sha256': digest(target / 'bank.sqlite'),
                      'review': {qid: q['issues'] for qid, q in prepared.items() if q['issues']}}
            (target / 'import_report.json').write_text(json.dumps(report, indent=2, ensure_ascii=False) + '\n', encoding='utf8')
            os.rename(target, output)
        print(json.dumps(counts, ensure_ascii=False), flush=True)
    finally:
        pdfs.close()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--workspace', type=Path, default=Path.cwd())
    parser.add_argument('--output', type=Path)
    args = parser.parse_args()
    workspace = args.workspace.resolve()
    build(workspace, (args.output or workspace / OUTPUT).resolve())
