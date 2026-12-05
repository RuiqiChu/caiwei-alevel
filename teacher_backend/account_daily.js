function createAccountDailySync(progress) {
  let cursor=0;
  let version=0;
  let pending=Promise.resolve();

  function enqueue(task){
    const next=pending.then(task);
    pending=next.catch(()=>{});
    return next;
  }

  async function pull(){
    let result;
    do{
      result=await accountPreviewRequest(`daily?cursor=${cursor}`);
      const {history,plans,repairs}=result.settings;
      await progress.transact('readwrite',store=>{
        store.put({id:dailySettingsId,history,plans});
        const days={...result.days};
        const used=Object.fromEntries(Object.entries(repairs).map(([target,source])=>[source,target]));
        for(const day of new Set([...Object.keys(days),...Object.keys(repairs),...Object.keys(used)])){
          const read=store.get(day);
          read.onsuccess=()=>{
            const row={...read.result,id:day,questions:{...read.result?.questions,...days[day]}};
            if(repairs[day])row.repairedFrom=repairs[day];
            if(used[day])row.usedFor=used[day];
            store.put(row);
          };
        }
      },dailyStore);
      cursor=result.cursor;
      version=result.version;
    }while(result.more);
    progress.notifyDailyChange();
  }

  async function change(edit){
    await progress.synchronize();
    return enqueue(async()=>{
      await pull();
      const existing=await progress.transact('readonly',store=>store.getAll(),dailyStore);
      const rows=edit(readDailyRows(existing),dailyToday());
      const settings=rows.find(row=>row.id===dailySettingsId);
      const target=rows.find(row=>row.repairedFrom);
      const payload=settings
        ? {version,action:'settings',history:settings.history,plans:settings.plans}
        : {version,action:'repair',target:target.id,source:target.repairedFrom};
      try{await accountPreviewRequest('daily',payload);}
      catch(error){if(error.status===409)await pull();throw error;}
      await pull();
    });
  }

  return {pull:()=>enqueue(pull),change};
}
