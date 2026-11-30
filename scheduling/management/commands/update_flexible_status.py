from django.core.management.base import BaseCommand
from django.db.models import Q
from django.utils import timezone
from scheduling.models import FlexibleBooking

class Command(BaseCommand):
    help = "update flexible booking status."

    def handle(self, *args, **options):
        now = timezone.localtime()
        date_today = now.date()
        time_now = now.time()
        completed = FlexibleBooking.objects.filter(Q(session_date__lt=date_today)|Q(session_date=date_today, 
        end_time__lte=time_now), status="confirmed").update(status="completed", updated_at=now)
        self.stdout.write(self.style.SUCCESS(f"updated {completed} flexible booking(s)."))