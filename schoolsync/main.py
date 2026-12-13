"""Entry point for uvicorn: `uvicorn schoolsync.main:app`."""
from .api.app import create_app

app = create_app()
