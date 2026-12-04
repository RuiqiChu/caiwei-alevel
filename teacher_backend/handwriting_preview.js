'use strict';

{
  const get = id => document.getElementById('handwriting-' + id);
  const dialog = get('dialog');
  const submit = get('submit');
  const result = get('result');
  const status = get('status');
  let busy = false;
  const pads = Array.from(dialog.querySelectorAll('.paper2-part'), createPad);

  function updateControls() {
    submit.disabled = busy || pads.every(pad => !pad.hasInk);
    for (const pad of pads) pad.clear.disabled = busy || !pad.hasInk;
  }

  function changed() {
    result.hidden = true;
    status.textContent = '';
    updateControls();
  }

  function createPad(section) {
    const canvas = section.querySelector('canvas');
    const clear = section.querySelector('.paper2-clear');
    const ctx = canvas.getContext('2d');
    const pad = {canvas, clear, hasInk: false, ordinal: section.dataset.ordinal, label: section.dataset.label};
    let pointer = null;

    function reset() {
      ctx.fillStyle = '#fff';
      ctx.fillRect(0, 0, canvas.width, canvas.height);
      ctx.fillStyle = ctx.strokeStyle = '#183044';
      ctx.lineWidth = 5;
      ctx.lineCap = ctx.lineJoin = 'round';
      pad.hasInk = false;
    }

    function point(event) {
      const box = canvas.getBoundingClientRect();
      return [(event.clientX - box.left) * canvas.width / box.width,
        (event.clientY - box.top) * canvas.height / box.height];
    }

    reset();
    clear.addEventListener('click', () => {
      pointer = null;
      reset();
      changed();
    });
    canvas.addEventListener('pointerdown', event => {
      if (busy || pointer !== null || event.button !== 0) return;
      pointer = event.pointerId;
      canvas.setPointerCapture(pointer);
      const [x, y] = point(event);
      ctx.beginPath();
      ctx.arc(x, y, ctx.lineWidth / 2, 0, Math.PI * 2);
      ctx.fill();
      ctx.beginPath();
      ctx.moveTo(x, y);
      pad.hasInk = true;
      changed();
    });
    canvas.addEventListener('pointermove', event => {
      if (busy || event.pointerId !== pointer) return;
      const [x, y] = point(event);
      ctx.lineTo(x, y);
      ctx.stroke();
      ctx.beginPath();
      ctx.moveTo(x, y);
    });
    canvas.addEventListener('lostpointercapture', event => {
      if (event.pointerId === pointer) pointer = null;
    });
    return pad;
  }

  function answerImage() {
    const sheet = document.createElement('canvas');
    const labelHeight = 44;
    const blockHeight = pads[0].canvas.height + labelHeight;
    sheet.width = pads[0].canvas.width;
    sheet.height = pads.length * blockHeight;
    const ctx = sheet.getContext('2d');
    pads.forEach((pad, index) => {
      const top = blockHeight * index;
      ctx.fillStyle = '#e8eeeb';
      ctx.fillRect(0, top, sheet.width, labelHeight);
      ctx.fillStyle = '#162b34';
      ctx.font = '26px Arial';
      ctx.fillText(pad.label + (pad.hasInk ? '' : ' — blank'), 18, top + 31);
      ctx.drawImage(pad.canvas, 0, top + labelHeight);
    });
    return new Promise(resolve => sheet.toBlob(resolve, 'image/png'));
  }

  function showGrade(grade) {
    get('score').textContent = grade.needs_review ? '有小问需复核，暂未计算总分' : `AI 建议总分 ${grade.score} / ${grade.maximum}`;
    const output = get('parts');
    output.replaceChildren();
    for (const part of grade.parts) {
      const section = document.createElement('section');
      const heading = document.createElement('h4');
      heading.textContent = part.label + (part.needs_review ? ' 字迹需复核' : ` ${part.score} / ${part.maximum}`);
      const transcript = document.createElement('p');
      transcript.className = 'paper2-transcription';
      transcript.textContent = 'AI 读到的答案\n' + (part.transcription || (part.answered ? '未识别到内容' : '未作答'));
      const points = document.createElement('ol');
      for (const point of part.points) {
        const item = document.createElement('li');
        item.textContent = `${point.code} · ${part.needs_review ? '待复核' : (point.earned ? '1 分' : '0 分')} · ${point.reason}`;
        points.append(item);
      }
      section.append(heading, transcript, points);
      output.append(section);
    }
    const ms = result.querySelector('img[data-src]');
    if (!ms.getAttribute('src')) ms.src = ms.dataset.src;
    result.hidden = false;
  }

  get('open').addEventListener('click', () => dialog.showModal());
  get('close').addEventListener('click', () => dialog.close());
  updateControls();
  if (dialog.hasAttribute('data-open-on-load')) dialog.showModal();
  submit.addEventListener('click', async () => {
    if (submit.disabled) return;
    const answered = pads.filter(pad => pad.hasInk).map(pad => pad.ordinal);
    const query = new URLSearchParams({question: dialog.dataset.question, answered: answered.join(',')});
    busy = true;
    updateControls();
    result.hidden = true;
    status.textContent = '正在识别手写并对照评分标准…';
    try {
      const image = await answerImage();
      if (!image) throw new Error('答题图片生成失败，请重试。');
      const response = await fetch('/api/handwriting-preview/grade?' + query, {
        method: 'POST', headers: {'Content-Type': 'image/png'}, body: image,
      });
      const grade = await response.json();
      if (!response.ok) throw new Error(grade.error || '批改失败，请重试。');
      showGrade(grade);
      status.textContent = '批改完成。';
    } catch (error) {
      status.textContent = error.message || '批改失败，请重试。';
    } finally {
      busy = false;
      updateControls();
    }
  });
}
