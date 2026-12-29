"""
SehatHub - Shared input validation helpers.

Centralizes validation rules used across Web routes and Mobile REST APIs:
- Full name & Pakistani mobile number validation
- Email format, disposable/temp-mail blocklist, and live MX mail-server checks
- Password strength policy
"""

import re
import shutil
import socket
import subprocess

# Pakistani mobile numbers: 03XXXXXXXXX (11 digits, starts with 03)
# or +923XXXXXXXXX / 923XXXXXXXXX (international format).
PHONE_PATTERN = re.compile(r'^(03\d{9}|(\+92|92)3\d{9})$')

# Strict email format (no spaces, valid domain labels & 2+ char TLD)
EMAIL_PATTERN = re.compile(r'^[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}$')

# Known disposable, temporary, and placeholder email domains (blocked on signup)
DISPOSABLE_EMAIL_DOMAINS = frozenset({
    'tempmail.com', 'temp-mail.org', 'temp-mail.io', 'tmpmail.org', 'tmpmail.net',
    'mailinator.com', 'mailinator.net', 'yopmail.com', 'yopmail.fr', 'yopmail.net',
    '10minutemail.com', '10minutemail.net', 'minutemail.com',
    'guerrillamail.com', 'guerrillamail.net', 'guerrillamail.org', 'sharklasers.com',
    'grr.la', 'pokemail.net', 'spam4.me',
    'throwawaymail.com', 'trashmail.com', 'trashmail.net', 'maildrop.cc',
    'getnada.com', 'nada.email', 'fakeinbox.com', 'dispostable.com',
    'mailnesia.com', 'mohmal.com', 'emailondeck.com', 'burnermail.io',
    'mintemail.com', 'mytemp.email', 'tempr.email', 'discard.email',
    'example.com', 'example.org', 'example.net', 'test.com', 'fake.com',
    'invalid.com', 'fofo.com', 'asdf.com', 'abc.com', 'xyz.com',
})

# Common reputable providers short-circuited before DNS lookup for speed
TRUSTED_MAJOR_PROVIDERS = frozenset({
    'gmail.com', 'googlemail.com', 'outlook.com', 'hotmail.com', 'live.com',
    'msn.com', 'yahoo.com', 'ymail.com', 'icloud.com', 'me.com', 'proton.me',
    'protonmail.com', 'zoho.com',
})


def is_valid_full_name(name):
    """True if `name` has >= 2 characters, no HTML angle brackets, and >= 1 letter."""
    if not name or len(name.strip()) < 2:
        return False
    if '<' in name or '>' in name:
        return False
    return bool(re.search(r'[A-Za-z]', name))


def is_valid_phone(phone):
    """True if `phone` matches a valid Pakistani mobile number."""
    if not phone:
        return False
    cleaned = phone.replace(' ', '').replace('-', '')
    return bool(PHONE_PATTERN.match(cleaned))


def is_valid_email(email):
    """Checks basic email syntax (format only, safe for login/newsletter checks)."""
    if not email or len(email) > 100:
        return False
    return bool(EMAIL_PATTERN.match(email.strip()))


def _is_disposable_domain(domain):
    """Matches exact domain or any subdomain of a blocked disposable domain."""
    parts = domain.lower().split('.')
    for i in range(len(parts) - 1):
        candidate = '.'.join(parts[i:])
        if candidate in DISPOSABLE_EMAIL_DOMAINS:
            return True
    return False


def _domain_has_mx_record(domain):
    """
    Verifies that the email domain has an active MX mail exchanger record.
    Returns:
      True  -> MX record found (or DNS tool unavailable offline)
      False -> Domain explicitly lacks an MX record
    """
    if domain in TRUSTED_MAJOR_PROVIDERS:
        return True

    nslookup_bin = shutil.which('nslookup')
    if nslookup_bin:
        try:
            proc = subprocess.run(
                [nslookup_bin, '-type=MX', domain],
                capture_output=True,
                text=True,
                timeout=3,
            )
            out_lower = (proc.stdout or '').lower()
            if 'mail exchanger' in out_lower or 'mx preference' in out_lower:
                return True
            # If DNS server itself timed out or was unreachable offline, don't false-reject
            if 'timed out' in out_lower or 'no response from server' in out_lower:
                return True
            return False
        except Exception:
            pass

    # Fallback: check whether domain resolves at all
    try:
        socket.getaddrinfo(domain, None)
        return True
    except socket.gaierror:
        return False


def validate_signup_email(email):
    """
    Strict real-world email validator for account registration:
    1. Rejects malformed addresses
    2. Rejects temporary/disposable/placeholder domains (e.g. tempmail.com, fofo.com)
    3. Rejects domains without an active MX mail server
    Returns (is_valid: bool, error_message: str | None).
    """
    if not email:
        return False, 'Email address is required.'

    cleaned = email.strip().lower()
    if not is_valid_email(cleaned):
        return False, 'Please enter a valid email address (e.g. name@gmail.com).'

    domain = cleaned.rsplit('@', 1)[1]
    if _is_disposable_domain(domain):
        return False, 'Temporary or disposable email addresses are not allowed. Please use a real email.'

    if not _domain_has_mx_record(domain):
        return False, f"The email domain '{domain}' cannot receive emails. Please enter a valid email address."

    return True, None


def password_strength_error(password):
    """
    Requires 8+ characters, at least one uppercase letter,
    one lowercase letter, and one digit.
    """
    if not password or len(password) < 8:
        return 'Password must be at least 8 characters long.'
    if not re.search(r'[A-Z]', password):
        return 'Password must include at least one uppercase letter.'
    if not re.search(r'[a-z]', password):
        return 'Password must include at least one lowercase letter.'
    if not re.search(r'\d', password):
        return 'Password must include at least one number.'
    return None
