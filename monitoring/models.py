from django.db import models


class Alert(models.Model):
    """One alert the team was notified of (REQ-OBS-003); also keeps the same alert from going out twice per period.

    Written by monitoring.alerts.notify only; the Super Admin sees them under /admin/ → Alerts.
    """

    # E.g. "error_rate" or "sync_failed:BMF".
    kind = models.CharField(max_length=30)
    # Start of the hour (or day) the alert belongs to; one alert per kind and period.
    window_start = models.DateTimeField()
    sent_at = models.DateTimeField()
    subject = models.CharField(max_length=200)
    body = models.TextField()

    class Meta:
        ordering = ["-sent_at"]
        constraints = [models.UniqueConstraint(fields=["kind", "window_start"], name="one_alert_per_kind_and_period")]

    def __str__(self):
        return f"{self.sent_at:%Y-%m-%d %H:%M} {self.subject}"
