"""
SehatHub - Email OTP Verification & Password Reset Service
Implements OWASP-compliant 6-digit OTP verification:
- Cryptographically random 6-digit codes via `secrets`
- HMAC-SHA256 hashed OTPs in MySQL (never stored in plain text)
- 5-minute expiry, 60-second resend cooldown, max 5 attempts before invalidation
- Gmail/SMTP delivery with optional terminal dev fallback when SMTP credentials are absent
"""

import hashlib
import hmac
import os
import secrets
import smtplib
import ssl
import threading
from datetime import datetime, timedelta
from email.message import EmailMessage

OTP_EXPIRY_MINUTES = 5
OTP_RESEND_COOLDOWN_SECONDS = 60
OTP_MAX_ATTEMPTS = 5

_schema_lock = threading.Lock()
_schema_ready = False


def ensure_otp_schema(connection):
    """
    Idempotently ensures `users.email_verified` and `email_otps` exist.
    Existing accounts default to `email_verified = 1` so seeded/staff logins never break.
    """
    global _schema_ready
    if _schema_ready:
        return

    with _schema_lock:
        if _schema_ready:
            return
        cursor = connection.cursor()
        try:
            cursor.execute("SHOW COLUMNS FROM users LIKE 'email_verified'")
            if not cursor.fetchone():
                cursor.execute(
                    "ALTER TABLE users ADD COLUMN email_verified TINYINT(1) NOT NULL DEFAULT 1"
                )

            cursor.execute("""
                CREATE TABLE IF NOT EXISTS email_otps (
                    otp_id INT AUTO_INCREMENT PRIMARY KEY,
                    email VARCHAR(100) NOT NULL,
                    purpose ENUM('signup', 'reset') NOT NULL,
                    otp_hash VARCHAR(64) NOT NULL,
                    attempts INT NOT NULL DEFAULT 0,
                    expires_at DATETIME NOT NULL,
                    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    INDEX idx_email_purpose (email, purpose)
                ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
            """)
            connection.commit()
            _schema_ready = True
        finally:
            cursor.close()


def _hash_otp(email, purpose, otp_code):
    secret = (os.getenv('JWT_SECRET_KEY') or os.getenv('SECRET_KEY') or 'sehathub-otp-salt').encode('utf-8')
    msg = f"{email.strip().lower()}:{purpose}:{otp_code}".encode('utf-8')
    return hmac.new(secret, msg, hashlib.sha256).hexdigest()


