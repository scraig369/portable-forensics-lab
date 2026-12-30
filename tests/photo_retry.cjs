'use strict';
// Offline interaction test of the real upload UI, using only synthetic bytes.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const crypto = require('node:crypto');
const raw = fs.readFileSync(path.resolve(__dirname, '../app/static/ui.js'),'utf8');
const source = raw.slice(raw.indexOf('const ap=document.getElementById'),raw.indexOf('const scopeForm='));
assert(source.startsWith('const ap=') && source.includes('save.addEventListener'));
const fakeId=crypto.randomUUID();
const nextId=crypto.randomUUID();
const photo = {size:809*1024,type:'image/jpeg',name:'dummy.jpg',arrayBuffer:async()=>new Uint8Array([1,2,3]).buffer};
const digest = crypto.createHash('sha256').update(Buffer.from([1,2,3])).digest('hex');
const mediaUrl = '/synthetic';
const pause = () => new Promise(resolve => setImmediate(resolve));

function element(){
 const handlers = {};
 return {dataset:{},classList:{toggle(){},remove(){},add(){}},value:'',focus(){},removeAttribute(){},
    addEventListener(name,fn){(handlers[name] ??= []).push(fn);},
    async fire(name,event={}){for(const fn of handlers[name]||[])await fn(event);}
 };
}
function fixture({status=503,marked=false,mode='photo',networkFailure=false,replay=false,verifyFailure=false}={}){
 const els={}, get=id=>els[id]??=element(), win=element(), document=element();
 const saved=[{dataset:{attachmentId:fakeId,sha256:digest},querySelector(){return {};}}];
 let count=0, reads=0, requests=[], failGallery=false, docCounter=0;
 function gallery(rows){
    return {dataset:{galleryUrl:mediaUrl,galleryCount:String(rows.length)},querySelectorAll:()=>rows,
      lastElementChild:{hasAttribute:()=>true},replaceWith(other){els['stored-attachments']=other;}};
 }
 get('attachment-panel').dataset={photo:mode==='photo'?'yes':'no',csrf:'fixture',url:mediaUrl};
 get('document-source').value='Paper scan';
 els['stored-attachments']=gallery([]);
 document.getElementById=get;
 document.importNode=v=>v;
 document.createElement=tag=>{
   assert.equal(tag,'canvas');
   return {getContext:()=>({drawImage(){}}),toBlob:cb=>cb(photo)};
 };
 win.crypto={randomUUID:()=>[fakeId,nextId][docCounter++],subtle:crypto.webcrypto.subtle};
 const parse=class{parseFromString(){
    const section=gallery(count?saved:[]);
    return {body:{children:[section],firstElementChild:section},getElementById:()=>section};
 }};
 async function fetch(url,req){
    if(req.method==='POST'){
      assert.equal(url,mediaUrl);
      requests.push(req);
      if(requests.length===1&&networkFailure)throw new Error('offline');
      const s=requests.length===1?status:replay?200:201;
      if([200,201].includes(s))count=1;
      return {status:s,ok:s<300,headers:{get:k=>k==='X-DFL-Storage'&&marked?'check':null},
        json:async()=>({id:fakeId,upload_id:req.headers['X-DFL-Upload-ID'],sha256:digest,replayed:s===200})};
    }
    assert.equal(url,mediaUrl+'?fragment=true');
    reads++;
    if(failGallery || (verifyFailure&&reads===1))throw Error('no gallery');
    return {status:200,text:async()=>'synthetic'};
 }
 vm.runInNewContext(source,{window:win,document,navigator:{},crypto:win.crypto,fetch,DOMParser:parse,AbortSignal:{timeout:()=>null},URL:{createObjectURL:()=>'/fixture.jpeg',revokeObjectURL(){}}});
 async function select(){
    if(mode==='photo'){
       get('camera-preview').videoWidth=3264;
       get('camera-preview').videoHeight=2160;
       await get('capture-photo').fire('click');
       get('attachment-description').value='Front';
    }else{
       get('attachment-file').files=[{...photo,type:'application/pdf',name:'fixture.pdf'}];
       await get('attachment-file').fire('change');
       get('attachment-description').value='Incident Report';
    }
 }
 return {get,requests,select,reads:()=>reads,message:()=>get('attachment-message').textContent,
    async warned(){let warn=false;await win.fire('beforeunload',{preventDefault:()=>{warn=true;}});return warn;},
    setCount(value){count=value;},failGallery(value){failGallery=value;},
    async click(id){await get(id).fire('click');await pause();}
 };
}

