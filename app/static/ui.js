const b=document.getElementById('collapse');if(b)b.addEventListener('click',()=>document.body.classList.toggle('collapsed'));
const cf=document.getElementById('case-form');if(cf){const agency=cf.elements.agency_id,aoj=cf.elements.aoj,hint=document.getElementById('reference-hint'),reason=cf.elements.reason,rf=document.getElementById('reason-field');function sync(){const internal=agency.selectedOptions[0]?.dataset.internal;aoj.required=internal==='no'&&cf.dataset.externalRequired==='yes';hint.textContent=aoj.required?'* Required for outside agencies':internal==='yes'&&cf.dataset.internalAllowed==='no'?'Not applicable to internal cases':'Optional';if(reason){const status=cf.elements.status.value,old=cf.dataset.originalStatus;const needed=cf.elements.fpr.value.trim()!==cf.dataset.originalFpr||cf.elements.primary_examiner_id.value!==cf.dataset.originalExaminer||(status!==old&&(status==='Cancelled'||old==='Cancelled'||old==='Closed'));reason.required=needed;rf.hidden=!needed&&!reason.value;}}cf.addEventListener('change',sync);cf.elements.fpr.addEventListener('input',sync);sync();}
const ef=document.getElementById('evidence-form');if(ef){const type=ef.querySelector('select[name=type_id]'),physical=ef.querySelector('select[name=physical]'),map=JSON.parse(ef.dataset.fieldMap),digital=JSON.parse(ef.dataset.digital),flexible=JSON.parse(ef.dataset.flexible),section=document.getElementById('physical-section'),reason=document.getElementById('evidence-reason');function syncEvidence(){const label=type.selectedOptions[0]?.dataset.label;if(ef.dataset.edit!=='yes'&&label){if(digital.includes(label))physical.value='Digital only';else if(!flexible.includes(label))physical.value='Physical';}const choice=document.getElementById('evidence-form-choice');if(choice)choice.hidden=Boolean(label)&&!flexible.includes(label);const isPhysical=physical.value==='Physical';section.hidden=!isPhysical;section.querySelectorAll('input,select,textarea').forEach(x=>x.disabled=!isPhysical);const keys=map[type.value]?.[physical.value]||[];ef.querySelectorAll('[data-tech]').forEach(x=>{const show=keys.includes(x.dataset.tech);x.hidden=!show;x.querySelectorAll('input,select,textarea').forEach(y=>y.disabled=!show);});if(reason){const needed=ef.elements.examiner_id.value!==ef.dataset.originalExaminer;reason.hidden=!needed&&!ef.elements.reason.value;ef.elements.reason.required=needed;}}ef.addEventListener('change',syncEvidence);syncEvidence();}
if(ef&&ef.elements.submission_revision){const keys=['received','receiver_id','examiner_id','legal_process','legal_reference'];function syncOverrides(){for(const k of keys){const toggle=ef.elements['override_'+k],field=ef.elements[k];if(toggle&&field){field.disabled=!toggle.checked;}}}ef.addEventListener('change',syncOverrides);syncOverrides();}

