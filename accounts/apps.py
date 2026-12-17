import os
import sys

from django.apps import AppConfig


class AccountsConfig(AppConfig):
    name = 'accounts'

    def ready(self):
        if (
            'VERCEL' not in os.environ
            and 'runserver' in sys.argv
            and (os.environ.get('RUN_MAIN') == 'true' or '--noreload' in sys.argv)
        ):
            from config.appointment_emails import start_local_reminder_daemon
            start_local_reminder_daemon()
