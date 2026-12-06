"""Verify the 9709 handoff ZIPs and build the written Paper 1 and Paper 3 banks."""

import argparse
from collections import Counter, defaultdict
from contextlib import closing
from functools import lru_cache
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import re
import sqlite3
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from PIL import Image, ImageOps
import pypdfium2

from import_physics_paper4 import SCHEMA, SEASONS, digest, indexed, packed


RAW = Path('data/raw/Maths/9709')
PREFIX = '9709-AS-2015-2026-'
QUESTION = re.compile(r'9709-(20\d{2})-(FM|MJ|ON)-(1[1235])-Q(\d{2})')
CAPTURE_FIELD = {'qp': 'question_capture_paths', 'ms': 'mark_scheme_capture_paths'}


def placement(question):
    state = question['delivery_status'], question['scope_status'], question['marking_status']
    if state == ('READY', 'CURRENT', 'MATCHED'):
        return 'p1', 'READY'
    if state[:2] == ('NEEDS_REVIEW', 'CURRENT'):
        return 'p1', 'NEEDS_REVIEW'
    if state[:2] == ('EXCLUDED', 'LEGACY') and question['historical_objective'] == '3.7':
        return 'p3', 'READY' if state[2] == 'MATCHED' else 'NEEDS_REVIEW'
    raise ValueError(f'Unrecognized handoff state for {question["question_id"]}: {state}')


def question_record(question, assets, topics):
    qid = question['question_id']
    matched = QUESTION.fullmatch(qid)
    if (not matched or (int(matched[1]), matched[2], matched[3], int(matched[4])) != (
            question['exam_year'], question['session_code'], str(question['component_code']),
            question['original_question_number']) or str(question['paper_number']) != '1'):
        raise ValueError(f'Question identifier differs from its source: {qid}')
    source = question['source']
    for role in CAPTURE_FIELD:
        aid = source[role + '_asset_id']
        pages = source[role + '_pdf_pages']
        if (aid != qid.rsplit('-Q', 1)[0] + '-' + role.upper() or not pages
                or pages != sorted(set(pages)) or any(not 1 <= page <= assets[aid]['page_count'] for page in pages)):
            raise ValueError(f'Question source does not match the exam: {qid}, {role}')
    primary = question['primary_objective'] or question['historical_objective']
    codes = [primary, *[code for code in question['secondary_objectives'] if code != primary]]
    return {
        'id': qid, 'year': int(matched[1]), 'season': SEASONS[matched[2]],
        'component': matched[3], 'number': int(matched[4]), 'marks': question['marks_total'],
        'qp_file': assets[source['qp_asset_id']]['original_filename'],
        'ms_file': assets[source['ms_asset_id']]['original_filename'],
        'qp_pages': source['qp_pdf_pages'], 'ms_pages': source['ms_pdf_pages'],
        'topics': [{'code': code, 'title': topics[code]['label_en'],
                    'role': 'PRIMARY' if code == primary else 'SECONDARY'} for code in dict.fromkeys(codes) if code in topics],
        'classification_note': question['classification_note_cn'],
    }


def rubric_parts(question):
    result = []
    stem = question['stem_en']
    parts = indexed(question['parts'], 'part_id')
    for part in parts.values():
        if part['kind'] != 'ANSWER':
            continue
        official = part['official_mark_scheme']
        if (not official or official['answer_type'] != 'OFFICIAL_MS_REFERENCE'
                or not official['ms_pdf_pages']
                or not set(official['ms_pdf_pages']) <= set(question['source']['ms_pdf_pages'])
                or part['marking_status'] != 'MATCHED' or official['marks_max'] != part['qp_marks']
                or not official['content_text'].strip()):
            raise ValueError(f'Unverified official scoring row: {part["part_id"]}')
        parent = parts.get(part['parent_part_id'])
        prompt = '\n'.join(text for text in (stem, parent['prompt_en'] if parent else '', part['prompt_en']) if text)
        result.append({'label': part['label'] or f'#{len(result) + 1}', 'part_id': part['part_id'],
                       'marks': part['qp_marks'], 'prompt': prompt, 'rubric': official})
    if not result or sum(part['marks'] for part in result) != question['marks_total']:
        raise ValueError(f'Official scoring maximum does not match the question: {question["question_id"]}')
    return result


