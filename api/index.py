import os
import sys
import traceback
from pathlib import Path

# Add project root to sys.path
BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.append(str(BASE_DIR))

os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'config.settings')


def _make_app():
    try:
        from django.core.wsgi import get_wsgi_application
        django_app = get_wsgi_application()

        def wsgi_wrapper(environ, start_response):
            try:
                return django_app(environ, start_response)
            except Exception:
                tb = traceback.format_exc()
                start_response('500 Internal Server Error', [('Content-Type', 'text/plain; charset=utf-8')])
                return [tb.encode('utf-8')]

        return wsgi_wrapper
    except Exception:
        boot_tb = traceback.format_exc()

        def error_wsgi(environ, start_response):
            start_response('500 Internal Server Error', [('Content-Type', 'text/plain; charset=utf-8')])
            return [boot_tb.encode('utf-8')]

        return error_wsgi


app = _make_app()
