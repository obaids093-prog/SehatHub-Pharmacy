"""
SehatHub - OWASP Security Helpers
Centralized security controls: HTTP security headers, safe integer/pagination parsing,
magic-byte + Pillow image upload validation, and API rate-limiting utilities.
"""

import io
import os
import time
import threading
from functools import wraps
from PIL import Image, UnidentifiedImageError
from flask import request, jsonify


# Allowed MIME/image formats verified via Pillow headers (not just filename extension)
ALLOWED_IMAGE_FORMATS = {'JPEG', 'PNG', 'WEBP'}
MAX_UPLOAD_BYTES = 5 * 1024 * 1024  # 5 MB

# In-memory sliding-window rate limiter for API endpoints (auth, AI scanner, checkout)
_rate_lock = threading.Lock()
_rate_buckets = {}


def apply_security_headers(response):
    """
    Attaches OWASP-recommended HTTP security headers to every Flask response.
    """
    response.headers.setdefault('X-Content-Type-Options', 'nosniff')
    response.headers.setdefault('X-Frame-Options', 'SAMEORIGIN')
    response.headers.setdefault('Referrer-Policy', 'strict-origin-when-cross-origin')
    response.headers.setdefault('Permissions-Policy', 'camera=(self), microphone=(), geolocation=()')

    # Apply HSTS only when served over HTTPS in production
    if request.is_secure:
        response.headers.setdefault('Strict-Transport-Security', 'max-age=31536000; includeSubDomains')

    # For JSON API responses, disable caching and enforce strict CSP
    if request.path.startswith('/api/'):
        response.headers['Cache-Control'] = 'no-store, no-cache, must-revalidate, max-age=0'
        response.headers['Pragma'] = 'no-cache'
        response.headers.setdefault('Content-Security-Policy', "default-src 'none'; frame-ancestors 'none'")
    else:
        # Web template CSP compatible with Tailwind CDN, Google Fonts, Chart.js, and inline scripts
        response.headers.setdefault(
            'Content-Security-Policy',
            "default-src 'self'; "
            "script-src 'self' 'unsafe-inline' https://cdn.tailwindcss.com https://cdn.jsdelivr.net; "
            "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
            "font-src 'self' https://fonts.gstatic.com data:; "
            "img-src 'self' data: blob: https:; "
            "connect-src 'self'; "
            "frame-ancestors 'self';"
        )

    return response


def get_client_ip():
    """
    Extracts client IP safely. Uses X-Forwarded-For first hop only when behind a trusted proxy,
    otherwise falls back to request.remote_addr.
    """
    if os.getenv('TRUST_PROXY', 'False').lower() in ('true', '1', 't'):
        forwarded = request.headers.get('X-Forwarded-For', '')
        if forwarded:
            return forwarded.split(',')[0].strip()
    return request.remote_addr or 'unknown'


def api_rate_limit(scope, max_requests=30, window_seconds=60):
    """
    Decorator for Flask API endpoints to mitigate brute-force and resource-exhaustion abuse (OWASP A04).
    """
    def decorator(f):
        @wraps(f)
        def wrapped(*args, **kwargs):
            ip = get_client_ip()
            key = f"{scope}:{ip}"
            now = time.time()

            with _rate_lock:
                timestamps = _rate_buckets.get(key, [])
                timestamps = [t for t in timestamps if now - t < window_seconds]
                if len(timestamps) >= max_requests:
                    retry_after = max(1, int(window_seconds - (now - timestamps[0])))
                    resp = jsonify({
                        'success': False,
                        'error': 'Too many requests. Please slow down and try again shortly.',
                        'retry_after_seconds': retry_after,
                    })
                    resp.status_code = 429
                    resp.headers['Retry-After'] = str(retry_after)
                    return resp
                timestamps.append(now)
                _rate_buckets[key] = timestamps

            return f(*args, **kwargs)
        return wrapped
    return decorator


def validate_image_upload(file_storage, max_bytes=MAX_UPLOAD_BYTES, allow_pdf=False):
    """
    Validates an uploaded file beyond filename extensions (OWASP A04/A05):
    - Checks presence and non-empty stream
    - Enforces byte size limit before saving
    - Inspects magic bytes / Pillow image decoding to block disguised executables/scripts
    Returns (is_valid: bool, error_message: str | None, normalized_ext: str | None).
    """
    if not file_storage or not file_storage.filename:
        return False, 'No file selected.', None

    filename = file_storage.filename
    if '.' not in filename:
        return False, 'File must have a valid extension.', None

    ext = filename.rsplit('.', 1)[1].lower()
    allowed_exts = {'jpg', 'jpeg', 'png', 'webp'}
    if allow_pdf:
        allowed_exts.add('pdf')

    if ext not in allowed_exts:
        return False, f"Unsupported file format. Allowed: {', '.join(sorted(allowed_exts)).upper()}.", None

    # Read bytes safely and enforce size cap
    file_storage.stream.seek(0)
    raw_bytes = file_storage.stream.read(max_bytes + 1)
    file_storage.stream.seek(0)

    if len(raw_bytes) == 0:
        return False, 'Uploaded file is empty.', None
    if len(raw_bytes) > max_bytes:
        max_mb = max_bytes // (1024 * 1024)
        return False, f'File size exceeds maximum limit of {max_mb}MB.', None

    if ext == 'pdf':
        if not raw_bytes.startswith(b'%PDF-'):
            return False, 'Invalid PDF file signature.', None
        return True, None, 'pdf'

    # Verify actual image binary structure using Pillow
    try:
        with Image.open(io.BytesIO(raw_bytes)) as img:
            img_format = (img.format or '').upper()
            img.verify()
        if img_format not in ALLOWED_IMAGE_FORMATS:
            return False, 'Uploaded file is not a valid JPG, PNG, or WEBP image.', None
    except (UnidentifiedImageError, Exception):
        return False, 'Corrupted or invalid image file.', None

    return True, None, ext


def parse_bounded_int(value, default=1, min_val=1, max_val=100):
    """Safely parses an integer query parameter within [min_val, max_val]."""
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return default
    return max(min_val, min(parsed, max_val))