def private_page_bounds(capture, neighbours):
    """Separate the small area of shared padding in adjacent printed questions."""
    left, top, right, bottom = capture['crop_box']
    keep_top, keep_bottom = top, bottom
    for neighbour in neighbours:
        x0, y0, x1, y1 = neighbour['crop_box']
        if max(left, x0) >= min(right, x1) or max(top, y0) >= min(bottom, y1):
            continue
        if y0 < top < y1 < bottom:
            keep_top = max(keep_top, y1)
        elif top < y0 < bottom < y1:
            keep_bottom = min(keep_bottom, (y0 + bottom) / 2)
        else:
            raise ValueError(f'Question capture intersects a pending question: {capture["relative_path"]}')
    if keep_top >= keep_bottom:
        raise ValueError(f'No visible question remains: {capture["relative_path"]}')
    return keep_top, keep_bottom


def writing_rows(image):
    # A ruled answer line covers much more horizontal space than ordinary glyphs.
    mask = ImageOps.grayscale(image).point([255 if value < 170 else 0 for value in range(256)])
    row_density = mask.resize((1, image.height), Image.Resampling.BOX).tobytes()
    return bytes(value == 0 or 35 <= value <= 185 for value in row_density)


def restore_writing_space(image, capture, neighbours, source_page):
    left, _, right, bottom = capture['crop_box']
    next_top = min((other['crop_box'][1] for other in neighbours
                    if other['question_id'] != capture['question_id'] and other['crop_box'][3] > bottom),
                   default=.94)
    stop = min(.94, next_top)
    restored = False
    if stop - bottom >= .04:
        page = source_page(capture['source_asset_id'], capture['source_pdf_page'], capture['render_dpi'])
        strip = page.crop((round(left * page.width), round(bottom * page.height),
                           round(right * page.width), round(stop * page.height)))
        first_content = writing_rows(strip).find(b'\0')
        height = strip.height if first_content < 0 else max(0, first_content - 6)
        if height >= .06 * image.width:
            strip = strip.crop((0, 0, strip.width, height)).resize((image.width, height), Image.Resampling.BILINEAR)
            extended = Image.new('RGB', (image.width, image.height + height), 'white')
            extended.paste(image, (0, 0))
            extended.paste(strip, (0, image.height))
            image = extended
            restored = True
    open_rows = writing_rows(image)
    spans = open_rows.split(b'\0')
    # A scan may already include a substantial space between two subquestions.
    needs_extra = max(map(len, spans)) < .36 * image.width
    return image, restored, needs_extra


def save_captures(question, assets, captures, archive, target, db, private_pages, qp_pages, source_page, *, review):
    qid, source = question['question_id'], question['source']
    folder = target / ('review_captures' if review else 'bank_captures') / qid
    folder.mkdir(parents=True)
    ms_images = []
    extra_pages = []
    changes = Counter()
    for role, field in CAPTURE_FIELD.items():
        aid = source[role + '_asset_id']
        for page, path in zip(source[role + '_pdf_pages'], question[field], strict=True):
            capture = captures[path]
            name = f'{role}-{page}.png'
            if (path != f'captures/{qid}/{name}' or capture['question_id'] != qid
                    or capture['source_asset_id'] != aid or capture['source_pdf_page'] != page
                    or assets[aid]['role'].lower() != role):
                raise ValueError(f'Unexpected capture provenance: {path}')
            content = archive.read(path)
            if sha256(content).hexdigest() != capture['sha256']:
                raise ValueError(f'Capture hash differs from the audit: {path}')
            neighbours = private_pages.get((aid, page), ()) if not review else ()
            if role == 'ms' and neighbours:
                changes['shared_ms_pages_withheld'] += 1
                continue
            if role == 'qp' and not review:
                _, top, _, bottom = capture['crop_box']
                new_top, new_bottom = private_page_bounds(capture, neighbours)
                trimmed = (new_top, new_bottom) != (top, bottom)
                with Image.open(BytesIO(content)) as image:
                    visible = image
                    if trimmed:
                        pixel = lambda y: round((y - top) * image.height / (bottom - top))
                        visible = image.crop((0, pixel(new_top), image.width, pixel(new_bottom)))
                    if new_bottom == bottom:
                        visible, restored, needs_extra = restore_writing_space(
                            visible, capture, qp_pages[aid, page], source_page)
                    else:
                        restored, needs_extra = False, True
                    if trimmed or restored:
                        output = BytesIO()
                        visible.save(output, format='PNG')
                        content = output.getvalue()
                if trimmed:
                    changes['shared_qp_padding_trimmed'] += 1
                if restored:
                    changes['original_answer_space_restored'] += 1
                if needs_extra:
                    extra_pages.append(page)
                    changes['additional_answer_space'] += 1
            (folder / name).write_bytes(content)
            table = 'review_captures' if review else 'captures'
            db.execute(f'INSERT INTO {table} VALUES (?,?,?,?,?)', (qid, role, page, name, sha256(content).hexdigest()))
            if role == 'ms':
                ms_images.append(page)
    return ms_images, extra_pages, changes


