const { clearSessionCookie, originIsSame } = require('../lib/auth');
module.exports = function logout(req, res) {
  if (req.method !== 'POST') return res.status(405).json({error:'Method not allowed'});
  if (!originIsSame(req)) return res.status(403).json({error:'Origin rejected'});
  clearSessionCookie(res);
  return res.status(200).json({logged_out:true});
};