if(ef&&ef.elements.storage_id&&ef.elements.rack_slot){const storage=ef.elements.storage_id,slot=ef.elements.rack_slot,wrap=document.getElementById('rack-slot-field');function syncRack(){const show=ef.querySelector('select[name=physical]').value==='Physical'&&storage.selectedOptions[0]?.textContent.trim()==='Power / Preservation Rack';wrap.hidden=!show;slot.disabled=!show;slot.required=show;const b=document.getElementById('save-and-photo');if(b)b.hidden=ef.querySelector('select[name=physical]').value!=='Physical';}ef.addEventListener('change',syncRack);syncRack();}
const ap=document.getElementById('attachment-panel');
if(ap){
 const $=id=>document.getElementById(id),isPhoto=ap.dataset.photo==='yes',desc=$('attachment-description'),custom=$('custom-description'),file=$('attachment-file'),save=$('save-attachment'),discard=$('discard-attachment'),msg=$('attachment-message'),preview=$('attachment-preview');
 let pending=null,source='',name='',stream=null,previewUrl=null,queue=[],busy=false,cameraStarting=false;
 const refreshButton=$('refresh-attachments'),review=$('attachment-review');
 let uncertain=null,confirmed=null,reviewed=false,uploadId=null;
 function newUploadId(){
  // One in-memory key per reviewed selection, never based on image content.
  if(window.crypto?.randomUUID)return window.crypto.randomUUID();
  const bytes=window.crypto.getRandomValues(new Uint8Array(16));
  bytes[6]=(bytes[6]&15)|64;
  bytes[8]=(bytes[8]&63)|128;
  return Array.from(bytes,(v,i)=>([4,6,8,10].includes(i)?'-':'')+v.toString(16).padStart(2,'0')).join('');
 }
 const locked=()=>busy||Boolean(uncertain||confirmed);
 window.addEventListener('beforeunload',event=>{
  if(!pending)return;
  event.preventDefault();
  event.returnValue='';
 });
 function say(text,error=false){
  msg.textContent=text;
  msg.classList.toggle('error-message',error);
  if(error)msg.focus();
 }
 function syncButtons(){
  save.disabled=discard.disabled=locked()||!pending;
  file.disabled=desc.disabled=custom.disabled=locked();
  refreshButton.disabled=busy;
  review.hidden=busy||!uncertain||!reviewed;
  for(const id of ['document-source','paste-photo']){
   const el=$(id);
   if(el)el.disabled=locked();
  }
  const cap=$('capture-photo');
  if(cap)cap.disabled=locked()||!stream||cameraStarting;
 }
 function reset(){pending=null;uploadId=null;file.value='';$('attachment-selection').textContent='';if(previewUrl){URL.revokeObjectURL(previewUrl);previewUrl=null;}if(preview){preview.hidden=true;preview.removeAttribute('src');}syncButtons();}
 function selectBlob(blob,src,filename){if(!blob||locked())return false;if(isPhoto&&!['image/jpeg','image/png'].includes(blob.type)&&!(blob.type===''&&/\.(jpe?g|png)$/i.test(filename))){say('Choose a JPEG or PNG image.',true);return false;}if(!isPhoto&&blob.type!=='application/pdf'&&!/\.pdf$/i.test(filename)){say('Choose a PDF document.',true);return false;}reset();pending=blob;source=src;name=filename;if(isPhoto)desc.value='';custom.value='';$('custom-description-wrap').hidden=true;$('attachment-selection').textContent=filename+' — '+Math.ceil(blob.size/1024)+' KiB'+(queue.length?' · '+queue.length+' additional file(s) queued':'');if(preview){previewUrl=URL.createObjectURL(blob);preview.src=previewUrl;preview.hidden=false;}syncButtons();say(desc.value?'Selection ready. Review the category before saving.':'Selection ready. Choose a description and save.');return true;}
 function advance(){if(!isPhoto&&pending&&queue.length)desc.value='';reset();while(queue.length){const next=queue.shift();if(selectBlob(next,isPhoto?'Upload':$('document-source').value,next.name))return;}syncButtons();}
 function chooseFiles(files){if(locked())return;const next=Array.from(files);if(!next.length)return;if(pending&&!window.confirm('Replace the current unsaved selection and queued files?')){file.value='';return;}queue=isPhoto?next.slice(0,1):next;advance();}
 desc.addEventListener('change',()=>{$('custom-description-wrap').hidden=desc.value!=='Other - Custom Description';});file.addEventListener('change',()=>chooseFiles(file.files));discard.addEventListener('click',()=>{advance();say(pending?'Previous unsaved selection discarded; review the next file.':'Unsaved selection discarded.');});
 const drop=$('attachment-drop');document.addEventListener('dragover',e=>{if(e.dataTransfer?.types.includes('Files'))e.preventDefault();});document.addEventListener('drop',e=>{if(e.dataTransfer?.types.includes('Files'))e.preventDefault();});for(const event of ['dragenter','dragover'])drop.addEventListener(event,e=>{e.preventDefault();if(!locked())drop.classList.add('dragover');});for(const event of ['dragleave','drop'])drop.addEventListener(event,e=>{e.preventDefault();drop.classList.remove('dragover');});drop.addEventListener('drop',e=>chooseFiles(e.dataTransfer.files));
 const validId=value=>typeof value==='string'&&/^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/.test(value);
 const validHash=value=>typeof value==='string'&&/^[0-9a-f]{64}$/.test(value);
 function galleryRows(section){
  const rows=new Map();
  for(const row of section.querySelectorAll('[data-attachment-id]')){
   const id=row.dataset.attachmentId;
   if(!validId(id)||!validHash(row.dataset.sha256)||rows.has(id))throw Error('Invalid gallery entry');
   rows.set(id,row);
  }
  return rows;
 }
 async function refresh(){
  const response=await fetch(ap.dataset.url+'?fragment=true',{
   credentials:'same-origin',cache:'no-store',redirect:'error',signal:AbortSignal.timeout(30000)
  });
  if(response.status!==200)throw Error('Gallery unavailable');
  const doc=new DOMParser().parseFromString(await response.text(),'text/html');
  const updated=doc.getElementById('stored-attachments'),current=$('stored-attachments');
  if(!updated||!current||updated.dataset.galleryUrl!==ap.dataset.url
     ||doc.body.children.length!==1||doc.body.firstElementChild!==updated
     ||!updated.lastElementChild?.hasAttribute('data-gallery-end'))
   throw Error('Unexpected gallery');
  const rows=galleryRows(updated);
  if(updated.dataset.galleryCount!==String(rows.size))throw Error('Incomplete gallery');
  // Gallery originals are retained, including those later superseded.
  for(const [id,row] of galleryRows(current)){
   if(rows.get(id)?.dataset.sha256!==row.dataset.sha256)throw Error('Gallery lost a stored original');
  }
  if(confirmed&&rows.get(confirmed.id)?.dataset.sha256!==confirmed.sha256)
   throw Error('Receipt could not be verified');
  let matches=0;
  if(uncertain?.hash){
   for(const row of rows.values()){
    if(row.dataset.sha256!==uncertain.hash)continue;
    matches++;
    const details=row.querySelector('details');
    if(details)details.open=true;
   }
  }
  current.replaceWith(document.importNode(updated,true));
  return matches;
 }
 async function reconcile(){
  busy=true;
  reviewed=false;
  syncButtons();
  say((uncertain?.reason||'')+'Checking stored attachments…');
  try{
   const matches=await refresh();
   if(confirmed){
    const replayed=confirmed.replayed===true;
    confirmed=null;
    busy=false;
    advance();
    say((replayed?'Earlier save verified. No duplicate was created.':'Saved and verified in the gallery.')+
      (pending?' Review the next selected file.':''));
   }else if(uncertain){
    reviewed=true;
    const finding=matches?'A file matches. Check its name, source, category and time. If this is your save, choose Continue without resending. ':
     uncertain.hash?'No match in the gallery yet. ':'Check the file details in the gallery. ';
    say(uncertain.reason+finding+'Retry only after confirming the save did not complete. Use this selection. Selecting the file again starts a new upload.',true);
   }else say('Stored attachments refreshed.');
  }catch{
   if(confirmed)say('Save confirmed (ID '+confirmed.id+'). The gallery could not verify this record. Refresh the gallery. Do not upload again.',true);
   else say((uncertain?.reason||'')+'Could not refresh the gallery. Check the connection and sign-in, then use Refresh gallery.'+
    (uncertain?' Do not upload again.':''),true);
  }finally{
   busy=false;
   syncButtons();
  }
 }
 async function checkUnconfirmed(hash,reason){
  // Only a verified receipt can clear a selection. A gallery match by itself
  // might be an earlier upload. Recheck once, never automatically resend.
  uncertain={hash,reason:reason+' Keep this tab open. '};
  await reconcile();
 }
 refreshButton.addEventListener('click',()=>{if(!busy)reconcile();});
 $('leave-attachment').addEventListener('click',()=>{
  if(busy||!uncertain||!reviewed)return;
  uncertain=null;
  advance();
  say('Selection cleared without resending. No stored file was changed.'+(pending?' Review the next selected file.':''));
 });
 $('retry-attachment').addEventListener('click',()=>{
  if(busy||!uncertain||!reviewed)return;
  uncertain=null;
  syncButtons();
  say('Retry enabled. Save only if you verified that the first attempt did not complete.',true);
 });
 if(isPhoto){
  const video=$('camera-preview'),list=$('camera-list'),capture=$('capture-photo'),stop=$('stop-camera'),start=$('start-camera'),cammsg=$('camera-message');
  const cameraKey='dfl.preferredCamera';let preferred='';try{preferred=localStorage.getItem(cameraKey)||'';}catch(e){}
  function cameraStatus(text,error=false){cammsg.textContent=text;cammsg.classList.toggle('error-message',error);}
  function stopStream(){if(stream)stream.getTracks().forEach(t=>t.stop());stream=null;video.srcObject=null;capture.disabled=true;stop.disabled=true;$('camera-resolution').textContent='';cameraStatus('Camera stopped.');}
  async function populate(){if(!navigator.mediaDevices?.enumerateDevices)return;const devices=await navigator.mediaDevices.enumerateDevices();const id=stream?.getVideoTracks()[0]?.getSettings().deviceId||list.value||preferred;list.replaceChildren(new Option('Default camera',''));for(const d of devices.filter(d=>d.kind==='videoinput'))list.add(new Option(d.label||'Camera '+list.options.length,d.deviceId));if([...list.options].some(o=>o.value===id))list.value=id;}
  populate().catch(()=>{});
  start.addEventListener('click',async()=>{if(cameraStarting)return;cameraStarting=true;start.disabled=true;try{const id=list.value;stopStream();cameraStatus('Initializing camera…');if(!navigator.mediaDevices?.getUserMedia)throw Error('Camera access requires trusted HTTPS and browser permission');const settings={width:{ideal:3840},height:{ideal:2160}};if(id)settings.deviceId={exact:id};try{stream=await navigator.mediaDevices.getUserMedia({video:settings,audio:false});}catch(e){if(id&&['NotFoundError','OverconstrainedError'].includes(e.name)){delete settings.deviceId;stream=await navigator.mediaDevices.getUserMedia({video:settings,audio:false});}else throw e;}video.srcObject=stream;await video.play();const track=stream.getVideoTracks()[0];await populate();list.value=track.getSettings().deviceId||'';preferred=list.value;try{localStorage.setItem(cameraKey,preferred);}catch(e){}track.addEventListener('ended',()=>{stopStream();cameraStatus('Camera disconnected or access ended.',true);},{once:true});stop.disabled=false;$('camera-resolution').textContent=video.videoWidth+' × '+video.videoHeight;cameraStatus('Camera active — '+(track.label||'video stream ready'));}catch(e){stopStream();let text=e.message||e.name;if(e.name==='NotReadableError'||e.name==='AbortError')text='Camera may be in use by another application. Close IPEVO Visualizer, then retry.';else if(e.name==='NotAllowedError')text='Camera permission denied. Review Chrome site permissions and Windows camera access.';else if(e.name==='NotFoundError')text='No camera found. Check the USB connection.';cameraStatus(text,true);}finally{cameraStarting=false;start.disabled=false;syncButtons();}});
  stop.addEventListener('click',stopStream);
  capture.addEventListener('click',()=>{if(locked()||!video.videoWidth)return;const canvas=document.createElement('canvas');canvas.width=video.videoWidth;canvas.height=video.videoHeight;canvas.getContext('2d').drawImage(video,0,0);queue=[];canvas.toBlob(b=>selectBlob(b,'Camera','camera-capture.jpg'),'image/jpeg',0.95);});
  document.addEventListener('paste',e=>{if(locked())return;for(const item of e.clipboardData?.items||[]){if(['image/png','image/jpeg'].includes(item.type)){e.preventDefault();queue=[];selectBlob(item.getAsFile(),'Clipboard',item.type==='image/png'?'clipboard.png':'clipboard.jpg');break;}}});
  $('paste-photo').addEventListener('click',async()=>{if(locked())return;try{if(!navigator.clipboard?.read)throw Error('Clipboard button unavailable. Click the page and press Ctrl+V.');const entries=await navigator.clipboard.read();for(const entry of entries){const type=entry.types.find(t=>['image/png','image/jpeg'].includes(t));if(type){queue=[];selectBlob(await entry.getType(type),'Clipboard',type==='image/png'?'clipboard.png':'clipboard.jpg');return;}}throw Error('No JPEG or PNG image on clipboard. Copy an image first.');}catch(e){if(!locked())say(e.message+' You can also press Ctrl+V.',true);}});
  window.addEventListener('pagehide',stopStream);
 }
 save.addEventListener('click',async()=>{
  if(!pending||locked())return;
  const label=desc.value==='Other - Custom Description'?custom.value.trim():desc.value;
  if(!label){say('Select or enter a description.',true);return;}
  if(!pending.size||pending.size>(isPhoto?10:20)*1024*1024){
   say('Choose a nonempty '+(isPhoto?'photograph up to 10 MiB.':'document up to 20 MiB.'),true);
   return;
  }
  busy=true;
  syncButtons();
  say('Checking the selected file…');
  let hash=null,started=false;
  try{
   if(window.crypto?.subtle){
    const bytes=await crypto.subtle.digest('SHA-256',await pending.arrayBuffer());
    hash=Array.from(new Uint8Array(bytes),v=>v.toString(16).padStart(2,'0')).join('');
   }
   const headers={'Content-Type':'application/octet-stream','X-DFL-CSRF':ap.dataset.csrf,
    'X-DFL-Description':encodeURIComponent(label),'X-DFL-Source':encodeURIComponent(isPhoto?source:$('document-source').value),
    'X-DFL-Filename':encodeURIComponent(name)};
   if(!uploadId)uploadId=newUploadId();
   headers['X-DFL-Upload-ID']=uploadId;
   if(hash)headers['X-DFL-SHA256']=hash;
   const signal=AbortSignal.timeout(120000);
   say('Saving original bytes and verifying hash…');
   started=true;
   const response=await fetch(ap.dataset.url,{
    method:'POST',credentials:'same-origin',redirect:'error',headers,body:pending,signal
   });
   if(!response.ok&&response.headers.get('X-DFL-Storage')==='check'){
    await checkUnconfirmed(hash,'Case storage needs attention. Ask a manager to check this case folder and its evidence year in another tab before retrying.');
    return;
   }
   if(response.status===409||response.status===503){
    await checkUnconfirmed(hash,response.status===409?
     'Upload conflict. Check the submission status and any partial files with a manager.':
     'The service could not confirm the save. Check for partial files with a manager.');
    return;
   }
   const rejection={
    400:'Check the selected format, category and filename.',
    403:'Check your sign-in and permissions.',
    404:'Check the submission and selected item.',
    413:'Check the file size and the 100 MiB submission limit.',
    422:'The received file differs from your selection. Review the original before trying again.'
   }[response.status];
   if(rejection){say('Upload rejected (HTTP '+response.status+'). '+rejection,true);return;}
   if(response.status!==201&&response.status!==200)throw Error('Unexpected upload status');
   const receipt=await response.json(),replay=response.status===200;
   if(!validId(receipt?.id)||!validHash(receipt.sha256)||(hash&&receipt.sha256!==hash)
      ||receipt.upload_id!==uploadId||replay!==(receipt.replayed===true)
      ||(!replay&&galleryRows($('stored-attachments')).has(receipt.id)))throw Error('Invalid receipt');
   confirmed=receipt;
   await reconcile();
  }catch{
   if(started){
    await checkUnconfirmed(hash,'Save status is unknown. A save may still complete.');
   }else say('The file or its details could not be read. Nothing was sent.',true);
  }finally{
   busy=false;
   syncButtons();
  }
 });
 syncButtons();
}
const scopeForm=document.getElementById('scope-form');if(scopeForm){
 const el=scopeForm.elements,cats=document.getElementById('scope-categories'),dates=document.getElementById('scope-dates');
 function syncScope(){const boxes=[...cats.querySelectorAll('input[type=checkbox]')];document.getElementById('scope-count').textContent=boxes.filter(x=>x.checked).length+' / '+boxes.length+' selected';scopeForm.querySelectorAll('.scope-exception').forEach(row=>{const selected=el['cat_'+row.dataset.cat].checked;const values=[...row.querySelectorAll('input,textarea')];const nonempty=values.some(v=>v.value.trim());row.hidden=!nonempty&&row.dataset.open!=='yes';values.forEach(v=>v.disabled=row.hidden);if(!selected&&!nonempty){row.hidden=true;row.dataset.open='';values.forEach(v=>v.disabled=true);}});const actions=document.getElementById('exception-actions');actions.replaceChildren();boxes.forEach((b,i)=>{if(!b.checked)return;const row=scopeForm.querySelector('.scope-exception[data-cat="'+i+'"]');if(!row.hidden)return;const btn=document.createElement('button');btn.type='button';btn.textContent='Add exception: '+b.parentElement.textContent.trim();btn.onclick=()=>{row.dataset.open='yes';syncScope();row.querySelector('input').focus();};actions.append(btn);});dates.hidden=el.temporal.value!=='Specified';dates.querySelectorAll('input,select,button').forEach(x=>x.disabled=dates.hidden);}
 document.getElementById('scope-add-all')?.addEventListener('click',()=>{
   for(const box of cats.querySelectorAll('input[type=checkbox]:enabled'))box.checked=true;
   syncScope();
 });
 scopeForm.addEventListener('change',syncScope);syncScope();const reasonChoice=document.getElementById('scope-reason-choice');if(reasonChoice)reasonChoice.addEventListener('change',()=>{el.reason.value=reasonChoice.value==='Other'?'':reasonChoice.value;});
 const calculate=document.getElementById('calculate-range');calculate.addEventListener('click',()=>{const n=Number(el.relative_days.value),anchor=el.relative_anchor.value,rule=el.relative_rule.value,out=document.getElementById('range-message');if(!Number.isInteger(n)||n<1||n>36500||!anchor||!rule){out.textContent='Enter the number of days, fixed reference date and rule.';return;}const end=new Date(anchor+'T00:00:00Z');if(Number.isNaN(end.valueOf())){out.textContent='Invalid date.';return;}if(rule==='Preceding calendar days')end.setUTCDate(end.getUTCDate()-1);const start=new Date(end);start.setUTCDate(start.getUTCDate()-n+1);el.start_date.value=start.toISOString().slice(0,10);el.end_date.value=end.toISOString().slice(0,10);el.start_time.value='';el.end_time.value='';el.start_boundary.value='Inclusive';el.end_boundary.value='Inclusive';el.confirm_relative.checked=false;out.textContent='Calculated fixed inclusive dates: '+el.start_date.value+' to '+el.end_date.value+'. Confirm against the actual wording.';});
}

