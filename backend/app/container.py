import os

from fastapi.staticfiles import StaticFiles

from .main import app


# Register WebView after the API so /api/chat retains its streaming handler.
app.mount("/", StaticFiles(directory=os.environ["ENIGMA_WEB_ROOT"], html=True), name="webview")
