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
      const result=await readAccountSession();
      this.account=result.account;
      if(this.account)this.name+=':account:'+this.account.id;
    }catch{
      $('account-sync-status').textContent='暂时无法读取账号状态。';
    }
    await super.open();
    mountAccountUi(this);
    if(this.account&&this.persistent){
      await this.synchronize(false);
      window.addEventListener('focus',()=>void this.synchronize());
      window.addEventListener('online',()=>void this.synchronize());
      setInterval(()=>{if(!document.hidden)void this.synchronize();},12000);
    }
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