function bindRackAvailability(form,location){
 const slot=form.elements.rack_slot,button=document.getElementById('refresh-rack'),msg=document.getElementById('rack-message');let checking=false;
 async function refreshRack(){if(checking)return;checking=true;button.disabled=true;msg.textContent='Checking rack…';try{const r=await fetch(form.dataset.rackUrl,{credentials:'same-origin',redirect:'error',cache:'no-store'});if(!r.ok)throw Error();const x=await r.json();if(!Array.isArray(x.slots)||x.slots.length!==25)throw Error();const current=slot.value;for(const row of x.slots){const o=[...slot.options].find(o=>o.value===String(row.number));if(!o)continue;o.disabled=!row.available;o.textContent=String(row.number).padStart(2,'0')+' — '+row.status+(row.available?'':': '+row.case_number+', Item #'+row.item_number);}if(current&&slot.selectedOptions[0]?.disabled){slot.value='';msg.textContent='The previous selection is now unavailable. Select another slot.';}else msg.textContent='Availability refreshed; confirmed again at save.';}catch(e){msg.textContent='Could not refresh. Server checks still apply at save.';}finally{checking=false;button.disabled=false;}}
 button.addEventListener('click',refreshRack);location.addEventListener('change',()=>{
   if(location.selectedOptions[0]?.dataset.rack==='yes'||(form===ef&&!slot.disabled))refreshRack();
 });
}
if(ef&&ef.dataset.rackUrl)bindRackAvailability(ef,ef.elements.storage_id);

