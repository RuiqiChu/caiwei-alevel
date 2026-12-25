async function accountPreviewRequest(action,payload){
  const request={cache:'no-store'};
  if(typeof AbortSignal!=='undefined'&&typeof AbortSignal.timeout==='function')request.signal=AbortSignal.timeout(8000);
  if(payload!==undefined){
    Object.assign(request,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(payload)});
  }
  const response=await fetch('/api/account/'+action,request);
  const result=await response.json();
  if(!response.ok){
    const error=new Error(result.error||'账号服务暂不可用。');
    error.status=response.status;
    throw error;
  }
  return result;
}

function bindTeacherRankings(){
  const $=id=>document.getElementById(id);
  const dialog=$('teacher-dialog');
  const bank=$('teacher-bank');
  const message=$('teacher-status');
  const students=$('teacher-student-names');
  const rosterStatus=$('teacher-students-status');
  const pager=$('teacher-student-pages');
  const previous=$('teacher-student-prev');
  const next=$('teacher-student-next');
  let requestNumber=0;
  let rosterRequest=0;
  let rosterOffset=0;
  let pageSize=25;

  async function loadRoster(offset){
    const request=++rosterRequest;
    previous.disabled=next.disabled=true;
    rosterStatus.textContent='正在读取学生账号…';
    try{
      const roster=await accountPreviewRequest(`teacher-students?offset=${offset}`);
      if(request!==rosterRequest)return;
      rosterOffset=roster.offset;
      pageSize=roster.pageSize;
      const last=rosterOffset+roster.usernames.length;
      const range=roster.total>pageSize?` · 显示第 ${rosterOffset+1}–${last} 个`:'';
      rosterStatus.textContent=`已注册 ${roster.total} 个学生账号${range}`;
      students.replaceChildren(...roster.usernames.map(username=>{
        const li=document.createElement('li');
        li.textContent=username;
        return li;
      }));
      pager.hidden=roster.total<=pageSize;
      previous.disabled=rosterOffset===0;
      next.disabled=last>=roster.total;
    }catch(error){
      if(request!==rosterRequest)return;
      rosterStatus.textContent=error.message||'暂时无法读取学生账号。';
      students.replaceChildren();
      pager.hidden=true;
    }
  }

  function paint(name,rows,columns){
    const table=$(`teacher-${name}-table`);
    table.hidden=!rows.length;
    $(`teacher-${name}-empty`).hidden=Boolean(rows.length);
    $(`teacher-${name}`).replaceChildren(...rows.map((item,index)=>{
      const row=document.createElement('tr');
      const link=document.createElement('a');
      link.textContent=item.questionId;
      const writtenPage={
        '9702-as-paper2':'/pages/physics-as-paper-2.html',
        '9702-a2-paper4':'/pages/physics-a2-paper-4.html',
        '0625-paper4':'/pages/physics-igcse-paper-4.html',
        '0625-paper6':'/pages/physics-igcse-paper-6.html',
        '0620-paper6':'/pages/chemistry-igcse-paper-6.html',
        '9709-paper1':'/pages/maths-as-paper-1.html',
        '9709-paper3':'/pages/maths-as-paper-3.html',
        '9709-paper4':'/pages/maths-as-paper-4.html',
        '9709-paper5':'/pages/maths-as-paper-5.html',
      }[item.bank];
      link.href=writtenPage
        ? writtenPage+'?'+new URLSearchParams({question:item.questionId})
        : '/?'+new URLSearchParams({bank:item.bank,question:item.questionId});
      for(const value of [index+1,link,...columns(item)]){
        const cell=document.createElement('td');
        cell.append(value instanceof Node?value:String(value));
        row.append(cell);
      }
      return row;
    }));
  }

  async function refresh(){
    const request=++requestNumber;
    message.textContent='正在读取榜单…';
    for(const name of ['mistakes','difficulty']){
      $(`teacher-${name}-table`).hidden=true;
      $(`teacher-${name}-empty`).hidden=true;
    }
    try{
      const {mistakes,difficulty}=await accountPreviewRequest('teacher-rankings?'+new URLSearchParams({bank:bank.value}));
      if(request!==requestNumber)return;
      paint('mistakes',mistakes,item=>[`${(100*item.wrong/item.students).toFixed(1)}%`,`${item.wrong} / ${item.students}`]);
      paint('difficulty',difficulty,item=>[`${item.average.toFixed(2)} / 5`,item.votes]);
      message.textContent='每张榜最多显示前 50 题。';
    }catch(error){
      if(request===requestNumber)message.textContent=error.message||'暂时无法读取榜单。';
    }
  }

  const trigger=$('teacher-open');
  trigger.hidden=false;
  trigger.addEventListener('click',()=>{openAccountDialog(dialog);void loadRoster(0);void refresh();});
  $('teacher-close').addEventListener('click',()=>closeAccountDialog(dialog));
  $('teacher-refresh').addEventListener('click',()=>{void loadRoster(rosterOffset);void refresh();});
  bank.addEventListener('change',()=>void refresh());
  previous.addEventListener('click',()=>void loadRoster(Math.max(0,rosterOffset-pageSize)));
  next.addEventListener('click',()=>void loadRoster(rosterOffset+pageSize));
}