def build_bank(target, questions, assets, topics, version, captures, issues, archive, private_pages, qp_pages,
               source_page, source_zip):
    target.mkdir()
    result = Counter(READY=0, NEEDS_REVIEW=0)
    with closing(sqlite3.connect(target / 'bank.sqlite')) as db, db:
        db.executescript(SCHEMA)
        db.executemany('INSERT INTO assets VALUES (?,?,?,?,?,?)', (
            (aid, asset['role'], f'{source_zip}!/{asset["relative_path"]}', asset['original_filename'],
             asset['page_count'], asset['sha256']) for aid, asset in assets.items()))
        db.executemany('INSERT INTO topics VALUES (?,?,?,?)', (
            (code, topic['label_en'], version['asset_id'], topic['source_pdf_page']) for code, topic in topics.items()))
        papers = set()
        for question in questions:
            bank, state = placement(question)
            payload = question_record(question, assets, topics)
            qid = payload['id']
            paper = qid.rsplit('-Q', 1)[0]
            source = question['source']
            if paper not in papers:
                db.execute('INSERT INTO papers VALUES (?,?,?,?,?,?)', (
                    paper, payload['year'], payload['season'], payload['component'],
                    source['qp_asset_id'], source['ms_asset_id']))
                papers.add(paper)
            db.execute('INSERT INTO handoff_questions VALUES (?,?,?,?,?,?)',
                       (qid, paper, state, question['scope_status'], question['marking_status'], packed(question)))
            review = state == 'NEEDS_REVIEW'
            rows = issues[qid]
            if review:
                if not rows:
                    raise ValueError(f'Teacher review lacks an audit reason: {qid}')
                payload['issues'] = [{'reason': issue['description_cn'], 'next_step': issue['next_step_cn']} for issue in rows]
                db.execute('INSERT INTO review_questions VALUES (?,?)', (qid, packed(payload)))
            else:
                primary = question['primary_objective'] if bank == 'p1' else question['historical_objective']
                if not payload['topics'] or payload['topics'][0]['code'] != primary:
                    raise ValueError(f'Public question lacks a syllabus topic: {qid}')
                parts = rubric_parts(question)
                payload.update(parts=parts, marking_rules=question['marking_rules'], text=question['stem_en'] or '',
                               classification='CONFIRMED', issues=[])
                db.execute('INSERT INTO bank_questions VALUES (?,?,?,?,?,?,?,?)',
                           (qid, paper, payload['number'], payload['marks'], primary, question['duplicate_of'] or qid,
                            question['marking_status'], packed(payload)))
                db.executemany('INSERT INTO bank_question_topic_links VALUES (?,?,?)',
                               [(qid, entry['code'], entry['role']) for entry in payload['topics']])
            ms_images, extra_pages, changes = save_captures(
                question, assets, captures, archive, target, db, private_pages, qp_pages, source_page, review=review)
            if not review:
                payload['ms_image_pages'] = ms_images
                payload['answer_space_pages'] = extra_pages
                payload['official_ms_rows'] = [
                    {'label': part['label'], 'text': part['rubric']['content_text']}
                    for part in parts if not set(part['rubric']['ms_pdf_pages']) <= set(ms_images)
                ]
                db.execute('UPDATE bank_questions SET payload_json=? WHERE question_id=?', (packed(payload), qid))
            result[state] += 1
            result.update(changes)
        if db.execute('PRAGMA integrity_check').fetchone() != ('ok',) or db.execute('PRAGMA foreign_key_check').fetchone():
            raise ValueError(f'SQLite integrity failure: {target.name}')
    return dict(result)