const custodyForm=document.getElementById('custody-form');if(custodyForm&&custodyForm.elements.kind){
 const f=custodyForm.elements;
 function syncCustody(){const ack=f.kind.value==='ack';const rack=f.location_id.selectedOptions[0]?.dataset.rack==='yes';document.getElementById('custody-actual').hidden=ack;f.actual_at.disabled=ack;custodyForm.querySelectorAll('[data-custody-destination]').forEach(x=>{const hide=ack||(x.id==='custody-slot'&&!rack);x.hidden=hide;x.querySelectorAll('input,select').forEach(y=>{y.disabled=hide;y.required=!hide&&(y.name!=='location_detail'||f.location_id.selectedOptions[0]?.textContent.trim()==='Other');});});if(!rack)f.rack_slot.value='';}
 custodyForm.addEventListener('change',syncCustody);syncCustody();
}
const printCustody=document.getElementById('print-custody');if(printCustody)printCustody.addEventListener('click',()=>window.print());

// Keep handoff text in this tab only. A pending handoff pauses navigation by filters.
const wbBulk=document.getElementById('whiteboard-bulk');
if(wbBulk){
 const find=id=>document.getElementById(id);
 const filters=find('whiteboard-filters'),all=find('whiteboard-select-all'),auto=find('whiteboard-auto');
 const fields=wbBulk.elements,items=[...wbBulk.querySelectorAll('[name=items]')];
 const details=find('wb-handoff'),message=find('wb-message'),verify=find('wb-verify');
 const receiptKey='dfl-board-receipt',limit=20;
 let timer=null,busy=false,uncertain=false,leaving=false;
 const selected=()=>items.filter(item=>item.checked);
 const pending=()=>busy||uncertain||selected().length>0||Boolean(fields.reason.value||fields.handoff.value||fields.examiner_id.value);
 const storageGet=key=>{try{return sessionStorage.getItem(key);}catch{return null;}};
 auto.checked=storageGet('dfl-whiteboard-refresh')==='yes';
 auto.addEventListener('change',()=>{
  try{sessionStorage.setItem('dfl-whiteboard-refresh',auto.checked?'yes':'no');}catch{}
 });
 try{
  const last=JSON.parse(storageGet(receiptKey));
  sessionStorage.removeItem(receiptKey);
  if(last&&Number.isInteger(last.changed)&&last.changed>0&&Number.isInteger(last.unchanged)&&
     last.unchanged>=0&&last.changed+last.unchanged<=limit&&Date.now()>=last.time&&Date.now()-last.time<15000){
   const info=find('handoff-result');
   info.textContent='Assignment saved. '+last.changed+' reassigned · '+last.unchanged+' unchanged.';
   info.hidden=false;
  }
 }catch{}
 function review(){
  details.open=true;
  details.scrollIntoView({block:'nearest'});
  fields.examiner_id.focus();
 }
 function warn(text){
  details.open=true;
  message.hidden=false;
  message.textContent=text;
  message.focus();
 }
 function update(){
  const picked=selected(),count=picked.length,paused=pending(),locked=busy||uncertain;
  clearTimeout(timer);timer=null;
  for(const control of filters.elements)control.disabled=paused;
  find('wb-paused').hidden=!paused;
  find('wb-review').hidden=!count;
  find('wb-discard').hidden=!paused;
  find('wb-discard').disabled=busy;
  verify.hidden=!uncertain;
  all.disabled=locked||items.length>limit||!items.length;
  all.checked=count>0&&count===items.length;
  all.indeterminate=count>0&&!all.checked;
  find('wb-count').textContent=count+' of '+limit+' selected';
  find('wb-limit').textContent=count===limit?'Selection limit reached. Uncheck an item to choose another.':
    items.length>limit?'More than 20 eligible items on this page. Select individually or narrow the filters.':
    !items.length?'No items available for reassignment.':'';
  for(const item of items){
   item.disabled=locked||(!item.checked&&count>=limit);
   item.closest('tr').classList.toggle('wb-selected',item.checked);
  }
  const to=fields.examiner_id.value;
  const unchanged=picked.filter(item=>item.dataset.owner===to).length;
  const changed=count-unchanged;
  const list=find('wb-list');
  list.replaceChildren();
  for(const item of picked){
   const li=document.createElement('li'),remove=document.createElement('button');
   li.textContent=item.dataset.summary+(item.dataset.owner===to?' · Unchanged':'');
   remove.type='button';remove.textContent='Remove';remove.disabled=locked;
   remove.setAttribute('aria-label','Remove '+item.dataset.summary);
   remove.addEventListener('click',()=>{
    item.checked=false;update();fields.examiner_id.focus();
   });
   li.append(remove);list.append(li);
  }
  find('wb-effect').textContent=!count?'Select at least one item above.':!to?'Choose the receiving examiner.':
   !changed?'This examiner already has every selected item. Choose another examiner or change the selection.':
   changed+' to reassign · '+unchanged+' unchanged. Only reassigned items will include your notes.';
  for(const input of [fields.reason,fields.handoff])input.readOnly=locked;
  fields.examiner_id.disabled=locked;
  find('wb-submit').disabled=locked||!changed||!to||count>limit;
  if(!locked){message.textContent='';message.hidden=true;}
 }
 all.addEventListener('change',()=>{
  if(!all.disabled)for(const item of items)item.checked=all.checked;
  update();
 });
 find('wb-review').addEventListener('click',review);
 find('wb-discard').addEventListener('click',()=>{
  if(busy||!confirm('Clear this selection and unsaved handoff text? Saved assignments will stay unchanged.'))return;
  wbBulk.reset();uncertain=false;details.open=false;update();
 });
 wbBulk.addEventListener('input',e=>{if(e.target!==all)update();});
 filters.addEventListener('submit',e=>{if(pending())e.preventDefault();});
 filters.addEventListener('change',e=>{
  if(e.target.tagName==='SELECT'&&!pending()){
   clearTimeout(timer);timer=null;filters.requestSubmit();
  }
 });
 filters.elements.q.addEventListener('input',()=>{
  clearTimeout(timer);
  timer=setTimeout(()=>{timer=null;if(!pending())filters.requestSubmit();},500);
 });
 window.addEventListener('beforeunload',e=>{
  if(!leaving&&pending()){e.preventDefault();e.returnValue=true;}
 });
 window.addEventListener('pageshow',e=>{
  if(e.persisted&&leaving)location.reload();
 });
 setInterval(()=>{
  if(auto.checked&&!timer&&!pending()&&!document.hidden&&!details.open&&
      !['INPUT','SELECT','TEXTAREA'].includes(document.activeElement?.tagName))location.reload();
 },30000);
 wbBulk.addEventListener('submit',async e=>{
  e.preventDefault();
  if(uncertain||busy)return;
  const picked=selected(),count=picked.length;
  const changed=picked.filter(item=>item.dataset.owner!==fields.examiner_id.value).length;
  if(!changed||count>limit||!fields.reason.value.trim()){update();return;}
  const data=new FormData(wbBulk);
  busy=true;update();message.hidden=false;message.textContent='Saving assignments…';
  const controller=new AbortController(),stop=setTimeout(()=>controller.abort(),30000);
  try{
   const response=await fetch(wbBulk.action,{method:'POST',body:data,headers:{Accept:'application/json'},
    signal:controller.signal,credentials:'same-origin',redirect:'manual'});
   if([400,403,404,409,422].includes(response.status)){
    busy=false;update();
    if([404,409].includes(response.status))verify.hidden=false;
    warn(response.status===409?'The selection changed or the case closed. No assignments saved. Check current assignments before trying again.':
     response.status===403?'Your session needs review. No assignments saved.':
      'No assignments saved. Check the selection, recipient and reason.');
    return;
   }
   if(response.status!==200)throw Error();
   const result=await response.json();
   if(result.changed!==changed||result.unchanged!==count-changed)throw Error();
   try{sessionStorage.setItem(receiptKey,JSON.stringify({changed,unchanged:count-changed,time:Date.now()}));}catch{}
   leaving=true;wbBulk.reset();
   const next=new URL(location.href);
   next.searchParams.delete('saved');next.hash='';
   location.replace(next.href);
  }catch{
   busy=false;uncertain=true;update();
   warn('Save status unknown. Check current assignments and inbox history in a new tab before clearing this handoff. Do not send it again until reconciled.');
  }finally{clearTimeout(stop);}
 });
 update();
}

