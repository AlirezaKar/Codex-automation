import asyncio
from core.app_server import CodexAppServer


def test_account_and_rate_limit_requests_use_protocol_methods():
    server=CodexAppServer()
    calls=[]
    async def request(method,params=None):
        calls.append((method,params))
        if method=='account/read':return {'account':{'id':'account-1','authMode':'chatgpt'}}
        return {'rateLimits':{'primary':{'usedPercent':0}}}
    server.request=request
    assert asyncio.run(server.is_authenticated()) is True
    limits=asyncio.run(server.get_rate_limits())
    assert 'rateLimits' in limits
    assert calls==[('account/read',{'refresh':True}),('account/rateLimits/read',{})]


def test_api_key_authentication_is_rejected():
    server=CodexAppServer()
    async def request(method,params=None):return {'account':{'authMode':'apiKey','authenticated':True}}
    server.request=request
    assert asyncio.run(server.is_authenticated()) is False
