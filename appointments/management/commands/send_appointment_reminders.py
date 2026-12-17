from django.core.management.base import BaseCommand

from config.appointment_emails import process_due_appointment_reminders


class Command(BaseCommand):
    help = "Process and send due 24-hour and 2-hour appointment reminder emails to patients and doctors."

    def handle(self, *args, **options):
        sent_count = process_due_appointment_reminders(limit=100)
        self.stdout.write(self.style.SUCCESS(f"Processed due appointment reminders. Emails sent: {sent_count}"))