const wbFull=document.getElementById('whiteboard-fullscreen');if(wbFull)wbFull.addEventListener('click',()=>{if(document.fullscreenElement)document.exitFullscreen().catch(()=>{});else document.documentElement.requestFullscreen().catch(()=>{});});
function locationFields(f){const loc=f.querySelector('.location-select');if(!loc)return;const rack=f.querySelector('[data-rack-field]');const on=loc.selectedOptions[0]?.dataset.rack==='yes'&&!loc.disabled;if(rack){rack.hidden=!on;const el=rack.querySelector('select');el.disabled=!on;el.required=on;if(!on)el.value='';}}
const wbEdit=document.getElementById('whiteboard-edit');if(wbEdit){wbEdit.addEventListener('change',()=>locationFields(wbEdit));locationFields(wbEdit);}
const boundary=document.getElementById('boundary-form');if(boundary){const f=boundary.elements;function syncBoundary(changed){const isIn=f.direction.value==='IN';if(changed){const actor=f.transferred_from.dataset.actor;f.transferred_from.value=isIn?'':actor;f.transferred_to.value=isIn?actor:'';f.reason.value='';}for(const o of f.reason.options){o.hidden=!!o.dataset.direction&&o.dataset.direction!==f.direction.value;o.disabled=o.hidden;}for(const el of boundary.querySelectorAll('[data-return-field]')){el.hidden=!isIn;for(const x of el.querySelectorAll('input,select')){x.disabled=!isIn;x.required=isIn&&x.name==='location_id';}}const other=boundary.querySelector('[data-other-reason]');other.hidden=f.reason.value!=='Other';f.other_reason.disabled=other.hidden;f.other_reason.required=!other.hidden;locationFields(boundary);}boundary.addEventListener('change',e=>{
  if(e.target.name==='items'){
    f.confirm.checked=false;
    const chosen=[...boundary.querySelectorAll('[name=items]:checked')];
    if(chosen.length===1){
      const d=chosen[0].dataset;
      const dir=d.outside==='1'?'IN':'OUT';
      if(f.direction.value!==dir){ f.direction.value=dir; syncBoundary(true); }
      if(dir==='IN'){
        f.transferred_from.value=d.origin;
        const reason='Returned from Outside Laboratory';
        f.reason.value=d.lab==='1'&&[...f.reason.options].some(o=>o.value===reason&&!o.disabled)?reason:'';
      }
    }
  }
  syncBoundary(e.target===f.direction);
});
syncBoundary(false);
if(boundary.dataset.rackUrl)bindRackAvailability(boundary,f.location_id);
}

