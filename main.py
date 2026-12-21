from web.app import app

if __name__ == "__main__":
    import uvicorn
    from core.config_manager import ConfigManager
    config=ConfigManager()
    uvicorn.run("main:app",host=config.get("server.host","127.0.0.1"),port=int(config.get("server.port",8765)),workers=1,reload=False)