let accountSessionRequest;
let accountPanel;

function readAccountSession(){
  if(!accountSessionRequest)accountSessionRequest=accountPreviewRequest('session').catch(error=>{
    accountSessionRequest=null;
    throw error;
  });
  return accountSessionRequest;
}

function openAccountDialog(dialog){
  if(dialog.hasAttribute('open'))return;
  if(typeof dialog.showModal==='function')dialog.showModal();
  else dialog.setAttribute('open','');
}

function closeAccountDialog(dialog){
  if(typeof dialog.close==='function')dialog.close();
  else dialog.removeAttribute('open');
}

function mountAccountUi(progress){
  const $=id=>document.getElementById(id);
  const trigger=$('account-open');
  if(!trigger)return;
  if(accountPanel){
    if(progress)accountPanel.setProgress(progress);
    return;
  }

  const dialog=$('account-dialog');
  const form=$('account-form');
  const status=$('account-sync-status');
  const message=$('account-message');
  const logout=$('account-logout');
  const sync=$('account-refresh');
  let account=null;
  let activeProgress=progress;
  let teacherReady=false;

  function paint(value){
    account=value;
    form.hidden=Boolean(account);
    $('account-session-actions').hidden=!account;
    sync.hidden=!activeProgress;
    sync.disabled=!activeProgress?.persistent;
    if(account){
      trigger.textContent=account.username;
      if(account.role==='teacher'&&!teacherReady){
        bindTeacherRankings();
        teacherReady=true;
      }
      const reset=$('reset-progress');
      if(reset)reset.hidden=true;
      if(activeProgress&&!activeProgress.persistent)status.textContent='此浏览器无法保存同步队列，请刷新后重试。';
    }else if(!status.textContent){
      status.textContent='游客练习保存在当前浏览器。';
    }
  }

  function refreshSession(){
    return readAccountSession().then(result=>paint(result.account)).catch(()=>{
      status.textContent='暂时无法读取账号状态。';
    });
  }

  accountPanel={setProgress(next){activeProgress=next;paint(account||next.account);}};
  trigger.disabled=false;
  trigger.addEventListener('click',()=>{
    message.textContent='';
    openAccountDialog(dialog);
    void refreshSession();
  });
  $('account-close').addEventListener('click',()=>closeAccountDialog(dialog));
  sync.addEventListener('click',async()=>{
    if(!activeProgress)return;
    await activeProgress.synchronize();
    message.textContent=status.textContent;
  });
  logout.addEventListener('click',async()=>{
    logout.disabled=true;
    try{
      await accountPreviewRequest('logout',{});
      location.reload();
    }catch(error){message.textContent=error.message;logout.disabled=false;}
  });
  form.addEventListener('submit',async event=>{
    event.preventDefault();
    const buttons=[...form.querySelectorAll('button')];
    if(buttons.some(button=>button.disabled))return;
    const action=event.submitter?.value||'login';
    const username=$('account-username').value,password=$('account-password').value;
    buttons.forEach(button=>{button.disabled=true;});
    message.textContent='正在验证账号…';
    try{
      await accountPreviewRequest(action,{username,password});
      const url=new URL(location.href);
      url.searchParams.delete('account');
      history.replaceState(null,'',url);
      location.reload();
    }catch(error){
      message.textContent=error.message;
      buttons.forEach(button=>{button.disabled=false;});
    }
  });
  paint(progress?.account||null);
  if(new URLSearchParams(location.search).get('account')==='login'&&!progress?.account)openAccountDialog(dialog);
  void refreshSession();
}

if(document.querySelector('[data-account-shell]'))mountAccountUi();