if (boundary) {
    const message = boundary.querySelector('[data-selection-error]');
    const items = [...boundary.querySelectorAll('input[name="items"]')];
    boundary.addEventListener('submit', (event) => {
        if (items.some(item => item.checked)) return;
        event.preventDefault();
        message.textContent = `No evidence items selected. Check at least one evidence item before recording the ${boundary.elements.direction.value} transaction.`;
        items[0]?.focus();
    });
    boundary.addEventListener('change', (event) => {
        if (event.target.name === 'items' || event.target.name === 'direction') message.textContent = '';
    });
}

for (const form of document.querySelectorAll('[data-acquisition-outcome]')) {
    const result = form.elements.result;
    const completion = form.elements.completed;
    function syncCompletion() {
        completion.required = result.value !== 'In progress';
        const storage = form.querySelector('[data-return-storage]');
        if (storage) {
            storage.hidden = !completion.required;
            form.elements.return_storage.disabled = storage.hidden;
            form.elements.return_storage.required = !storage.hidden;
            form.elements.location_detail.disabled = storage.hidden;
            form.elements.location_detail.required = !storage.hidden && form.elements.return_storage.value === 'Other';
        }
    }
    form.elements.return_storage?.addEventListener('change', syncCompletion);
    result.addEventListener('change', syncCompletion);
    syncCompletion();
}

