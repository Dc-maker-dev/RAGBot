// 与本地后端通信的最小封装。后端没起来时，所有调用都会抛错，界面据此回退到演示。
// 身份：token 存在 localStorage['ragbot-crane-auth']，每次请求带 Authorization。
// 错误：抛出的 Error 带 .status，上层据此区分 401（未登录）和 429（额度/限流）。
window.RagbotApi=(()=>{
  let online=null;
  const AUTH_KEY='ragbot-crane-auth';
  function authState(){try{return JSON.parse(localStorage.getItem(AUTH_KEY)||'null')||{};}catch{return {};}}
  function setAuth(value){try{if(value)localStorage.setItem(AUTH_KEY,JSON.stringify(value));else localStorage.removeItem(AUTH_KEY);}catch{}}
  function token(){return authState().token||'';}
  function isLoggedIn(){return !!token();}
  async function request(path,options={}){
    const headers={'Content-Type':'application/json; charset=utf-8',...(options.headers||{})};
    const t=token();if(t)headers.Authorization='Bearer '+t;
    const response=await fetch(path,{...options,headers});
    if(!response.ok){
      let detail='',payload=null;
      try{payload=await response.json();detail=payload.error||'';}catch{}
      const error=new Error(detail||('HTTP '+response.status));
      error.status=response.status;
      error.payload=payload||null;
      // token 失效就地清掉，别让界面一直拿着一个死令牌
      if(response.status===401&&!path.startsWith('/api/auth/'))setAuth(null);
      throw error;
    }
    const data=await response.json();
    if(data&&data.ok===false)throw new Error(data.error||'请求失败');
    return data;
  }
  async function health(){
    try{const data=await request('/api/health');online=true;return data;}catch{online=false;return null;}
  }
  function isOnline(){return online===true;}
  async function login(email,password){
    const data=await request('/api/auth/login',{method:'POST',body:JSON.stringify({email,password})});
    setAuth({token:data.token,user:data.user});
    return data;
  }
  async function register(invite,email,password){
    const data=await request('/api/auth/register',{method:'POST',body:JSON.stringify({invite,email,password})});
    setAuth({token:data.token,user:data.user});
    return data;
  }
  async function logout(){
    try{await request('/api/auth/logout',{method:'POST',body:'{}'});}finally{setAuth(null);}
  }
  async function me(){
    const data=await request('/api/auth/me');
    if(data.user)setAuth({token:token(),user:data.user});
    return data;
  }
  async function changePassword(oldPassword,newPassword){
    return request('/api/auth/password',{method:'POST',body:JSON.stringify({old:oldPassword,new:newPassword})});
  }
  async function changeEmail(password,email){
    const data=await request('/api/auth/email',{method:'POST',body:JSON.stringify({password,email})});
    if(data.user)setAuth({token:token(),user:data.user});
    return data;
  }
  async function askEvents(payload,onStage,task=false,onToken,signal){
    const headers={'Content-Type':'application/json; charset=utf-8'};
    if(token())headers.Authorization='Bearer '+token();
    const response=await fetch(task?'/api/task/events':'/api/ask/events',{method:'POST',headers,body:JSON.stringify(payload),signal});
    if(!response.ok){let data={};try{data=await response.json();}catch{}const error=new Error(data.error||('HTTP '+response.status));error.status=response.status;if(error.status===401)setAuth(null);throw error;}
    const reader=response.body.getReader(),decoder=new TextDecoder();let buffer='',result=null;
    const frame=block=>{let kind='',body='';for(const line of block.split(String.fromCharCode(10))){if(line.startsWith('event:'))kind=line.slice(6).trim();if(line.startsWith('data:'))body+=line.slice(5).trim();}if(!body)return;const data=JSON.parse(body);if(kind==='token'&&onToken)onToken(data.text||'');if(kind==='result')result=data;if(kind==='error')throw new Error(data.error||'翻译未完成');};
    try{while(true){const {value,done}=await reader.read();buffer+=decoder.decode(value||new Uint8Array(),{stream:!done}).split(String.fromCharCode(13,10)).join(String.fromCharCode(10));let at;while((at=buffer.indexOf(String.fromCharCode(10,10)))>=0){frame(buffer.slice(0,at));buffer=buffer.slice(at+2);}if(done){if(buffer.trim())frame(buffer);break;}}}finally{reader.releaseLock();}
    if(!result)throw new Error('连接提前结束，本次回答未完成。请确认后再重试。');return result;
  }
  async function translateEvents(text,target,onToken,signal){
    const NL=String.fromCharCode(10),CRLF=String.fromCharCode(13,10);
    const headers={'Content-Type':'application/json; charset=utf-8'};
    if(token())headers.Authorization='Bearer '+token();
    const response=await fetch('/api/translate/events',{method:'POST',headers,body:JSON.stringify({text,target:target||'zh'}),signal});
    if(!response.ok){let data={};try{data=await response.json();}catch{}const error=new Error(data.error||('HTTP '+response.status));error.status=response.status;throw error;}
    const reader=response.body.getReader(),decoder=new TextDecoder();let buffer='',result=null;
    const frame=block=>{let kind='',body='';for(const line of block.split(NL)){if(line.startsWith('event:'))kind=line.slice(6).trim();if(line.startsWith('data:'))body+=line.slice(5).trim();}if(!body)return;const data=JSON.parse(body);if(kind==='token'&&onToken)onToken(data.text||'');if(kind==='result')result=data;if(kind==='error')throw new Error(data.error||'翻译未完成');};
    try{while(true){const {value,done}=await reader.read();buffer+=decoder.decode(value||new Uint8Array(),{stream:!done}).split(CRLF).join(NL);let at;while((at=buffer.indexOf(NL+NL))>=0){frame(buffer.slice(0,at));buffer=buffer.slice(at+2);}if(done){if(buffer.trim())frame(buffer);break;}}}finally{reader.releaseLock();}
    if(!result)throw new Error('翻译连接提前结束');return result;
  }
  return{
    request,askEvents,health,isOnline,authState,setAuth,token,isLoggedIn,login,register,logout,me,
    changePassword,changeEmail,
    kbs:()=>request('/api/kbs'),
    tools:()=>request('/api/tools'),
    ask:(question,kbIds,style)=>request('/api/ask',{method:'POST',body:JSON.stringify(
      Array.isArray(kbIds)
        ? {question,kb_ids:kbIds,style:style||''}
        : {question,kb_id:kbIds||'',style:style||''})}),
    task:(question,kbIds,style,maxSteps)=>request('/api/task',{method:'POST',body:JSON.stringify(
      Array.isArray(kbIds)
        ? {question,kb_ids:kbIds,style:style||'',max_steps:maxSteps||8}
        : {question,kb_id:kbIds||'',style:style||'',max_steps:maxSteps||8})}),
    translate:(text,target)=>request('/api/translate',{method:'POST',body:JSON.stringify({text,target:target||'zh'})}),
    translateEvents,
    llmSettings:()=>request('/api/settings/llm'),
    saveLlmSettings:(api_key,chat_model)=>request('/api/settings/llm',{method:'POST',body:JSON.stringify({api_key,chat_model})}),
    testLlmSettings:(api_key,chat_model)=>request('/api/settings/llm/test',{method:'POST',body:JSON.stringify({api_key,chat_model})}),
    explain:(question,kbIds)=>request('/api/explain',{method:'POST',body:JSON.stringify(
      Array.isArray(kbIds) ? {question,kb_ids:kbIds} : {question,kb_id:kbIds||''})}),
    search:(query,kbId,k)=>request('/api/search',{method:'POST',body:JSON.stringify({query,kb_id:kbId||'',k:k||8})}),
    upload:(payload)=>request('/api/upload',{method:'POST',body:JSON.stringify(payload)}),
    job:(id)=>request('/api/job/'+encodeURIComponent(id)),
    sources:(kbId)=>request('/api/kb/'+encodeURIComponent(kbId)+'/sources'),
    feedback:(payload)=>request('/api/feedback',{method:'POST',body:JSON.stringify(payload)}),
    feedbackList:(limit)=>request('/api/feedback?limit='+encodeURIComponent(limit||200)),
    trace:(turnId)=>request('/api/trace/'+encodeURIComponent(turnId)),
    trust:()=>request('/api/trust'),
    examStructure:()=>request('/api/exam/structure'),
    examExamples:(module,offset,limit,q)=>request('/api/exam/examples?'+[
      'module='+encodeURIComponent(module||'all'),
      'offset='+encodeURIComponent(offset||0),
      'limit='+encodeURIComponent(limit||30),
      'q='+encodeURIComponent(q||'')
    ].join('&')),
  };
})();