(async()=>{
 for(const status of [409,503]){
   for(const mode of ['photo','document']){
     const f=fixture({status,marked:true,mode});
     await f.select();
     assert(await f.warned());
     await f.click('save-attachment');
     assert.match(f.message(),/Case storage needs attention/);
     assert.match(f.message(),/No match/);
     assert(f.get('save-attachment').disabled && f.get('discard-attachment').disabled);
     assert(!f.get('attachment-review').hidden);
     assert.equal(f.reads(),1);
     await f.click('save-attachment');
     assert.equal(f.requests.length,1);
     await f.click('refresh-attachments');
     assert.match(f.message(),/Case storage needs attention/);
     await f.click('retry-attachment');
     await f.click('save-attachment');
     assert.match(f.message(),/Saved and verified/);
     assert.equal(f.requests.length,2);
     assert.equal(f.requests[0].body,f.requests[1].body);
     assert.deepEqual(f.requests[0].headers,f.requests[1].headers);
     assert.equal(f.requests[0].headers['X-DFL-Upload-ID'],fakeId);
     assert.equal(f.requests[0].headers['X-DFL-SHA256'],digest);
     if(mode==='photo'){
        assert.equal(f.requests[0].headers['X-DFL-Filename'],'camera-capture.jpg');
        assert.equal(f.requests[0].headers['X-DFL-Source'],'Camera');
        assert.equal(f.requests[0].headers['X-DFL-Description'],'Front');
     }
     assert(!await f.warned());
   }
 }
 for(const entry of [{status:503},{status:409},{networkFailure:true}]){
   const f=fixture(entry);
   await f.select();
   f.failGallery(true);
   await f.click('save-attachment');
   assert.match(f.message(),/Do not upload again/);
   assert.doesNotMatch(f.message(),/Case storage needs attention/);
   assert(f.get('attachment-review').hidden);
   await f.click('retry-attachment');await f.click('save-attachment');
   assert.equal(f.requests.length,1);
   f.failGallery(false);f.setCount(1);
   await f.click('refresh-attachments');
   assert.match(f.message(),/A file matches/);
   assert(await f.warned());
   await f.click('leave-attachment');
   assert(!await f.warned());
   assert.equal(f.requests.length,1);
 }
 const f=fixture({networkFailure:true,replay:true});
 await f.select();await f.click('save-attachment');await f.click('retry-attachment');
 await f.click('save-attachment');
 assert.match(f.message(),/No duplicate/);
 assert.equal(f.requests.length,2);
 const r=fixture({status:201,verifyFailure:true});
 await r.select();await r.click('save-attachment');
 assert.match(r.message(),/Save confirmed/);
 await r.click('retry-attachment');await r.click('save-attachment');
 assert.equal(r.requests.length,1);
 await r.click('refresh-attachments');
 assert.match(r.message(),/Saved and verified/);
 const bad=fixture({status:400});
 await bad.select();await bad.click('save-attachment');
 assert.match(bad.message(),/Upload rejected/);assert.equal(bad.reads(),0);
 console.log('PASS 10 scenarios: photo/PDF storage failures, stable retry ID and content, uncertain saves, locked retry, matching gallery, replay, verified receipt and input rejection');
})().catch(err=>{console.error(err);process.exitCode=1;});