def _send_otp_email(recipient_email, otp_code, purpose):
    """
    Dispatches the 6-digit OTP over SMTP (TLS/SSL).
    Returns (sent_via_smtp: bool, info_message: str).
    """
    smtp_host = os.getenv('SMTP_HOST', 'smtp.gmail.com').strip()
    smtp_port = int(os.getenv('SMTP_PORT', '465'))
    smtp_email = os.getenv('SMTP_EMAIL', '').strip()
    smtp_password = os.getenv('SMTP_PASSWORD', '').strip()
    dev_fallback = os.getenv('OTP_DEV_FALLBACK', 'True').lower() in ('true', '1', 't')

    subject = (
        'SehatHub — Verify Your Email Address'
        if purpose == 'signup'
        else 'SehatHub — Password Reset Verification Code'
    )
    action_label = 'complete your registration' if purpose == 'signup' else 'reset your password'

    html_body = f"""
    <div style="font-family: Arial, sans-serif; max-width: 520px; margin: auto; border: 1px solid #dbe6fb; border-radius: 12px; overflow: hidden;">
      <div style="background: linear-gradient(120deg, #0B1426 0%, #0A2A5E 100%); padding: 20px; color: #ffffff;">
        <h2 style="margin: 0; font-size: 20px;">SehatHub Pharmacy</h2>
        <p style="margin: 4px 0 0; color: #a9c6f0; font-size: 13px;">Secure Account Verification</p>
      </div>
      <div style="padding: 24px; background: #ffffff; color: #0a1930;">
        <p style="font-size: 14px; line-height: 1.6;">Use the verification code below to {action_label}:</p>
        <div style="margin: 20px 0; padding: 16px; background: #eef3fc; border-radius: 10px; text-align: center; letter-spacing: 8px; font-size: 28px; font-weight: bold; color: #003d9b;">
          {otp_code}
        </div>
        <p style="font-size: 12px; color: #434654;">This code expires in {OTP_EXPIRY_MINUTES} minutes. Never share this code with anyone.</p>
      </div>
    </div>
    """

    if not smtp_email or not smtp_password:
        if dev_fallback:
            print(f"\n[SehatHub OTP DEV FALLBACK] Email: {recipient_email} | Purpose: {purpose} | OTP: {otp_code}\n")
            return True, 'Verification code generated (SMTP not configured; logged on server console).'
        return False, 'Email service is not configured on the server.'

    msg = EmailMessage()
    msg['Subject'] = subject
    msg['From'] = f"SehatHub Security <{smtp_email}>"
    msg['To'] = recipient_email
    msg.set_content(f"Your SehatHub verification code is {otp_code}. It expires in {OTP_EXPIRY_MINUTES} minutes.")
    msg.add_alternative(html_body, subtype='html')

    try:
        context = ssl.create_default_context()
        if smtp_port == 465:
            with smtplib.SMTP_SSL(smtp_host, smtp_port, context=context, timeout=10) as server:
                server.login(smtp_email, smtp_password)
                server.send_message(msg)
        else:
            with smtplib.SMTP(smtp_host, smtp_port, timeout=10) as server:
                server.starttls(context=context)
                server.login(smtp_email, smtp_password)
                server.send_message(msg)
        return True, 'Verification code sent to your email.'
    except Exception as e:
        print(f"[SMTP Error] {e}")
        if dev_fallback:
            print(f"\n[SehatHub OTP DEV FALLBACK] Email: {recipient_email} | Purpose: {purpose} | OTP: {otp_code}\n")
            return True, 'SMTP unavailable; verification code logged on server console.'
        return False, 'Failed to send verification email. Please try again later.'


def issue_email_otp(connection, email, purpose='signup', enforce_cooldown=True):
    """
    Creates, hashes, stores, and emails a 6-digit OTP.
    Returns (success: bool, message: str, status_code: int).
    """
    ensure_otp_schema(connection)
    cleaned_email = email.strip().lower()
    cursor = connection.cursor(dictionary=True)

    try:
        if enforce_cooldown:
            cursor.execute(
                """SELECT created_at FROM email_otps
                   WHERE email = %s AND purpose = %s
                   ORDER BY otp_id DESC LIMIT 1""",
                (cleaned_email, purpose),
            )
            last = cursor.fetchone()
            if last and last['created_at']:
                elapsed = (datetime.now() - last['created_at']).total_seconds()
                if elapsed < OTP_RESEND_COOLDOWN_SECONDS:
                    wait_sec = max(1, int(OTP_RESEND_COOLDOWN_SECONDS - elapsed))
                    return False, f'Please wait {wait_sec}s before requesting a new code.', 429

        otp_code = f"{secrets.randbelow(900000) + 100000}"
        otp_hash = _hash_otp(cleaned_email, purpose, otp_code)
        expires_at = datetime.now() + timedelta(minutes=OTP_EXPIRY_MINUTES)

        cursor.execute(
            "DELETE FROM email_otps WHERE email = %s AND purpose = %s",
            (cleaned_email, purpose),
        )
        cursor.execute(
            """INSERT INTO email_otps (email, purpose, otp_hash, attempts, expires_at)
               VALUES (%s, %s, %s, 0, %s)""",
            (cleaned_email, purpose, otp_hash, expires_at),
        )
        connection.commit()

        sent, msg = _send_otp_email(cleaned_email, otp_code, purpose)
        if not sent:
            return False, msg, 502
        return True, msg, 200
    finally:
        cursor.close()