def import_banks(workspace, output):
    handoff_path, source_path = (workspace / RAW / f'{PREFIX}{kind}.zip' for kind in ('data', 'sources'))
    targets = {paper: output / f'9709_{paper}' for paper in ('p1', 'p3')}
    for target in targets.values():
        if target.exists():
            raise FileExistsError(f'Build into a new destination: {target}')
    with ZipFile(handoff_path) as handoff, ZipFile(source_path) as sources:
        manifest = json.loads(handoff.read('manifest.json'))
        audit = json.loads(handoff.read('audit.json'))
        questions = indexed(json.loads(handoff.read('questions.json')), 'question_id')
        topics = indexed(json.loads(handoff.read('syllabus_topics.json')), 'reference_code')
        assets = indexed(manifest['assets'], 'asset_id')
        captures = indexed(audit['captures'], 'relative_path')
        for asset in assets.values():
            if sha256(sources.read(asset['relative_path'])).hexdigest() != asset['sha256']:
                raise ValueError(f'Original PDF hash differs from the manifest: {asset["relative_path"]}')
        if set(captures) != {path for question in questions.values() for field in CAPTURE_FIELD.values() for path in question[field]}:
            raise ValueError('The questions and audit do not reference the same set of captures.')
        versions = indexed(manifest['syllabus_versions'], 'syllabus_version_id')
        version, = versions.values()
        private_pages = defaultdict(list)
        qp_pages = defaultdict(list)
        for capture in captures.values():
            key = capture['source_asset_id'], capture['source_pdf_page']
            if capture['usage_role'] == 'QUESTION_PAGE':
                qp_pages[key].append(capture)
            if placement(questions[capture['question_id']])[1] == 'NEEDS_REVIEW':
                private_pages[key].append(capture)

        @lru_cache(maxsize=12)
        def source_page(asset_id, page_number, dpi):
            with pypdfium2.PdfDocument(sources.read(assets[asset_id]['relative_path'])) as pdf:
                with closing(pdf[page_number - 1]) as page:
                    with closing(page.render(scale=dpi / 72)) as bitmap:
                        return bitmap.to_pil().convert('RGB')
        issues = defaultdict(list)
        for issue in audit['issues']:
            issues[issue['question_id']].append(issue)
        output.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=output, prefix='maths-build-') as temp:
            scratch = Path(temp)
            counts = {}
            for paper, target in targets.items():
                assigned = (q for q in questions.values() if placement(q)[0] == paper)
                counts[paper] = build_bank(scratch / target.name, assigned, assets, topics, version, captures,
                                           issues, handoff, private_pages, qp_pages, source_page,
                                           source_path.relative_to(workspace).as_posix())
            for target in targets.values():
                (scratch / target.name).rename(target)
    return {'handoff_sha256': digest(handoff_path), 'source_sha256': digest(source_path),
            'syllabus': version['syllabus_version_id'], 'banks': counts, 'source_assets': len(assets),
            'question_captures_verified': len(captures), 'audit_issues': dict(Counter(x['issue_type'] for x in audit['issues']))}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--workspace', type=Path, default=Path.cwd())
    parser.add_argument('--output', type=Path)
    args = parser.parse_args()
    root = args.workspace.resolve()
    output = args.output or root / 'data/working/pilots'
    print(json.dumps(import_banks(root, output), indent=2))
