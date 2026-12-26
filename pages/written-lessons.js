// Use the native bank's question ID and page lifecycle. Keep teaching material separate from the MS.
(() => {
  'use strict';
  const index = window.caiweiGuides;
  if (!index || !Object.keys(index).length || document.getElementById('cw-selector')) return;
  const get = id => document.getElementById(id);
  const viewer = get('p2-viewer');
  const intro = document.querySelector('main > .intro');
  if (!intro) return;
  const node = (tag, txt='', className='') => {
    const n=document.createElement(tag);
    if (txt) n.textContent=txt;
    if (className) n.className=className;
    return n;
  };
  const cache=new Map();
  const papers=Object.keys(index);
  const requested=()=>new URLSearchParams(location.search).get('question');
  const split=id=>String(id||'').split('-Q');
  const known=id=>{
    const [pid,num]=split(id);
    return Object.hasOwn(index,pid) && index[pid][1].includes(num);
  };
  const current=known(requested()) ? requested() : papers[0]+'-Q'+index[papers[0]][1][0];
  function section(label,cls) {
    const el=node('details','',cls);
    el.append(node('summary',label));
    return el;
  }
  function render(guide,box) {
    const title=node('h3',guide.title);
    const meta=node('div',guide.id+'　·　'+guide.marks+' 分　·　'+guide.parts.length+' 问','cw-meta');
    const jumps=node('nav','','cw-tabs');
    jumps.setAttribute('aria-label','选择小问');
    const content=node('article');
    box.replaceChildren(meta,title,jumps,content);
    const layouts=guide.parts.map((part,i)=>{
      const tab=node('button',part.label==='whole'?'整题':part.label);
      tab.type='button';
      jumps.append(tab);
      const item=node('div');
      const heading=node('h4',part.topic+'　·　'+part.marks+' 分');
      const hint=section('思路提示','cw-hint');
      hint.append(node('p',part.hint));
      const full=section('英文示范与中文解析','cw-work');
      const english=node('div','','cw-model');
      english.lang='en';
      for (const line of part.model.split('↵')) english.append(node('p',line));
      full.append(node('h5','Model answer','cw-head'),english);
      if (part.svg) {
        const fig=node('img');
        fig.alt=new DOMParser().parseFromString(part.svg,'image/svg+xml').documentElement.getAttribute('aria-label')||part.topic;
        fig.src='data:image/svg+xml;charset=utf-8,'+encodeURIComponent(part.svg);
        full.append(fig);
      }
      full.append(node('h5','中文解析','cw-head'));
      for (const line of part.steps.split(/[↵~]/)) full.append(node('p',line));
      const pts=node('ul');
      part.points.forEach((s,j)=>{
        const row=node('li'),code=part.codes[j];
        row.append(node('b',/^\d+$/.test(code)?code+' 分':code),document.createTextNode(s));
        pts.append(row);
      });
      full.append(node('h5','得分要点','cw-head'),pts);
      const tip=node('div','','cw-tip');
      tip.append(node('b','易错提醒'),document.createTextNode(part.tip));
      full.append(tip);
      const source=node('small','原卷第 '+part.qp.join('、')+' 页 · MS 第 '+part.ms.join('、')+' 页。示范答案、解析与得分要点由采薇课堂编写。');
      item.append(heading,hint,full,source);
      if (guide.parts.length>1) {
        const step=node('button',i+1<guide.parts.length?'下一问 '+guide.parts[i+1].label+' →':'回到第一问','cw-next');
        step.type='button';
        step.onclick=()=>{
          const dest=layouts[(i+1)%layouts.length].tab;
          dest.click();
          dest.focus({preventScroll:true});
          jumps.scrollIntoView({block:'start'});
        };
        item.append(step);
      }
      tab.onclick=()=>{
        for(const entry of layouts) entry.tab.setAttribute('aria-pressed',String(entry.tab===tab));
        content.replaceChildren(item);
      };
      return {tab,item};
    });
    layouts[0].tab.click();
  }
  function mount(where,id,auto=false) {
    const [paper,num]=split(id);
    const panel=section('逐问解析　·　Q'+num,'cw-lessons');
    const box=node('div','','cw-body');
    panel.append(box);
    where.replaceChildren(panel);
    let loading=false;
    panel.addEventListener('toggle',async()=>{
      if (!panel.open || loading || box.querySelector('article')) return;
      loading=true;
      box.textContent='正在读取解析…';
      try {
        if (!cache.has(paper)) cache.set(paper,fetch(new URL(index[paper][0],document.baseURI)).then(res=>{
          if(!res.ok) throw Error('Missing lesson');
          return res.json();
        }).catch(e=>{cache.delete(paper);throw e;}));
        const guide=(await cache.get(paper))[id];
        if(!where.isConnected || !panel.isConnected || (viewer && requested()!==id)) return;
        if(guide?.id!==id) throw Error('Different question');
        render(guide,box);
      } catch {
        box.textContent='解析暂时无法读取，请收起后重试。';
      } finally { loading=false; }
    });
    if(auto) panel.open=true;
    return panel;
  }
  const bar=node('div','','cw-selector');
  bar.id='cw-selector';
  const total=papers.reduce((s,p)=>s+index[p][1].length,0);
  bar.append(node('strong','逐问解析 · '+total+' 题'));
  const select=node('select'),question=node('select');
  select.setAttribute('aria-label','选择已解析试卷');
  question.setAttribute('aria-label','选择已解析题号');
  for (const p of papers) {
    const [code,y,season,n]=p.split('-');
    const month={MJ:'5/6 月',FM:'2/3 月',ON:'10/11 月'}[season];
    select.add(new Option(y+' 年 '+month+' · '+code+'/'+n,p));
  }
  const fill=id=>{
    const [p,n]=split(id);
    select.value=p;
    question.replaceChildren();
    for(const num of index[p][1]) question.add(new Option('Q'+num,num,false,num===n));
  };
  fill(current);
  const go=node('a',viewer?'打开题目':'打开原题 ↗','cw-link');
  const standalone=node('div');
  function update() {
    const id=select.value+'-Q'+question.value;
    const dest=new URL(location.href);
    if(!viewer) {
      dest.href='https://caiweialevel.cn/pages/'+location.pathname.split('/').pop();
      mount(standalone,id,true);
    }
    dest.searchParams.set('question',id);
    go.href=dest.href;
  }
  select.onchange=()=>{fill(select.value+'-Q'+index[select.value][1][0]);question.onchange();};
  question.onchange=()=>{
    if(!viewer){
      const url=new URL(location.href);
      url.searchParams.set('question',select.value+'-Q'+question.value);
      history.replaceState(null,'',url);
    }
    update();
  };
  bar.append(select,question,go);
  if(!viewer){
    intro.after(bar,standalone);
    if(requested()&&!known(requested())) {
      standalone.append(node('p','该题暂无解析。可从上方选择已解析题目。'));
      go.href='https://caiweialevel.cn/pages/'+location.pathname.split('/').pop()+'?question='+current;
    } else update();
    return;
  }
  // Show the picker only in the list, where navigation cannot discard an open answer sheet.
  intro.after(bar);
  update();
  function observe() {
    bar.hidden=!viewer.hidden;
    if(viewer.hidden) return;
    const id=requested();
    const answer=viewer.querySelector('.p2-solution')?.parentElement;
    if(!answer || !known(id) || viewer.querySelector('.cw-slot')) return;
    const caption=viewer.querySelector('.p2-caption')?.textContent || '';
    const [code,year,session,component]=split(id)[0].split('-');
    const qp=code+'_'+({MJ:'s',ON:'w',FM:'m'})[session]+year.slice(-2)+'_qp_'+component+'.pdf';
    if(!caption.toLowerCase().includes(qp)) return;
    const slot=node('div','','cw-slot');
    answer.before(slot);
    const panel=mount(slot,id);
    const tools=viewer.querySelector('.p2-paper-tools');
    if(tools){
      const b=node('button','逐问解析','secondary-button');
      b.type='button';
      b.onclick=()=>{panel.open=true;panel.scrollIntoView({block:'start'});};
      tools.append(b);
    }
    fill(id);
    update();
  }
  new MutationObserver(observe).observe(viewer,{childList:true,attributes:true,attributeFilter:['hidden']});
  observe();
})();