def verify_email_otp(connection, email, otp_code, purpose='signup', consume=True):
    """
    Validates a submitted 6-digit OTP using constant-time HMAC comparison.
    Locks/invalidates the OTP after OTP_MAX_ATTEMPTS wrong guesses.
    Returns (is_valid: bool, error_message: str | None).
    """
    ensure_otp_schema(connection)
    cleaned_email = email.strip().lower()
    cleaned_otp = (otp_code or '').strip()

    if not cleaned_otp.isdigit() or len(cleaned_otp) != 6:
        return False, 'Please enter a valid 6-digit verification code.'

    cursor = connection.cursor(dictionary=True)
    try:
        cursor.execute(
            """SELECT otp_id, otp_hash, attempts, expires_at
               FROM email_otps
               WHERE email = %s AND purpose = %s
               ORDER BY otp_id DESC LIMIT 1""",
            (cleaned_email, purpose),
        )
        record = cursor.fetchone()
        if not record:
            return False, 'No active verification code found. Please request a new code.'

        if record['expires_at'] < datetime.now():
            cursor.execute("DELETE FROM email_otps WHERE otp_id = %s", (record['otp_id'],))
            connection.commit()
            return False, 'Verification code has expired. Please request a new one.'

        if record['attempts'] >= OTP_MAX_ATTEMPTS:
            cursor.execute("DELETE FROM email_otps WHERE otp_id = %s", (record['otp_id'],))
            connection.commit()
            return False, 'Too many wrong attempts. Please request a new verification code.'

        expected_hash = _hash_otp(cleaned_email, purpose, cleaned_otp)
        if not hmac.compare_digest(record['otp_hash'], expected_hash):
            new_attempts = record['attempts'] + 1
            if new_attempts >= OTP_MAX_ATTEMPTS:
                cursor.execute("DELETE FROM email_otps WHERE otp_id = %s", (record['otp_id'],))
                connection.commit()
                return False, 'Too many wrong attempts. Please request a new verification code.'
            cursor.execute(
                "UPDATE email_otps SET attempts = %s WHERE otp_id = %s",
                (new_attempts, record['otp_id']),
            )
            connection.commit()
            remaining = OTP_MAX_ATTEMPTS - new_attempts
            return False, f'Invalid code. {remaining} attempt(s) remaining.'

        if consume:
            cursor.execute("DELETE FROM email_otps WHERE otp_id = %s", (record['otp_id'],))
            connection.commit()
        return True, None
    finally:
        cursor.close()


def send_password_reset_link(recipient_email, reset_link):
    """Sends a password reset URL via SMTP (with terminal fallback in dev mode)."""
    smtp_host = os.getenv('SMTP_HOST', 'smtp.gmail.com').strip()
    smtp_port = int(os.getenv('SMTP_PORT', '465'))
    smtp_email = os.getenv('SMTP_EMAIL', '').strip()
    smtp_password = os.getenv('SMTP_PASSWORD', '').strip()
    dev_fallback = os.getenv('OTP_DEV_FALLBACK', 'True').lower() in ('true', '1', 't')

    if not smtp_email or not smtp_password:
        if dev_fallback:
            print(f"\n[SehatHub RESET LINK DEV FALLBACK] Email: {recipient_email} | Link: {reset_link}\n")
        return

    msg = EmailMessage()
    msg['Subject'] = 'SehatHub — Reset Your Password'
    msg['From'] = f"SehatHub Security <{smtp_email}>"
    msg['To'] = recipient_email
    msg.set_content(f"Reset your SehatHub password using this link (expires in 30 minutes): {reset_link}")

    try:
        context = ssl.create_default_context()
        if smtp_port == 465:
            with smtplib.SMTP_SSL(smtp_host, smtp_port, context=context, timeout=10) as server:
                server.login(smtp_email, smtp_password)
                server.send_message(msg)
        else:
            with smtplib.SMTP(smtp_host, smtp_port, timeout=10) as server:
                server.starttls(context=context)
                server.login(smtp_email, smtp_password)
                server.send_message(msg)
    except Exception as e:
        print(f"[SMTP Reset Link Error] {e}")
        if dev_fallback:
            print(f"\n[SehatHub RESET LINK DEV FALLBACK] Email: {recipient_email} | Link: {reset_link}\n")

