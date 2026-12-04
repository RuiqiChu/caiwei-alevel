"""Read and render the local 9702 Paper 2 pilot from its SQLite database."""

from contextlib import closing
from html import escape
import json
from pathlib import Path
import sqlite3


PILOT_PATH = Path('data/working/pilots/9702_p2')
PAGE_URL = '/pages/physics-as-paper-2.html'
FIGURE_URL = '/paper2/fig-1-1.png'
MS_URL = '/paper2/official-ms-q01.png'


def load_question(workspace):
    database = workspace.resolve() / PILOT_PATH / 'pilot.sqlite'
    if not database.is_file():
        return None
    with closing(sqlite3.connect(database.as_uri() + '?mode=ro', uri=True)) as db:
        db.row_factory = sqlite3.Row
        rows = db.execute("""
            SELECT q.*,p.year,p.session_code,p.component,qp.original_filename AS qp_file,ms.original_filename AS ms_file
            FROM questions q JOIN papers p USING (paper_id)
            JOIN assets qp ON qp.asset_id=p.qp_asset_id JOIN assets ms ON ms.asset_id=p.ms_asset_id
        """).fetchall()
        if len(rows) != 1:
            raise ValueError('The local Paper 2 pilot expects one verified question.')
        question = dict(rows[0])
        question['topics'] = [dict(row) for row in db.execute("""
            SELECT t.code,t.title_en,l.topic_role FROM question_topic_links l
            JOIN topics t ON t.code=l.topic_code WHERE l.question_id=?
            ORDER BY (l.topic_role='PRIMARY') DESC,t.code
        """, (question['question_id'],))]
        question['parts'] = []
        for row in db.execute('SELECT * FROM question_parts WHERE question_id=? ORDER BY ordinal',
                              (question['question_id'],)):
            part = dict(row)
            part['points'] = [dict(point) for point in db.execute("""
                SELECT answer_id,mark_code,content_text,underlined_json FROM answers
                WHERE part_id=? AND answer_type='OFFICIAL_MS_REFERENCE' ORDER BY ordinal
            """, (part['part_id'],))]
            question['parts'].append(part)
        if any(len(part['points']) != part['marks'] for part in question['parts']) or sum(
                part['marks'] for part in question['parts']) != question['marks_total']:
            raise ValueError('Paper 2 mark totals differ.')
        conventions = json.loads(question['marking_conventions_json'])
        question['conventions'] = conventions['guidance']
        question['verified_rules'] = conventions.get('verified_rules')
        return question


def render_parts(parts):
    return '\n'.join(f'''
      <section class="paper2-part" data-ordinal="{part['ordinal']}" data-label="{escape(part['label'])}">
        <div class="paper2-prompt">
          <h3 lang="en">{escape(part['label'])} {escape(part['prompt'])}</h3>
          <span>[{part['marks']}]</span>
        </div>
        <div class="paper2-pad-label"><label for="paper2-pad-{part['ordinal']}">答题区 {escape(part['label'])}</label>
          <button class="text-button paper2-clear" type="button" disabled>清空</button>
        </div>
        <canvas id="paper2-pad-{part['ordinal']}" class="paper2-pad" width="1080" height="320"
                aria-label="手写答题区 {escape(part['label'])}">当前浏览器无法显示手写答题区。</canvas>
        {'<p class="paper2-unit" lang="en">' + escape(part['answer_line']) + '</p>' if part['answer_line'] else ''}
      </section>''' for part in parts)


def render_dialog(template, question):
    source = f"{question['year']} May/June · 9702/{question['component']} · Question {question['original_question_number']}"
    topics = ''.join(f"<li lang=\"en\">{escape(topic['code'])} {escape(topic['title_en'])}</li>"
                     for topic in question['topics'])
    fields = {
        'source': escape(source),
        'question_id': escape(question['question_id']),
        'qp_source': escape(f"{question['qp_file']} · PDF 第 {question['qp_page']} 页"),
        'ms_source': escape(f"{question['ms_file']} · PDF 第 {question['ms_page']} 页"),
        'marks': str(question['marks_total']),
        'first_part': render_parts(question['parts'][:1]),
        'other_parts': render_parts(question['parts'][1:]),
        'intro': escape(question['context_intro']),
        'context': ''.join('<p>' + escape(para) + '</p>' for para in question['context'].split('\n\n')),
        'topics': topics,
        'figure_url': FIGURE_URL,
        'ms_url': MS_URL,
    }
    for key, value in fields.items():
        template = template.replace('{{' + key + '}}', value)
    return template


def source_images(question, workspace):
    captures = (workspace / PILOT_PATH / 'captures').resolve()
    assets = {}
    for url, key in ((FIGURE_URL, 'figure_relative_path'), (MS_URL, 'ms_capture_relative_path')):
        image = (workspace / question[key]).resolve()
        if not image.is_relative_to(captures) or image.suffix != '.png':
            raise ValueError('Paper 2 image is outside the private captures directory.')
        assets[url] = ('image/png', image.read_bytes())
    return assets
