const test = require('node:test');
const assert = require('node:assert/strict');
const { issueSession, validSession, safeEqual } = require('../lib/auth');

test('signed session is valid until expiration and tampering is rejected',()=>{
  const secret='test-session-secret';
  const now=1_800_000_000_000;
  const token=issueSession(secret,now);
  assert.equal(validSession(token,secret,now),true);
  assert.equal(validSession(token,secret,now+8*60*60*1000+1000),false);
  assert.equal(validSession(token+'x',secret,now),false);
  assert.equal(validSession(token,'wrong-secret',now),false);
});

test('constant-time comparison rejects length differences',()=>{
  assert.equal(safeEqual('same','same'),true);
  assert.equal(safeEqual('same','sames'),false);
});
