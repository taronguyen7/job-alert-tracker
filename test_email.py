
import os
import smtplib
import ssl
from email.message import EmailMessage

sender = os.environ["EMAIL_ADDRESS"]
password = os.environ["EMAIL_PASSWORD"]
recipient = os.environ["EMAIL_RECIPIENT"]

message = EmailMessage()
message["Subject"] = "Job Alert Tracker - Test Successful"
message["From"] = sender
message["To"] = recipient

message.set_content(
    "Your Job Alert Tracker email system is working!\n\n"
    "Future matching job openings will be sent to this inbox."
)

with smtplib.SMTP_SSL(
    "smtp.gmail.com",
    465,
    context=ssl.create_default_context(),
    timeout=30
) as server:
    server.login(sender, password)
    server.send_message(message)

print("Test email sent successfully.")
