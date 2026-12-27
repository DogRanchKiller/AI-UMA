let mediaJob;
function preview(){
  const local=!data.privateGate&&location.hostname==='127.0.0.1'&&location.protocol==='http:';
  return `<h3>核对单笔成交</h3>
    ${local?`<small>仅用脱敏样例。文件只在本机识别，不保存原件。</small>
    <div class="actions"><button id="choose-image">选截图</button><button id="choose-audio">选录音</button><button id="record">开始录音</button></div>
    <input hidden type="file" id="image-file" aria-label="成交截图" accept="image/png,image/jpeg">
    <input hidden type="file" id="audio-file" aria-label="成交录音" accept="audio/*">
    <details><summary>支持格式和朗读示例</summary><p>单笔 PNG、JPEG 或浏览器能解码的录音。每份最多 8 MB，录音限 30 秒。请逐位读数字。</p>
    <p>代码六零三九二六，买入，价格一二点三零，成交一零零股。</p></details>`:'<p>请打开本机服务识别文件，或直接手填。</p>'}
    <p role="status" id="media-state">请填实际成交量，不含未成交委托。</p>
    <form id="candidate" autocomplete="off"><div class="fields">
      <label>证券代码<input name="code" required pattern="[0-9]{6}" maxlength="6" inputmode="numeric" placeholder="6 位代码"></label>
      <label>成交价（元）<input name="price" required pattern="[0-9]{1,6}\\.[0-9]{2}" inputmode="decimal" placeholder="保留两位小数"></label>
      <label>方向<select name="side" required><option value="">请选择</option><option>买入</option><option>卖出</option></select></label>
      <label>成交量（股）<input name="qty" required pattern="[1-9][0-9]{0,8}" inputmode="numeric" placeholder="实际成交股数"></label>
    </div><p role="status" id="review"></p>
    <div class="actions"><button class="primary" id="review-fields">核对字段</button><button type="button" id="edit-fields" hidden>返回更正</button><button type="button" id="clear-media">清空</button></div>
    <small>仅本页确认，不入账。离开后清空。</small>
    ${data.ledger?`<div class="actions"><button type="button" id="book-prefill" class="primary" hidden>${data.personalBook?'带入个人账本核对':'带入样例账本'}</button></div>`:''}</form>
    ${data.personalBook?'':`
    <details><summary>试用内置样例</summary><label>虚构成交<select id="sample"><option value="">选择样例</option>${data.media.map((r,i)=>`<option value="${i}">${r.file.endsWith('wav')?'语音':'截图'} ${esc(r.file.slice(0,2))} · 部分成交</option>`).join('')}</select></label></details>`}`;
}
function lockFields(locked){
  for(const el of byId('candidate').querySelectorAll('input,select')) el.disabled=locked;
}
function editFields(){
  if(byId('book-prefill')) byId('book-prefill').hidden=true;
  lockFields(false);
  byId('review').textContent='';
  byId('review-fields').hidden=false;
  byId('review-fields').textContent='核对字段';
  byId('edit-fields').hidden=true;
}
function reviewMedia(form){
  const button=byId('review-fields');
  if(!byId('edit-fields').hidden){
    byId('media-state').textContent='已核对本次记录。更正后需要重新确认。';
    byId('review').textContent+=' · 已确认';
    if(byId('book-prefill')) byId('book-prefill').hidden=false;
    button.hidden=true;
    byId('edit-fields').focus();
    return;
  }
  const f=Object.fromEntries(new FormData(form));
  if(Number(f.price)<=0){
    byId('review').textContent='成交价须大于零。';
    form.elements.price.focus();return;
  }
  byId('review').textContent=`${f.code} · ${f.side} ${f.qty} ${typeof bookUnit==='function'?bookUnit(f.code):'股'} · ${f.price} 元`;
  byId('media-state').textContent='请与原始成交回报逐项核对。';
  lockFields(true);
  button.textContent='确认本次记录';
  byId('edit-fields').hidden=false;
  byId('edit-fields').focus();
}
function cancelMedia(){
  const job=mediaJob;
  mediaJob=null;
  if(!job) return;
  clearTimeout(job.timer);
  job.controller.abort();
  job.stream?.getTracks().forEach(t=>t.stop());
}
function resetMedia(message,fields={}){
  cancelMedia();
  editFields();
  const form=byId('candidate');
  for(const el of form.querySelectorAll('input,select')) el.value=fields[el.name]||'';
  if(byId('record')) byId('record').textContent='开始录音';
  if(byId('sample')) byId('sample').value='';
  byId('media-state').textContent=message;
}
function showFields(fields,source,voice=false){
  if(voice) return resetMedia(source+'请对照原始成交回报填写成交价。',{...fields,price:''});
  const missing=Object.values(fields).some(v=>!v);
  resetMedia(source+(missing?'有字段未识别，请手填空白处。':'请核对方向、小数点和实际成交量。'),fields);
}
// 浏览器录音的容器因平台而异，统一交给本机中文识别器单声道 PCM。
async function voiceWave(blob){
  const context=new OfflineAudioContext(1,1,16000);
  const audio=await context.decodeAudioData(await blob.arrayBuffer());
  if(audio.duration>30) throw Error('duration');
  const samples=audio.getChannelData(0),size=samples.length*2;
  const buffer=new ArrayBuffer(44+size), view=new DataView(buffer);
  const word=(i,x)=>view.setUint16(i,x,true),long=(i,x)=>view.setUint32(i,x,true);
  for(const [i,s] of [[0,'RIFF'],[8,'WAVEfmt '],[36,'data']]) new Uint8Array(buffer,i,s.length).set(new TextEncoder().encode(s));
  long(4,size+36);long(16,16);word(20,1);word(22,1);long(24,16000);long(28,32000);word(32,2);word(34,16);long(40,size);
  samples.forEach((v,i)=>view.setInt16(44+2*i,Math.max(-1,Math.min(1,v))*32767,true));
  return new Blob([buffer],{type:'audio/wav'});
}
async function readMedia(file,voice){
  if(!file.size||file.size>8388608) return resetMedia('请选择非空且不超过 8 MB 的文件，或手填。');
  if(!voice&&!['image/png','image/jpeg'].includes(file.type)) return resetMedia('请选 PNG 或 JPEG 截图，或手填。');
  resetMedia('正在本机识别…');
  lockFields(true);byId('review-fields').hidden=true;
  const job=mediaJob={controller:new AbortController()};
  try{
    const body=voice?await voiceWave(file):file;
    if(job!==mediaJob) return;
    const res=await fetch('/media',{method:'POST',body,signal:job.controller.signal,mode:'same-origin',redirect:'error'});
    if(!res.ok) throw Error('upload');
    const reply=await res.json();
    if(job!==mediaJob) return;
    if(reply.error) resetMedia(reply.error);
    else showFields(reply.fields,voice?'录音已识别。':'截图已识别。',voice);
  }catch(e){
    if(job===mediaJob) resetMedia(e.message==='duration'?'录音请控制在 30 秒内，或手填。':'无法识别，请检查文件和本机服务，或手填。');
  }
}
async function startVoice(){
  resetMedia('等待麦克风授权…');
  lockFields(true);byId('review-fields').hidden=true;
  const job=mediaJob={controller:new AbortController()};
  try{
    const stream=await navigator.mediaDevices.getUserMedia({audio:true});
    if(job!==mediaJob){stream.getTracks().forEach(t=>t.stop());return;}
    job.stream=stream;
    const recorder=job.recorder=new MediaRecorder(stream),chunks=[];
    recorder.ondataavailable=e=>chunks.push(e.data);
    recorder.onerror=()=>{if(mediaJob===job) resetMedia('录音中断，请重录或手填。')};
    recorder.onstop=()=>{if(mediaJob===job) readMedia(new Blob(chunks,{type:recorder.mimeType}),true)};
    recorder.start();
    byId('record').textContent='停止并识别';
    byId('media-state').textContent='录音中，逐位读数字，最长 30 秒。清空可取消。';
    job.timer=setTimeout(()=>recorder.stop(),29500);
  }catch{if(job===mediaJob) resetMedia('无法使用麦克风，请检查权限、选择录音或手填。')}
}
document.addEventListener('click',event=>{
  switch(event.target.id){
    case 'choose-image':byId('image-file').click();break;
    case 'choose-audio':byId('audio-file').click();break;
    case 'record':
      if(mediaJob?.recorder?.state==='recording') mediaJob.recorder.stop();
      else startVoice();
      break;
    case 'edit-fields':editFields();byId('media-state').textContent='请更正后重新核对。';byId('candidate').elements.code.focus();break;
    case 'clear-media':resetMedia('已清空，可重新识别或手填。');break;
    case 'mask':case 'lock':case 'close':cancelMedia();break;
  }
});
document.addEventListener('change',({target})=>{
  if(target.id==='sample'){
    const value=target.value;
    if(value==='') return resetMedia('请选择样例或手填。');
    const sample=data.media[Number(value)];
    showFields(sample.fields,'内置样例。',sample.file.endsWith('.wav'));target.value=value;
  }
  if(['audio-file','image-file'].includes(target.id)&&target.files.length){
    const file=target.files[0];target.value='';readMedia(file,target.id==='audio-file');
  }
});
window.addEventListener('pagehide',cancelMedia);
