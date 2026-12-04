async function accountPreviewRequest(action,payload){
  const request={cache:'no-store',signal:AbortSignal.timeout(8000)};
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
  const dialog=$('teacher-dialog');
  const bank=$('teacher-bank');
  const message=$('teacher-status');
  let requestNumber=0;

  function paint(name,rows,columns){
    const table=$(`teacher-${name}-table`);
    table.hidden=!rows.length;
    $(`teacher-${name}-empty`).hidden=Boolean(rows.length);
    $(`teacher-${name}`).replaceChildren(...rows.map((item,index)=>{
      const row=document.createElement('tr');
      const link=document.createElement('a');
      link.textContent=item.questionId;
      link.href=item.bank==='9702-as-paper2'
        ? './pages/physics-as-paper-2.html?'+new URLSearchParams({question:item.questionId})
        : './?'+new URLSearchParams({bank:item.bank,question:item.questionId});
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
  trigger.addEventListener('click',()=>{dialog.showModal();void refresh();});
  $('teacher-close').addEventListener('click',()=>dialog.close());
  $('teacher-refresh').addEventListener('click',()=>void refresh());
  bank.addEventListener('change',()=>void refresh());
}

class AccountPreviewProgress extends PracticeProgress {
  constructor(onChange,bank){
    super(onChange,bank);
    this.account=null;
    this.cursors=new Map();
    this.syncing=null;
    this.syncAgain=false;
    this.queued=false;
  }

  async open(){
    try{
      const result=await accountPreviewRequest('session');
      this.account=result.account;
      if(this.account)this.name+=':account:'+this.account.id;
    }catch{
      $('account-sync-status').textContent='暂时无法读取账号状态。';
    }
    await super.open();
    this.bindAccountPanel();
    if(this.account&&this.persistent){
      await this.synchronize(false);
      window.addEventListener('focus',()=>void this.synchronize());
      window.addEventListener('online',()=>void this.synchronize());
      setInterval(()=>{if(!document.hidden)void this.synchronize();},12000);
    }
  }

  bindAccountPanel(){
    const dialog=$('account-dialog');
    const trigger=$('account-open');
    const form=$('account-form');
    const status=$('account-sync-status');
    const message=$('account-message');
    const logout=$('account-logout');
    form.hidden=Boolean(this.account);
    $('account-session-actions').hidden=!this.account;
    if(this.account){
      trigger.textContent=this.account.username;
      if(this.account.role==='teacher')bindTeacherRankings();
      $('reset-progress').hidden=true;
      if(!this.persistent)status.textContent='此浏览器无法保存同步队列，请刷新后重试。';
    }else if(!status.textContent){
      status.textContent='游客练习保存在当前浏览器。';
    }
    trigger.disabled=false;
    trigger.addEventListener('click',()=>{message.textContent='';dialog.showModal();});
    $('account-close').addEventListener('click',()=>dialog.close());
    $('account-refresh').disabled=!this.persistent;
    $('account-refresh').addEventListener('click',async()=>{
      await this.synchronize();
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
        location.reload();
      }catch(error){
        message.textContent=error.message;
        buttons.forEach(button=>{button.disabled=false;});
      }
    });
  }

  queueAccountAttempts(transaction,attempts,removeCorrect){
    if(!this.account||!attempts.length)return;
    const outbox=transaction.objectStore(accountOutboxStore);
    const at=Date.now();
    for(const attempt of attempts){
      outbox.add({id:crypto.randomUUID(),bank:this.bank,questionId:attempt.id,option:attempt.option,
        isCorrect:attempt.isCorrect,removeCorrect,at});
    }
    this.queued=true;
  }

  async record(...args){
    await super.record(...args);
    if(this.queued){this.queued=false;void this.synchronize();}
  }

  async changeStudy(change){
    const study=await super.changeStudy(change);
    if(this.queued){this.queued=false;void this.synchronize();}
    return study;
  }

  async reset(){
    if(!this.account)await super.reset();
  }

  synchronize(paint=true){
    if(!this.account||!this.persistent)return Promise.resolve();
    this.syncAgain=true;
    if(this.syncing)return this.syncing;
    this.syncing=this.drainOutbox(paint).finally(()=>{this.syncing=null;});
    return this.syncing;
  }

  async drainOutbox(paint){
    const status=$('account-sync-status');
    try{
      do{
        this.syncAgain=false;
        const pending=await this.transact('readonly',store=>store.getAll(),accountOutboxStore);
        const banks=new Set([this.bank,...pending.map(event=>event.bank)]);
        for(const bank of banks){
          const queue=pending.filter(event=>event.bank===bank);
          if(queue.length>50)this.syncAgain=true;
          const attempts=queue.slice(0,50).map(({id,questionId,option,removeCorrect,at})=>({id,questionId,option,removeCorrect,at}));
          const result=await accountPreviewRequest('sync',{accountId:this.account.id,bank,cursor:this.cursors.get(bank)||0,attempts});
          const complete=await this.mergeAccountRecords(bank,result,paint);
          if(complete)this.cursors.set(bank,result.cursor);
          else this.syncAgain=true;
        }
      }while(this.syncAgain);
      status.textContent='答题记录与错题已同步。';
    }catch(error){
      status.textContent=[401,409].includes(error.status)?error.message:'同步暂未完成，作答已保存在此浏览器。';
    }
  }

  async mergeAccountRecords(bank,result,paint){
    if(!result.accepted.length&&!result.records.length)return true;
    const accepted=new Set(result.accepted);
    const current=bank===this.bank;
    const merged=[];
    let complete=true;
    await this.transact('readwrite',(store,transaction)=>{
      const outbox=transaction.objectStore(accountOutboxStore);
      const pending=outbox.getAll();
      pending.onsuccess=()=>{
        const outstanding=new Set();
        for(const event of pending.result){
          if(accepted.has(event.id))outbox.delete(event.id);
          else if(event.bank===bank)outstanding.add(event.questionId);
        }
        for(const record of result.records){
          // Let queued replies settle before replacing their optimistic local counts.
          if(outstanding.has(record.id)){complete=false;continue;}
          const saved=store.get(record.id);
          saved.onsuccess=()=>{
            if((saved.result?.attempts||0)>record.attempts)return;
            store.put(record);
            merged.push(record);
          };
        }
      };
    },[bankStores[bank],accountOutboxStore]);
    if(current){
      for(const record of merged){
        if((this.records.get(record.id)?.attempts||0)>record.attempts)continue;
        this.records.set(record.id,record);
        if(paint)this.onChange(record.id);
      }
    }
    for(const record of merged)this.channel?.postMessage({bank,generation:0,record});
    return complete;
  }
}
