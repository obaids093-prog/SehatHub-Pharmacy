"""
SehatHub - JWT Authentication Utility for Mobile & API Clients
Implements OWASP A01/A02/A07 best practices:
- Separate short-lived Access Tokens (default 2 hours) and Refresh Tokens (default 14 days)
- Unique JTI token IDs and explicit token_type claims (prevents refresh token misuse)
- Server-side database re-validation of user existence & is_active flag on every protected request
"""

import os
import uuid
from datetime import datetime, timedelta, timezone
from functools import wraps
import jwt
from flask import request, jsonify, g, current_app
from config.database import get_db_connection

JWT_ALGORITHM = 'HS256'
JWT_ISSUER = 'sehathub-api'
ACCESS_TOKEN_MINUTES = int(os.getenv('JWT_ACCESS_MINUTES', '120'))
REFRESH_TOKEN_DAYS = int(os.getenv('JWT_REFRESH_DAYS', '14'))


def _get_jwt_secret():
    """
    Returns dedicated JWT_SECRET_KEY if configured, otherwise falls back to Flask app.secret_key.
    """
    env_secret = os.getenv('JWT_SECRET_KEY', '').strip()
    if env_secret:
        return env_secret
    return current_app.secret_key


def create_access_token(user):
    """Generates a short-lived signed JWT access token for a user record."""
    now = datetime.now(timezone.utc)
    payload = {
        'sub': str(user['user_id']),
        'role': user['role'],
        'name': user['full_name'],
        'token_type': 'access',
        'iss': JWT_ISSUER,
        'jti': str(uuid.uuid4()),
        'iat': now,
        'exp': now + timedelta(minutes=ACCESS_TOKEN_MINUTES),
    }
    return jwt.encode(payload, _get_jwt_secret(), algorithm=JWT_ALGORITHM)


def create_refresh_token(user):
    """Generates a longer-lived signed JWT refresh token for rotating access tokens."""
    now = datetime.now(timezone.utc)
    payload = {
        'sub': str(user['user_id']),
        'token_type': 'refresh',
        'iss': JWT_ISSUER,
        'jti': str(uuid.uuid4()),
        'iat': now,
        'exp': now + timedelta(days=REFRESH_TOKEN_DAYS),
    }
    return jwt.encode(payload, _get_jwt_secret(), algorithm=JWT_ALGORITHM)


def decode_token(token, expected_type='access'):
    """
    Validates signature, expiration, issuer, and token_type.
    Returns decoded claims dict or raises jwt.PyJWTError.
    """
    claims = jwt.decode(
        token,
        _get_jwt_secret(),
        algorithms=[JWT_ALGORITHM],
        issuer=JWT_ISSUER,
        options={'require': ['sub', 'exp', 'iat', 'iss', 'token_type']},
    )
    if claims.get('token_type') != expected_type:
        raise jwt.InvalidTokenError('Invalid token type')
    return claims


def _extract_bearer_token():
    auth_header = request.headers.get('Authorization', '')
    if not auth_header.startswith('Bearer '):
        return None
    return auth_header[7:].strip() or None


def jwt_required(allowed_roles=None):
    """
    Decorator protecting REST API endpoints.
    Verifies Bearer JWT, confirms user still exists and is_active=1 in MySQL,
    and optionally enforces role-based access control (RBAC).
    Populates g.current_user = {'user_id', 'full_name', 'email', 'role', 'phone'}.
    """
    if isinstance(allowed_roles, str):
        allowed_set = {allowed_roles}
    elif allowed_roles is not None:
        allowed_set = set(allowed_roles)
    else:
        allowed_set = None

    def decorator(f):
        @wraps(f)
        def wrapped(*args, **kwargs):
            token = _extract_bearer_token()
            if not token:
                return jsonify({'success': False, 'error': 'Authentication token missing.'}), 401

            try:
                claims = decode_token(token, expected_type='access')
                user_id = int(claims['sub'])
            except jwt.ExpiredSignatureError:
                return jsonify({'success': False, 'error': 'Token expired.', 'code': 'TOKEN_EXPIRED'}), 401
            except (jwt.PyJWTError, ValueError):
                return jsonify({'success': False, 'error': 'Invalid authentication token.'}), 401

            connection = get_db_connection()
            if connection is None:
                return jsonify({'success': False, 'error': 'Database connection failed.'}), 500

            try:
                cursor = connection.cursor(dictionary=True)
                cursor.execute(
                    "SELECT user_id, full_name, email, phone, role, is_active FROM users WHERE user_id = %s",
                    (user_id,)
                )
                user = cursor.fetchone()
                cursor.close()
            finally:
                connection.close()

            if not user or not user['is_active']:
                return jsonify({'success': False, 'error': 'Account is inactive or not found.'}), 401

            if allowed_set is not None and user['role'] not in allowed_set:
                return jsonify({'success': False, 'error': 'Forbidden: insufficient permissions.'}), 403

            g.current_user = user
            return f(*args, **kwargs)
        return wrapped
    return decorator