for (const button of document.querySelectorAll('[data-bench-timestamp]')) {
    button.addEventListener('click', () => {
        const field = button.form.elements.text;
        const stamp = new Intl.DateTimeFormat('en-US', {
            timeZone: document.documentElement.dataset.zone,
            year: 'numeric', month: '2-digit', day: '2-digit',
            hour: '2-digit', minute: '2-digit', second: '2-digit', hourCycle: 'h23'
        }).format(new Date()).replace(',', '');
        field.setRangeText(stamp + ' ' + document.documentElement.dataset.zoneLabel + ' ', field.selectionStart, field.selectionEnd, 'end');
        field.focus();
    });
}
const printBench = document.querySelector('[data-print-bench], [data-print-summary]');
if (printBench) printBench.addEventListener('click', () => window.print());

for (const form of document.querySelectorAll('[data-screenshot-note]')) {
    const input = form.elements.images;
    const list = form.querySelector('[data-screenshot-list]');
    const message = form.querySelector('[data-screenshot-error]');
    const save = form.querySelector('button[type="submit"], button:not([type])');

    function report(text) {
        message.textContent = text;
        message.hidden = !text;
    }
    function preview() {
        list.replaceChildren();
        for (const file of input.files) {
            const entry = document.createElement('li');
            entry.textContent = file.name;
            list.append(entry);
        }
        list.hidden = !input.files.length;
    }
    input.addEventListener('change', preview);
    form.elements.text.addEventListener('paste', (event) => {
        if(input.disabled){event.preventDefault();return;}
        const images = [...(event.clipboardData?.files || [])]
            .filter(file => ['image/png', 'image/jpeg'].includes(file.type));
        if (!images.length) return;
        event.preventDefault();
        if (input.files.length + images.length > 6) {
            report('You can attach up to six screenshots per note.');
            return;
        }
        const selection = new DataTransfer();
        for (const file of [...input.files, ...images]) selection.items.add(file);
        input.files = selection.files;
        report('');
        preview();state();
    });
    const stamp=form.querySelector('[data-bench-timestamp]');
    const status=document.createElement('p');
    status.className='muted';status.setAttribute('role','status');
    const review=document.createElement('a');
    review.href=form.action;review.target='_blank';review.rel='noopener';
    review.textContent='Review the saved chronology in a new tab';
    const clear=document.createElement('button');
    clear.type='button';clear.textContent='Discard unsaved entry';
    const actions=form.querySelector('.actions');
    actions.before(status);
    actions.append(clear,review);
    let saving=false,unconfirmed=false,leaving=false;
    const initialSaveLabel=save.textContent;
    const dirty=()=>Boolean(form.elements.text.value||form.elements.tag.value||
                            form.elements.include_fer?.checked||input.files.length);
    function state(){
        const lock=saving||unconfirmed;
        form.elements.text.readOnly=lock;
        form.elements.tag.readOnly=lock;
        if(form.elements.include_fer)form.elements.include_fer.disabled=lock;
        if(stamp)stamp.disabled=lock;
        input.disabled=lock;
        save.disabled=saving;
        save.textContent=saving?'Checking save…':unconfirmed?'Retry unchanged entry':initialSaveLabel;
        clear.hidden=!dirty()||saving;
        review.hidden=!unconfirmed;
        status.hidden=!dirty()&&!saving;
        status.textContent=saving?'Saving this entry…':unconfirmed?'Save unconfirmed. Keep this tab open.':
            'Unsaved entry · Text and screenshots are held only in this tab.';
    }
    clear.addEventListener('click',()=>{
        if(saving||!confirm('Discard this draft and its selected screenshots? Already saved notes will stay in the chronology.'))return;
        if(unconfirmed){
            // A new selection needs a fresh server-issued UUID. Never recycle an uncertain one.
            leaving=true;window.location.reload();return;
        }
        form.elements.text.value='';form.elements.tag.value='';input.value='';
        if(form.elements.include_fer)form.elements.include_fer.checked=false;
        preview();report('');state();
    });
    form.addEventListener('input',state);
    form.addEventListener('change',state);
    stamp?.addEventListener('click',state);
    window.addEventListener('beforeunload',event=>{
        if(!leaving&&(saving||unconfirmed||dirty())){
            event.preventDefault();event.returnValue=true;
        }
    });
    window.addEventListener('pageshow',event=>{
        if(event.persisted&&leaving)window.location.reload();
    });
    state();
    form.addEventListener('submit', async event=>{
        event.preventDefault();
        if(saving||leaving)return;
        const files=[...input.files];
        const total=files.reduce((size,file)=>size+file.size,0);
        if(files.some(file=>!file.size||!file.name||Array.from(file.name).length>200)){
            report('Choose nonempty screenshots with filenames up to 200 characters.');return;
        }
        if(files.length>6||total>32*1024*1024||files.some(file=>file.size>10*1024*1024)){
            report('Choose up to six screenshots, under 10 MiB each and 32 MiB total.');
            return;
        }
        if(!form.elements.text.value.trim()){
            report('Enter the note text before saving.');return;
        }
        // Disabled controls are omitted by FormData. Restore them just for serialization.
        input.disabled=false;
        if(form.elements.include_fer)form.elements.include_fer.disabled=false;
        const payload=new FormData(form);
        const id=payload.get('operation_id');
        saving=true;state();report('');
        const controller=new AbortController(),stop=setTimeout(()=>controller.abort(),60000);
        try{
            const response=await fetch(form.action,{method:'POST',headers:{Accept:'application/json'},
                body:payload,redirect:'manual',credentials:'same-origin',signal:controller.signal});
            if(!unconfirmed&&[400,413,422].includes(response.status)){
                report('Entry rejected. Check the title, text, screenshot format and size. Your draft is still here.');
                return;
            }
            if(response.status!==200)throw Error();
            const receipt=await response.json();
            const link=new URL(receipt.location,window.location.href);
            const action=new URL(form.action);
            const device=action.searchParams.get('evidence_id');
            const destination=payload.get('origin')==='exam'&&device?'/evidence/'+device+'/examinations':
                payload.get('origin')==='case'&&!device?action.pathname.replace(/\/bench-notes$/,''):
                action.pathname+action.search;
            if(!id||receipt.id!==id||link.origin!==location.origin||link.pathname+link.search!==destination||
               link.hash!=='#note-'+id||link.username||link.password)throw Error();
            leaving=true;
            // Fragment-only navigation would leave the old form and stale receipt on screen.
            if(link.pathname+link.search===location.pathname+location.search){
                history.replaceState(null,'',link.href);location.reload();
            }else location.assign(link.href);
        }catch{
            unconfirmed=true;
            report('Compare this entry with the chronology. Retry only the same entry. If it differs, review the original before starting another.');
        }finally{
            clearTimeout(stop);
            if(!leaving){saving=false;state();}
        }
    });
}

