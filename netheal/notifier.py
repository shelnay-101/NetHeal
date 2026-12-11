"""Email notifications (report 3.8): one email per event/type, every email logged in email_logs."""
import logging
import smtplib
from email.message import EmailMessage

log = logging.getLogger("netheal.mail")

SUBJECTS = {
    "failure": "[NetHeal] FAILURE: {ftype} on {where}",
    "recovery_success": "[NetHeal] RECOVERED: {ftype} on {where}",
    "recovery_failed": "[NetHeal] MANUAL ACTION NEEDED: {ftype} on {where}",
    "resolved": "[NetHeal] CLEARED: {ftype} on {where}",
}


class Notifier:
    def __init__(self, cfg, repo):
        self.cfg, self.repo = cfg, repo

    def send(self, kind, failure, recovery_note=""):
        """failure: row from Repo.failure(). Sends at most one email per (failure, kind)."""
        fid = failure["failure_id"]
        if self.repo.email_sent(fid, kind):
            return
        where = failure["hostname"] + (f" {failure['interface_name']}" if failure.get("interface_name") else "")
        subject = SUBJECTS[kind].format(ftype=failure["failure_type"], where=where)
        body = (
            f"Device:        {failure['hostname']}\n"
            f"Interface:     {failure.get('interface_name') or '-'}\n"
            f"Failure type:  {failure['failure_type']}\n"
            f"Detected at:   {failure['detected_at']} UTC\n"
            f"Status:        {failure['status']}\n"
            f"Details:       {failure.get('description') or '-'}\n"
            + (f"Recovery:      {recovery_note}\n" if recovery_note else "")
            + "\nPlease check the NetHeal dashboard for details.\n")
        to = self.cfg.MAIL_TO
        if not (self.cfg.SMTP_HOST and to):
            self.repo.add_email_log(fid, kind, to or "-", "skipped: SMTP_HOST / ADMIN_EMAIL not configured")
            log.info("email skipped (not configured): %s", subject)
            return
        msg = EmailMessage()
        msg["Subject"], msg["From"], msg["To"] = subject, self.cfg.MAIL_FROM, to
        msg.set_content(body)
        try:
            with smtplib.SMTP(self.cfg.SMTP_HOST, self.cfg.SMTP_PORT, timeout=10) as s:
                if self.cfg.SMTP_STARTTLS:
                    s.starttls()
                if self.cfg.SMTP_USER:
                    s.login(self.cfg.SMTP_USER, self.cfg.SMTP_PASSWORD)
                s.send_message(msg)
            self.repo.add_email_log(fid, kind, to, "sent")
        except Exception as e:  # never let mail problems stop monitoring
            log.warning("email failed: %s", e)
            self.repo.add_email_log(fid, kind, to, f"failed: {e}")
