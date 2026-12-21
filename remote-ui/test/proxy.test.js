const test=require('node:test');
const assert=require('node:assert/strict');
const {issueSession}=require('../lib/auth');
const proxy=require('../api/proxy/[...path].js');

function responseRecorder(){return {code:200,headers:{},status(code){this.code=code;return this},setHeader(k,v){this.headers[k]=v},json(data){this.payload=data;return this},end(data){this.body=data;return this}}}

test('authenticated proxy forwards worker and CSRF credentials server-side only',async()=>{
  process.env.CWM_UI_SESSION_SECRET='x'.repeat(40);
  process.env.CWM_BACKEND_URL='https://worker.example.test';
  process.env.CWM_CF_ACCESS_CLIENT_ID='cf-id';
  process.env.CWM_CF_ACCESS_CLIENT_SECRET='cf-secret';
  const session=issueSession(process.env.CWM_UI_SESSION_SECRET);
  const req={method:'POST',url:'/api/proxy/api/v1/tasks',headers:{host:'remote.example.test',origin:'https://remote.example.test',cookie:`cwm_remote_session=${session}; cwm_csrf=csrf123`,'x-csrf-token':'csrf123','content-type':'application/json'},query:{path:['api','v1','tasks']},body:{name:'test'}};
  const previousFetch=global.fetch;let called;
  global.fetch=async(url,init)=>{called={url:String(url),init};return new Response('{"ok":true}',{status:201,headers:{'content-type':'application/json'}})};
  const res=responseRecorder();
  try{await proxy(req,res)}finally{global.fetch=previousFetch}
  assert.equal(res.code,201);
  assert.deepEqual(JSON.parse(res.body.toString()),{ok:true});
  assert.equal(called.url,'https://worker.example.test/api/v1/tasks');
  assert.equal(called.init.headers['CF-Access-Client-Secret'],'cf-secret');
  assert.equal(called.init.headers['X-CSRF-Token'],'csrf123');
  assert.equal(called.init.headers.Cookie,'cwm_csrf=csrf123');
  assert.equal(called.init.headers.Origin,undefined);
});

test('unauthenticated proxy requests are rejected before backend access',async()=>{
  const res=responseRecorder();
  await proxy({method:'GET',headers:{},query:{path:['api','v1','health']}},res);
  assert.equal(res.code,401);
});
