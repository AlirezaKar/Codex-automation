const { safeEqual, issueSession, setSessionCookie, originIsSame } = require('../lib/auth');

module.exports = function login(req, res) {
  if (req.method !== 'POST') return res.status(405).json({error:'Method not allowed'});
  if (!originIsSame(req)) return res.status(403).json({error:'Origin rejected'});
  const password = process.env.CWM_UI_PASSWORD;
  const secret = process.env.CWM_UI_SESSION_SECRET;
  if (!password || !secret || Buffer.byteLength(password)<16 || Buffer.byteLength(secret)<32) return res.status(503).json({error:'Configure a UI password of at least 16 bytes and a session secret of at least 32 bytes'});
  const submitted = req.body && typeof req.body.password === 'string' ? req.body.password : '';
  if (!safeEqual(submitted, password)) return res.status(401).json({error:'Incorrect password'});
  setSessionCookie(res, issueSession(secret));
  return res.status(200).json({authenticated:true});
};
