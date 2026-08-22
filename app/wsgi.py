"""WSGI entry point for Gunicorn and other production servers."""

from .main import create_app
from .service import start_periodic_worker


app = create_app()
start_periodic_worker(app.extensions["provider_service"])
