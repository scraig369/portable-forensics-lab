(()=>{
'use strict';
const $=(s,p=document)=>p.querySelector(s), all=(s,p=document)=>Array.from(p.querySelectorAll(s)), root=$('#writer'),flow=$('#flow');
let dirty=true,clock=0,pending=Promise.resolve(),timer,range,focused;
const el=(tag,text)=>{const x=document.createElement(tag);if(text)x.textContent=text;return x};
function button(p,t,click){const x=el('button',t);x.type='button';x.onclick=click;p.append(x);return x}
function status(text,error=false){$('#feedback').textContent=text;$('#feedback').role=error?'alert':'status'}
function change(){dirty=true;clock++;clearTimeout(timer);status('Unsaved');timer=setTimeout(()=>save().catch(()=>{}),1200)}
function level(parent,pic,selected=false){
 const s=el('select');s.className='level';s.ariaLabel='Image designation';
 for(const [value,title] of [['ordinary','Image'],['sensitive','Image (exploitative)'],['csam','Image (CSAM)']]){
   const o=el('option',title);o.value=value;s.append(o)
 }
 parent.append(s);
 // A v0.8.0 omission or pending review must never silently become an included photo.
 if(!pic.classification||pic.classification==='unreviewed'||(pic.omit&&pic.classification==='ordinary')){
   const msg=el('span',selected?'Choose a designation to review this image.':'Previously withheld. Choose a label to review this image.');
   s.selectedIndex=-1;s.dataset.hold=pic.classification||'unreviewed';s.dataset.omit=pic.omit?'1':'0';
   parent.append(msg);s.addEventListener('change',()=>msg.remove(),{once:true})
 }else s.value=pic.classification;
 return s
}
for(const slot of all('[data-photo] .image-choice'))level(slot,{classification:slot.dataset.class,omit:slot.dataset.omit==='1'});
for(const item of all('[data-item]')){
 const choices=all('.placement',item);
 if(!choices.length)continue;
 function recount(){
   const count=choices.filter(s=>s.value==='page').length;
   for(const choice of choices){
     $('option[value=page]',choice).disabled=count>=4&&choice.value!=='page';
     choice.closest('[data-photo]').dataset.placement=choice.value;
   }
   $('.photo-count',item).textContent=count+' of 4 on the inventory page · '+choices.filter(s=>s.value==='attachment').length+' in Attachments'+(count===4?' · Free a space to choose another inventory photo.':'');
 }
 choices.forEach(s=>s.addEventListener('change',recount));
 recount()
}
function toolRow(row,focus=false){
 const kind=row.kind,hw=kind==='hardware',box=el('div');box.className='tool-row';
 const add=(key,title,max)=>{
   const label=el('label',title),field=el('input');
   field.dataset.field=key;field.maxLength=max;field.value=row[key]||'';label.append(field);box.append(label);
 };
 add('name',hw?'Tool':'Software',1000);
 if(hw)add('details','Model / serial / firmware',2000);
 add('version','Version',4000);
 const actions=el('div');actions.className='tool-actions';box.append(actions);
 button(actions,'Remove',()=>{
   if(!readRow(box).name||confirm('Remove this row from the report? Source records stay intact.')){box.remove();filter();change()}
 });
 $('[data-group='+kind+'] .tool-list').append(box);
 if(focus)$('input',box).focus()
}
function readRow(box){
 const row={kind:box.closest('[data-group]').dataset.group};
 for(const field of all('[data-field]',box))row[field.dataset.field]=field.value;
 return row
}
for(const row of JSON.parse($('#tools').dataset.equipment))toolRow(row);
for(const b of all('[data-add]'))b.onclick=()=>toolRow({kind:b.dataset.add},true);
function prose(html=''){
 const box=el('div'),p=el('div');box.dataset.kind='text';p.className='prose';p.contentEditable=true;p.ariaLabel='Findings narrative';p.innerHTML=html;
 box.append(p);return box
}
function blank(node){
 return node?.dataset.kind==='text'&&!node.textContent.trim()&&!node.querySelector('table,ol,ul')
}
function tidy(){
 // Only discard redundant empty editors. Never rebuild a populated rich-text fragment.
 for(const node of Array.from(flow.children)){
   if(blank(node)&&(node.previousElementSibling?.dataset.kind==='text'||node.nextElementSibling?.dataset.kind==='text'))node.remove()
 }
 if(!flow.firstElementChild)flow.append(prose());
 layout()
}
function layout(){
 let last=null,gaps=[];
 for(const node of flow.children){
   node.classList.remove('paired','pair-start');node.hidden=false;
   if(blank(node)){gaps.push(node);continue}
   if(node.dataset.kind==='image'&&$('.size',node).value==='50'){
     if(last&&node.dataset.eid===last.dataset.eid){
       last.classList.add('paired','pair-start');node.classList.add('paired');
       for(const gap of gaps)gap.hidden=true;
       last=null
     }else last=node
   }else last=null;
   gaps=[]
 }
}
function block(b){
 if(b.kind==='text')return prose(b.html);
 const box=el('article');box.dataset.kind=b.kind;box.dataset.id=b.id;box.dataset.eid=b.eid;
 const num=all('[data-item]').find(i=>i.dataset.item===b.eid)?.dataset.number;
 box.append(el('strong','Item #'+num+(b.note?' · Bench note revision '+b.revision:' · Screenshot')+(b.selection?' · Selected content':'')));
 if(b.note)box.dataset.source=b.note;
 if(b.note){
 box.append(el('p',b.text));const n=all('[data-note]').find(n=>n.dataset.note===b.note);
 if(n&&Number(n.dataset.rev)>b.revision){
 const delta=el('details');delta.append(el('summary','Newer bench note revision available · Review changes'),el('p',$('p',n).textContent));
 if(b.selection)delta.append(el('p','To use the newer revision, remove this entry from the draft and reselect its content. Review the figure captions and designations again.'));
 else button(delta,'Replace snapshot with this revision',async()=>{box.dataset.refresh=n.dataset.rev;await structural();delete box.dataset.refresh});
 box.append(delta)}}
 const gallery=el('div');gallery.className='figures';box.append(gallery);
 for(const [index,pic] of b.images.entries()){
 const f=el('figure');f.dataset.pic=pic.id;const img=el('img');img.src=root.dataset.url+'/image/'+pic.id;img.alt=pic.caption;f.append(img);
 const cap=el('input');cap.className='caption';cap.value=pic.caption;cap.ariaLabel='Figure caption';const captionLabel=el('label','Figure caption (number added automatically)');captionLabel.className='figure-caption-label';captionLabel.append(cap);f.append(captionLabel);cap.placeholder='Add a caption';const slot=el('div');slot.className='image-choice';f.append(slot);level(slot,pic,!!b.selection);
 const size=el('select');size.className='size';size.ariaLabel='Photo width';
 for(const [value,label] of [[50,'Half width'],[75,'75% width'],[100,'Full width']]){
   size.append(new Option(label,value))
 }
 size.value=pic.width??(b.kind==='note'&&index<b.images.length-b.images.length%2?50:100);
 function resize(){
   f.dataset.width=size.value;
   f.style.setProperty('--photo-width',size.value+'%')
 }
 resize();size.onchange=()=>{resize();layout();change()};
 f.append(size);gallery.append(f)}
 button(box,'Move up',()=>{if(box.previousElementSibling){box.previousElementSibling.before(box);layout();change()}});
 button(box,'Move down',()=>{if(box.nextElementSibling){box.nextElementSibling.after(box);layout();change()}});
 button(box,'Write below',()=>{
 let end=box;
 if(box.classList.contains('pair-start')){
   while(end.nextElementSibling?.hidden)end=end.nextElementSibling;
   end=end.nextElementSibling
 }
 let p=end.nextElementSibling;
 if(p?.dataset.kind!=='text'){p=prose();end.after(p);change()}
 $('.prose',p).focus()});
 button(box,'Remove from draft',()=>{if(confirm('Remove this entry from the draft? The source stays intact.')){box.remove();tidy();filter();change()}});
 return box}
function draw(blocks){
 flow.replaceChildren(...blocks.map(block));
 if(flow.firstElementChild?.dataset.kind!=='text')flow.prepend(prose());
 if(flow.lastElementChild.dataset.kind!=='text')flow.append(prose());
 tidy()
}
draw(JSON.parse(root.dataset.blocks));
function picture(f){
 const s=$('.level',f);
 return {width:Number($('.size',f)?.value)||undefined,caption:$('.caption',f).value,classification:s.value||s.dataset.hold,omit:!s.value&&s.dataset.omit==='1'}
}
function read(){
 const d={items:{},attempts:{},distribution:{},confirmed:!!$('#confirmed')?.checked,equipment:all('.tool-row').map(readRow),hardware:$('#hardware')?.value,signatures:$('#signatures')?.value};
 for(const e of all('[data-section]'))d[e.dataset.section]=e.innerHTML;
 for(const it of all('[data-item]')){
 const v={extras:{},photos:{},designation:$('.designation',it)?.value||''};
 for(const x of all('[data-extra]',it))v.extras[x.dataset.extra]=x.value;
 for(const p of all('[data-photo]',it)){
   const place=$('.placement',p);
   if(place){
     if(place.value)v.photos[p.dataset.photo]={...picture(p),inventory:place.value==='page'};
   }else if($('.include',p).checked)v.photos[p.dataset.photo]=picture(p)
 }
 const authorityDate=$('.authority-date',it);
 if(authorityDate)v.authority_date=authorityDate.value;
 d.items[it.dataset.item]=v}
 for(const x of all('[data-attempt]'))d.attempts[x.dataset.attempt]={include:$('.include',x).checked,flags:all('.flag:checked',x).map(i=>i.value),workstation:$('select',x).value,narrative:$('textarea',x).value};
 for(const x of all('[data-path]'))d.distribution[x.dataset.path]=x.value;
 d.blocks=Array.from(flow.children).map(x=>{
 const b={kind:x.dataset.kind,id:x.dataset.id,images:{}};
 if(b.kind==='text')b.html=$('.prose',x).innerHTML;

 if(x.dataset.refresh)b.refresh=Number(x.dataset.refresh);
 for(const p of all('[data-pic]',x))b.images[p.dataset.pic]=picture(p);
 return b});
 return d}
function save(force=false,entry,file){
 pending=pending.catch(()=>{}).then(async()=>{
 if(!dirty&&!force)return;
 const stamp=clock,f=new FormData();
 for(const key of ['csrf','revision'])f.set(key,$('[name='+key+']',root).value);
 const d=read(),index=entry?insertAt(d,entry):-1;
 if(file)f.set('picture',file,'image');
 f.set('data',JSON.stringify(d));status('Saving…');
 const r=await fetch(root.dataset.url+'/save',{method:'POST',headers:{Accept:'application/json'},body:f});
 if(!r.ok||r.redirected){
   const reason=await r.json().catch(()=>({}));
   throw Error(reason.detail||'Save failed. Keep this tab open and check your session and entries.')
 }
 const v=await r.json();
 if(v.report!==root.dataset.url.split('/').pop()||v.revision!==Number(f.get('revision'))+1)throw Error('Save could not be verified. Keep this draft open.');
 $('#saved-rev').textContent='Revision '+v.revision;
 all('[name=revision]').forEach(i=>i.value=v.revision);
 let position=index;
 if(force){
   const id=v.blocks[index]?.id;
   draw(v.blocks);filter();activeText=null;insertionRange=null;
   position=Array.from(flow.children).findIndex(n=>id&&n.dataset.id===id)
 }
 dirty=clock!==stamp;status(dirty?'Unsaved':'Saved');progress();return position
 }).catch(e=>{dirty=true;status(e.message,true);throw e});return pending}
async function structural(entry,file){
 if(root.inert)return;
 clearTimeout(timer);root.inert=true;
 let index;
 try{index=await save(true,entry,file)}catch{return}finally{root.inert=false}
 if(index>=0){
   const inserted=flow.children[index],next=inserted?.nextElementSibling;
   const cursor=file?$('.caption',inserted):next&&$('.prose',next);
   cursor?.focus({preventScroll:true});inserted?.scrollIntoView({block:'center'});
   if(file){activeText=next&&$('.prose',next);if(activeText){insertionRange=document.createRange();insertionRange.setStart(activeText,0);insertionRange.collapse(true)}}
   else remember()
 }
}
function progress(){for(const a of all('nav a',root)){const sec=$(a.hash);
 if(a.hash==='#intro'){a.classList.toggle('done',!!$('[data-section=summary]').textContent.trim()&&(!$('[data-section=lab_intro]')||!!$('[data-section=lab_intro]').textContent.trim())&&(!$('#confirmed')||$('#confirmed').checked));continue}
 a.classList.toggle('done',!!sec.querySelector('[data-path],.include:checked,[data-placement=page],[data-placement=attachment]')||all('.prose',sec).some(p=>p.textContent.trim())||!!sec.querySelector('[data-id]'))}}
progress();dirty=false;
root.addEventListener('input',e=>{if(!e.target.closest('#picker,form,#photo-item,#picture')){if(e.target.dataset.section==='methods')$('#confirmed').checked=false;change()}});
window.addEventListener('beforeunload',e=>{if(dirty){e.preventDefault();e.returnValue=''}});
$('#save').onclick=()=>save().catch(()=>{});
function reviewErrors(error){
 const area=$('#review-errors');
 area.replaceChildren(el('strong',error.detail||'The action could not be completed. Keep this draft open.'));
 if(error.issues?.length){
   const list=el('ul');
   for(const issue of error.issues){
     const li=el('li'),a=el('a',issue.message);
     if(issue.section==='profile'){a.href='/report-profile';a.target='_blank';a.rel='noopener'}
     else a.href='#'+issue.section;
     li.append(a);list.append(li)
   }
   area.append(list)
 }
 area.hidden=false;area.scrollIntoView({block:'center'});area.focus({preventScroll:true})
}
for(const f of [...all('form',root),...all('[data-retire-draft]')])f.addEventListener('submit',async e=>{
 e.preventDefault();
 if(root.inert)return;
 const preview=f.target==='_blank';
 const download=e.submitter?.hasAttribute('data-download');
 let tab;
 if(preview&&!download)tab=window.open('','_blank');
 root.inert=true;
 let issue;
 try{
   dirty=true;await save();
   if(preview){
     const data=new FormData(f);
     const response=await fetch(f.action,{method:'POST',body:data,headers:{Accept:'application/pdf'}});
     if(!response.ok||response.headers.get('Content-Type')!=='application/pdf'){
       tab?.close();
       issue={detail:'Could not generate the draft PDF. Check your session and report entries.'};
       return;
     }
     const url=URL.createObjectURL(await response.blob());
     if(tab&&!tab.closed){
       tab.location.replace(url);
       const watch=setInterval(()=>{
         if(tab.closed){clearInterval(watch);URL.revokeObjectURL(url)}
       },2000);
     }else{
       const link=el('a');
       link.href=url;
       link.download='Draft-'+root.dataset.url.split('/').pop().slice(0,8)+'-'+data.get('variant')+'.pdf';
       document.body.append(link);
       link.click();
       link.remove();
       setTimeout(()=>URL.revokeObjectURL(url),60000);
     }
     return;
   }
   const res=await fetch(f.action,{method:'POST',headers:{Accept:'application/json'},body:new FormData(f)});
   const result=await res.json().catch(()=>({}));
   if(!res.ok||res.redirected||result.report!==root.dataset.url.split('/').pop()){
     issue=result;return
   }
   const anchor=f.action.endsWith('/scan')?'#package':f.action.endsWith('/update')?'#scope':'';
   // Force a server read even when the action returns to the same draft and fragment.
   if(anchor)history.replaceState(null,'',root.dataset.url+anchor);
   else history.replaceState(null,'',root.dataset.url);
   location.reload()
 }catch(err){
   tab?.close();
   if(!dirty)issue={detail:'Unable to verify the requested action. Check the report status before trying again.'}
 }finally{
   root.inert=false;
   if(issue)reviewErrors(issue)
 }
});
document.execCommand('defaultParagraphSeparator',false,'p');
for(const b of all('[data-cmd]')){
 b.onmousedown=e=>e.preventDefault();b.onclick=()=>{
 if(!focused||!root.contains(focused))return status('Place the cursor in a text section first.',true);
 focused.focus();const sel=getSelection();sel.removeAllRanges();sel.addRange(range);
 const cmd=b.dataset.cmd;
 if(cmd==='table')document.execCommand('insertHTML',false,'<table><tr><th>Field</th><th>Value</th></tr><tr><td>Entry</td><td>Detail</td></tr></table><p><br></p>');
 else if(cmd==='createLink'){const v=prompt('HTTPS link');if(/^https:\/\//i.test(v))document.execCommand(cmd,false,v)}
 else if(['p','h2','h3'].includes(cmd))document.execCommand('formatBlock',false,cmd);
 else document.execCommand(cmd);change()}}
let insertionRange=null,activeText=null;
function remember(){
 const sel=getSelection();
 if(!sel.rangeCount)return;
 const current=sel.getRangeAt(0),node=current.startContainer;
 const p=(node.nodeType===1?node:node.parentElement)?.closest('.prose');
 if(!p||!p.contains(current.endContainer))return;
 focused=p;range=current.cloneRange();
 if(flow.contains(p)){activeText=p;insertionRange=range.cloneRange()}
}
document.addEventListener('selectionchange',remember);
root.addEventListener('pointerdown',remember,true);
flow.addEventListener('keyup',remember);
flow.addEventListener('input',remember);
function insertAt(d,entry){
 const index=activeText?Array.from(flow.children).indexOf(activeText.parentElement):-1;
 if(index!==-1&&insertionRange&&activeText.contains(insertionRange.startContainer)){
   const before=insertionRange.cloneRange(),after=insertionRange.cloneRange();
   before.collapse(true);after.collapse(true);
   before.setStart(activeText,0);after.setEnd(activeText,activeText.childNodes.length);
   function fragment(r){
     const div=el('div');div.append(r.cloneContents());
     return {kind:'text',html:div.innerHTML}
   }
   d.blocks.splice(index,1,fragment(before),entry,fragment(after));return index+1
 }
 d.blocks.push(entry,{kind:'text',html:''});return d.blocks.length-2
}
function filter(){
 const picker=$('#picker');if(!picker)return;
 const used=new Set(all('#flow [data-source]').map(n=>n.dataset.source)),eid=$('#note-item').value;
 const notes=all('[data-note]'),query=$('#search').value.trim().toLowerCase();
 let count=0;
 for(const n of notes){
   const included=used.has(n.dataset.note),b=$('.whole-note',n);
   $('.choose-note',n).disabled=included;
   b.disabled=included;b.textContent=included?'In report':'Insert here';
   n.hidden=($('#marked').checked&&!+n.dataset.mark)||(eid&&eid!==n.dataset.eid)||
      !($('strong',n).textContent+' '+$('p',n).textContent).toLowerCase().includes(query);
   if(!n.hidden)count++
 }
 $('#note-count').textContent=count+' of '+notes.length;$('#no-matches').hidden=count!==0
}
function chooseContent(n){
 const dialog=$('#note-selection'),mode=$('#selection-mode'),field=$('#selection-text');
 const grid=$('#screen-options'),apply=$('#apply-selection'),screens=JSON.parse(n.dataset.screens);
 $('#selection-source').textContent=$('strong',n).textContent;
 // The textarea and server both use LF. Do not trim the source or change its normalization.
 field.value=$('p',n).textContent.replace(/\r\n?/g,'\n');
 field.setSelectionRange(0,0);
 mode.value=field.value.trim()?'excerpt':'none';
 grid.replaceChildren();
 $('#selection-screens').hidden=!screens.length;
 for(const screen of screens){
   const label=el('label'),check=el('input'),img=el('img');
   check.type='checkbox';check.value=screen.id;
   const name='Screenshot '+screen.position+' · '+screen.filename;
   img.alt='';img.src=screen.href;
   label.append(img,check,el('span',name));grid.append(label)
 }
 function review(){
   const text=field.value,excerpt=mode.value==='excerpt';
   $('#excerpt-tools').hidden=!excerpt;
   const left=excerpt?field.selectionStart:0;
   const right=excerpt?field.selectionEnd:mode.value==='all'?text.length:0;
   const chosen=text.slice(left,right),checks=all('input:checked',grid);
   // Browser offsets count UTF-16 units. Reject boundaries inside a surrogate pair.
   const split=index=>/[\uDC00-\uDFFF]/.test(text.charAt(index));
   const valid=mode.value==='none'?checks.length>0:!!chosen.trim()&&!split(left)&&!split(right);
   const start=Array.from(text.slice(0,left)).length,length=Array.from(chosen).length;
   $('#selected-summary').textContent=valid?
     (length?length+' characters':'No text')+' · '+checks.length+' of '+screens.length+' screenshots':
     mode.value==='none'?'Choose at least one screenshot or include text.':'Highlight text, or choose No text for screenshots only.';
   $('#selected-text').textContent=chosen;
   $('#selected-images').replaceChildren(...checks.map(x=>el('li',x.parentElement.textContent)));
   apply.disabled=!valid;
   if(valid)return {start,end:start+length,images:checks.map(x=>x.value),source:n.dataset.binding}
 }
 mode.onchange=grid.onchange=field.onselect=field.onselectionchange=field.onkeyup=field.onpointerup=review;
 $('#cancel-selection').onclick=()=>dialog.close();
 apply.onclick=()=>{
   const selection=review();
   if(!selection)return;
   dialog.close();
   structural({kind:'insert',note:n.dataset.note,revision:Number(n.dataset.rev),selection})
 };
 review();dialog.showModal();dialog.scrollTop=0;field.scrollTop=0
}
if($('#picker')){
 $('#insert').onclick=()=>{
   $('#marked').checked=false;$('#search').value='';$('#note-item').value='';filter();
   $('#picker').scrollIntoView({block:'center'});$('#search').focus()
 };
 $('#search').oninput=filter;$('#marked').onchange=filter;$('#note-item').onchange=filter;
 for(const n of all('[data-note]')){
   $('.whole-note',n).onclick=()=>structural({kind:'insert',note:n.dataset.note,revision:Number(n.dataset.rev)});
   $('.choose-note',n).onclick=()=>chooseContent(n)
 }
 filter()
}
function addPhoto(file){
 const eid=$('#photo-item').value;
 if(!eid){$('#photo-item').focus();return status('Choose the item for this photo, then try again.',true)}
 if(!file||!['image/png','image/jpeg'].includes(file.type)||file.size>8388608)return status('Choose a PNG or JPEG up to 8 MiB.',true);
 structural({kind:'upload',eid},file)
}
$('#add-photo').onclick=()=>{
 if(!$('#photo-item').value){$('#photo-item').focus();return status('Choose an item for this photo first.',true)}
 $('#picture').click()
};
$('#picture').onchange=e=>{const file=e.target.files[0];e.target.value='';if(file)addPhoto(file)};
root.addEventListener('paste',e=>{
 if(!e.target.closest('.prose'))return;
 e.preventDefault();remember();
 const image=Array.from(e.clipboardData.files).find(i=>i.type.startsWith('image/'));
 if(!image)return document.execCommand('insertText',false,e.clipboardData.getData('text/plain'));
 if(!flow.contains(e.target))return status('Paste the image in Findings or Processing notes.',true);
 addPhoto(image)
});
root.addEventListener('drop',e=>{if(e.target.closest('.prose'))e.preventDefault()});
function acquisitionNarrative(flags,station){
 const has=x=>flags.has(x), sentences=[];
 const tool=has('Tool supplied a hash'), initial=has('Initial verification performed');
 const hashbro=has('Hashbro used'), copies=has('Evidentiary and working copy hashes matched');
 const sha=has('Computed SHA-256 matched the tool hash');
 const post=has('Post-examination verification performed'), postMatch=has('Post-examination hash matched the initial hash');
 const workstation=station ? 'the '+station+' forensic workstation' : 'the forensic workstation';
 if(tool)sentences.push('The forensic tool generated a hash value during acquisition.');
 if(has('Extraction transferred to evidence storage'))sentences.push('I transferred the evidentiary copy of the acquisition to designated evidence storage.');
 if(has('Separate working copy created'))sentences.push('I created a separate working copy on '+workstation+'.');
 else if(station)sentences.push('I used '+workstation+'.');
 if(initial && hashbro && copies)sentences.push('For the initial verification, I used Hashbro to calculate a hash value for each copy.');
 else if(initial)sentences.push('I performed the initial verification'+(hashbro?' using Hashbro':'')+'.');
 else if(hashbro)sentences.push('I used Hashbro to calculate hash values.');
 if(copies)sentences.push('I confirmed that the hash values of the evidentiary copy and the working copy matched.');
 if(sha)sentences.push('I confirmed that the computed SHA-256 hash matched the hash provided by the forensic tool.');
 if(initial && tool && sha && copies)sentences.push('The evidence files are VERIFIED.');
 if(has('Hash report included in acquisitions folder'))sentences.push('The acquisitions folder of the report package contains a copy of the hash report.');
 if(postMatch)sentences.push('After the examination, I confirmed that the post-examination hash matched the initial hash.');
 else if(post)sentences.push('I performed a post-examination verification.');
 return sentences.join(' ');
}
function fitNarrative(field){
 if(CSS.supports('field-sizing','content'))return;
 field.style.height='auto';
 field.style.height=(field.scrollHeight+field.offsetHeight-field.clientHeight)+'px';
}
if(!CSS.supports('field-sizing','content')){
 const fields=all('[data-attempt] textarea');
 for(const field of fields){
  fitNarrative(field);
  field.addEventListener('input',()=>fitNarrative(field));
 }
 window.addEventListener('resize',()=>fields.forEach(fitNarrative));
}
for(const b of all('.generate'))b.onclick=()=>{
 const p=b.closest('article'), field=$('textarea',p);
 const flags=new Set(all('.flag:checked',p).map(x=>x.value));
 if(b.dataset.mismatch==='yes' && [...flags].some(x=>x.includes(' matched'))){
  return status('A mismatch is recorded. Review the verification history and document the comparisons and exception manually.',true);
 }
 const paragraph=acquisitionNarrative(flags,$('select',p).value);
 if(!paragraph || field.value.trimEnd().endsWith(paragraph))return;
 field.value+=(field.value.trim()?'\n\n':'')+paragraph;
 fitNarrative(field);
 change();
};
})();
