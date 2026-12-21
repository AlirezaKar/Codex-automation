const { Readable } = require('node:stream');
const { isAuthenticated, cookieValue, originIsSame } = require('../../lib/auth');

module.exports = async function proxy(req, res) {
  if (!isAuthenticated(req)) return res.status(401).json({error:'Sign in to use the remote dashboard'});
  if (!['GET','HEAD'].includes(req.method) && !originIsSame(req)) return res.status(403).json({error:'Origin rejected'});
  if (!['GET','POST','PATCH','DELETE'].includes(req.method)) return res.status(405).json({error:'Method not allowed'});
  const backend = process.env.CWM_BACKEND_URL;
  const accessId = process.env.CWM_CF_ACCESS_CLIENT_ID;
  const accessSecret = process.env.CWM_CF_ACCESS_CLIENT_SECRET;
  if (!backend || !accessId || !accessSecret) return res.status(503).json({error:'Secure Windows worker connection is not configured'});
  let backendUrl;
  try { backendUrl = new URL(backend); } catch { return res.status(503).json({error:'Invalid worker endpoint'}); }
  if (backendUrl.protocol !== 'https:') return res.status(503).json({error:'Worker endpoint must use HTTPS'});
  const segments = req.query.path;
  const path = Array.isArray(segments) ? segments : (segments ? [segments] : []);
  if (path[0] !== 'api' || path[1] !== 'v1' || path.some(part => part === '..' || part === '.' || part.includes('/'))) {
    return res.status(404).json({error:'Only the workflow API is proxied'});
  }
  const incoming = new URL(req.url, 'https://remote-ui.invalid');
  backendUrl.pathname = `/${path.map(encodeURIComponent).join('/')}`;
  backendUrl.search = incoming.search;
  const headers = {
    'CF-Access-Client-Id': accessId,
    'CF-Access-Client-Secret': accessSecret,
    'X-Forwarded-Proto': 'https',
    'Accept': req.headers.accept || 'application/json',
  };
  if (req.headers['content-type']) headers['Content-Type'] = req.headers['content-type'];
  const csrf = req.headers['x-csrf-token'];
  const csrfCookie = cookieValue(req, 'cwm_csrf');
  if (csrf) headers['X-CSRF-Token'] = csrf;
  if (csrfCookie) headers.Cookie = `cwm_csrf=${encodeURIComponent(csrfCookie)}`;
  const init = {method:req.method,headers,redirect:'manual',signal:AbortSignal.timeout(55000)};
  if (!['GET','HEAD'].includes(req.method)) {
    if (typeof req.body === 'string' || Buffer.isBuffer(req.body)) init.body = req.body;
    else if (req.body !== undefined) { init.body = JSON.stringify(req.body); headers['Content-Type']='application/json'; }
  }
  try {
    const upstream = await fetch(backendUrl, init);
    res.status(upstream.status);
    res.setHeader('Cache-Control','no-store');
    for (const header of ['content-type','set-cookie','www-authenticate']) {
      const value = upstream.headers.get(header);
      if (value) res.setHeader(header, value);
    }
    if (upstream.headers.get('content-type')?.includes('text/event-stream')) {
      res.setHeader('Connection','keep-alive');
      Readable.fromWeb(upstream.body).pipe(res);
      return;
    }
    const body = Buffer.from(await upstream.arrayBuffer());
    return res.end(body);
  } catch (error) {
    const status = error && error.name === 'TimeoutError' ? 504 : 502;
    return res.status(status).json({error:status===504?'Worker request timed out':'Could not reach the Windows worker'});
  }
};