const ferPaste=document.getElementById('fer-paste');
if(ferPaste){ferPaste.addEventListener('paste',event=>{
  const item=Array.from(event.clipboardData?.items||[]).find(i=>i.type==='image/png'||i.type==='image/jpeg');
  if(!item)return;const blob=item.getAsFile();if(!blob)return;
  const input=document.getElementById('fer-image-file');const transfer=new DataTransfer();
  transfer.items.add(new File([blob],`screenshot.${item.type==='image/png'?'png':'jpg'}`,{type:item.type}));
  input.files=transfer.files;ferPaste.textContent='Screenshot ready. Add an item caption, then attach it.';event.preventDefault();
});}

document.querySelector('[data-open-session]')?.addEventListener('click',()=>{
  document.getElementById('session').open=true;
});

// Keep the existing local timestamp contract and server-side local time checks.
for (const stamp of document.querySelectorAll('input[type=datetime-local]')) {
  const date = document.createElement('input');
  date.type = 'date';
  const clock = document.createElement('input');
  clock.type = 'text';
  clock.inputMode = 'numeric';
  clock.placeholder = '07, 0730 or 07:30';
  clock.title = '24-hour time, 0000 through 2359';
  clock.pattern = '([01][0-9]|2[0-3])(:?[0-5][0-9])?';
  const preview = document.createElement('small');
  preview.setAttribute('aria-live','polite');
  const label = document.createElement('label');
  const caption = stamp.closest('label').firstChild;
  const original = caption.textContent.trim();
  const title = original.split('(')[0].trim().replace(/ time$/i,'')
    .replace(/^Started$/, 'Start').replace(/^Notified at$/, 'Notification');
  const zone = original.match(/\([^)]+\)/)?.[0] || '(' + document.documentElement.dataset.zoneLabel + ')';
  const suffix = original.includes('blank for now') ? ' · blank for now' : '';
  caption.textContent = title + ' date' + suffix;
  label.textContent = title + ' time ' + zone + ' · 24-hour';
  date.dataset.day = clock.dataset.clock = stamp.name;
  label.append(clock,preview);
  stamp.closest('label').after(label);
  stamp.before(date);
  const initialReceipt = stamp.value;
  stamp.type = 'hidden';
  function loadReceipt() {
    const [day, time] = stamp.value.split('T');
    date.value = day;
    clock.value = time || '';
    syncReceipt();
  }
  function syncReceipt() {
    date.required = stamp.required || !!clock.value;
    clock.required = stamp.required || !!date.value;
    const t = clock.value.length === 2 ? clock.value + '00' : clock.value.replace(':','');
    const hour = Number(t.slice(0,2));
    preview.textContent = t.length === 4 && clock.validity.valid ? (hour % 12 || 12) + ':' + t.slice(2) + (hour < 12 ? ' AM' : ' PM') : '';
    stamp.value = date.value && t.length === 4 && clock.validity.valid
      ? date.value + 'T' + t.slice(0,2) + ':' + t.slice(2) : '';
  }
  function syncAccess() {
    const mark = stamp.required ? ' *' : '';
    caption.textContent = title + ' date' + suffix + mark;
    label.firstChild.textContent = title + ' time ' + zone + ' · 24-hour' + mark;
    for (const part of [date,clock]) {
      part.disabled = stamp.disabled;
      part.readOnly = stamp.readOnly;
    }
    syncReceipt();
  }
  loadReceipt();
  syncAccess();
  new MutationObserver(syncAccess).observe(stamp,{attributes:true,attributeFilter:['disabled','readonly','required']});
  for (const part of [date,clock]) part.addEventListener('input',syncReceipt);
  clock.addEventListener('blur', () => {
    if (clock.value.length === 2 && clock.validity.valid) clock.value += '00';
    if (clock.value.length === 4 && clock.validity.valid)
      clock.value = clock.value.slice(0,2) + ':' + clock.value.slice(2);
  });
  stamp.form.addEventListener('submit',syncReceipt);
  stamp.form.addEventListener('reset',() => setTimeout(() => { stamp.value = initialReceipt; loadReceipt(); },0));
}
for (const copy of document.querySelectorAll('[data-forms-copy]')) {
  copy.addEventListener('click',async () => {
    const field=copy.parentElement.querySelector('textarea');
    field.select();
    try {
      await navigator.clipboard.writeText(field.value);
      copy.nextElementSibling.textContent='Copied.';
    } catch {
      copy.nextElementSibling.textContent='Press Ctrl+C to copy the selected list.';
    }
  });
}

for (const algorithm of document.querySelectorAll('form input[name="algorithm"]')) {
  const outcome = algorithm.form.elements.outcome;
  if (!outcome) continue;
  function requireAlgorithm() {
    algorithm.required = ['Match', 'Mismatch'].includes(outcome.value);
    algorithm.placeholder = algorithm.required ? 'Required for match or mismatch' : '';
  }
  outcome.addEventListener('change', requireAlgorithm);
  requireAlgorithm();
}
