"""
SehatHub API v1 - Authentication Endpoints
Handles JWT login, customer signup with disposable/MX email checks,
6-digit Email OTP verification, password reset via OTP, token refresh, and profile updates.
"""

import bcrypt
import jwt
from flask import request, jsonify, g
from config.database import get_db_connection
from routes.api import api_bp, serialize_row
from utils.email_otp import ensure_otp_schema, issue_email_otp, verify_email_otp
from utils.jwt_auth import (
    create_access_token,
    create_refresh_token,
    decode_token,
    jwt_required,
)
from utils.rate_limit import is_locked_out, record_failed_attempt, clear_attempts
from utils.security import api_rate_limit, get_client_ip
from utils.validators import (
    is_valid_email,
    is_valid_full_name,
    is_valid_phone,
    password_strength_error,
    validate_signup_email,
)


@api_bp.route('/auth/signup', methods=['POST'])
@api_rate_limit('api_signup', max_requests=10, window_seconds=300)
def api_signup():
    """
    Registers an unverified customer account after strict email & password validation,
    then sends a 6-digit OTP to verify email ownership before issuing JWTs.
    """
    data = request.get_json(silent=True) or {}
    full_name = (data.get('full_name') or '').strip()
    email = (data.get('email') or '').strip().lower()
    phone = (data.get('phone') or '').strip()
    password = data.get('password') or ''
    address = (data.get('address') or '').strip() or None
    city = (data.get('city') or '').strip() or None

    if not is_valid_full_name(full_name):
        return jsonify({'success': False, 'error': 'Please enter a valid full name (at least 2 letters).'}), 400

    email_ok, email_err = validate_signup_email(email)
    if not email_ok:
        return jsonify({'success': False, 'error': email_err}), 400

    if not is_valid_phone(phone):
        return jsonify({'success': False, 'error': 'Please enter a valid Pakistani mobile number (e.g. 03001234567).'}), 400

    pw_err = password_strength_error(password)
    if pw_err:
        return jsonify({'success': False, 'error': pw_err}), 400

    connection = get_db_connection()
    if not connection:
        return jsonify({'success': False, 'error': 'Database connection failed.'}), 500

    try:
        ensure_otp_schema(connection)
        cursor = connection.cursor(dictionary=True)
        cursor.execute("SELECT user_id, email_verified FROM users WHERE email = %s", (email,))
        existing = cursor.fetchone()
        if existing:
            cursor.close()
            if not existing.get('email_verified', 1):
                # Re-issue verification OTP for unfinished signup without revealing details unnecessarily
                issue_email_otp(connection, email, purpose='signup', enforce_cooldown=True)
                return jsonify({
                    'success': True,
                    'requires_verification': True,
                    'email': email,
                    'message': 'A verification code has been sent to your email.',
                }), 200
            return jsonify({'success': False, 'error': 'An account with this email already exists.'}), 409

        password_hash = bcrypt.hashpw(password.encode('utf-8'), bcrypt.gensalt()).decode('utf-8')
        cursor.execute(
            """INSERT INTO users (full_name, email, password_hash, phone, role, is_active, email_verified)
               VALUES (%s, %s, %s, %s, 'customer', 1, 0)""",
            (full_name, email, password_hash, phone)
        )
        new_user_id = cursor.lastrowid

        cursor.execute(
            "INSERT INTO customers (user_id, address, city) VALUES (%s, %s, %s)",
            (new_user_id, address, city)
        )
        connection.commit()
        cursor.close()

        otp_ok, otp_msg, otp_status = issue_email_otp(connection, email, purpose='signup', enforce_cooldown=False)
        if not otp_ok:
            return jsonify({'success': False, 'error': otp_msg}), otp_status

        return jsonify({
            'success': True,
            'requires_verification': True,
            'email': email,
            'message': 'Account created! Enter the 6-digit code sent to your email to verify.',
        }), 201
    except Exception as e:
        connection.rollback()
        print(f"[API Signup Error] {e}")
        return jsonify({'success': False, 'error': 'Failed to create account.'}), 500
    finally:
        connection.close()


@api_bp.route('/auth/verify-otp', methods=['POST'])
@api_rate_limit('api_verify_otp', max_requests=15, window_seconds=300)
def api_verify_otp():
    """Verifies a 6-digit signup OTP, activates email_verified=1, and issues JWT tokens."""
    data = request.get_json(silent=True) or {}
    email = (data.get('email') or '').strip().lower()
    otp_code = (data.get('otp') or '').strip()

    if not is_valid_email(email):
        return jsonify({'success': False, 'error': 'Valid email is required.'}), 400

    connection = get_db_connection()
    if not connection:
        return jsonify({'success': False, 'error': 'Database connection failed.'}), 500

    try:
        ensure_otp_schema(connection)
        ok, err_msg = verify_email_otp(connection, email, otp_code, purpose='signup', consume=True)
        if not ok:
            return jsonify({'success': False, 'error': err_msg}), 400

        cursor = connection.cursor(dictionary=True)
        cursor.execute(
            "UPDATE users SET email_verified = 1 WHERE email = %s",
            (email,),
        )
        connection.commit()

        cursor.execute(
            "SELECT user_id, full_name, email, phone, role, is_active FROM users WHERE email = %s",
            (email,),
        )
        user = cursor.fetchone()
        cursor.close()

        if not user or not user['is_active']:
            return jsonify({'success': False, 'error': 'Account not found or inactive.'}), 404

        user_data = serialize_row(user)
        return jsonify({
            'success': True,
            'message': 'Email verified successfully.',
            'access_token': create_access_token(user_data),
            'refresh_token': create_refresh_token(user_data),
            'user': user_data,
        }), 200
    except Exception as e:
        connection.rollback()
        print(f"[API Verify OTP Error] {e}")
        return jsonify({'success': False, 'error': 'Verification failed.'}), 500
    finally:
        connection.close()


@api_bp.route('/auth/resend-otp', methods=['POST'])
@api_rate_limit('api_resend_otp', max_requests=6, window_seconds=300)
def api_resend_otp():
    """Resends a 6-digit verification code for signup or password reset."""
    data = request.get_json(silent=True) or {}
    email = (data.get('email') or '').strip().lower()
    purpose = (data.get('purpose') or 'signup').strip().lower()
    if purpose not in ('signup', 'reset') or not is_valid_email(email):
        return jsonify({'success': False, 'error': 'Valid email and purpose are required.'}), 400

    connection = get_db_connection()
    if not connection:
        return jsonify({'success': False, 'error': 'Database connection failed.'}), 500

    try:
        ensure_otp_schema(connection)
        cursor = connection.cursor(dictionary=True)
        cursor.execute("SELECT user_id, email_verified FROM users WHERE email = %s", (email,))
        user = cursor.fetchone()
        cursor.close()

        if not user:
            # Generic response avoids email enumeration (OWASP A07)
            return jsonify({'success': True, 'message': 'If the email is registered, a verification code has been sent.'}), 200
        if purpose == 'signup' and user.get('email_verified'):
            return jsonify({'success': False, 'error': 'This email is already verified. Please log in.'}), 400

        ok, msg, code = issue_email_otp(connection, email, purpose=purpose, enforce_cooldown=True)
        return jsonify({'success': ok, 'message' if ok else 'error': msg}), code
    finally:
        connection.close()


@api_bp.route('/auth/login', methods=['POST'])
def api_login():
    """Authenticates user credentials with brute-force lockout protection and issues JWTs."""
    ip = get_client_ip()
    locked_out, remaining = is_locked_out(f"api_login:{ip}")
    if locked_out:
        mins = max(1, remaining // 60)
        return jsonify({
            'success': False,
            'error': f'Too many failed login attempts. Try again in {mins} minute(s).',
        }), 429

    data = request.get_json(silent=True) or {}
    identifier = (data.get('email') or data.get('username') or '').strip().lower()
    password = data.get('password') or ''

    if not identifier or not password:
        return jsonify({'success': False, 'error': 'Email/username and password are required.'}), 400

    connection = get_db_connection()
    if not connection:
        return jsonify({'success': False, 'error': 'Database connection failed.'}), 500

    try:
        ensure_otp_schema(connection)
        cursor = connection.cursor(dictionary=True)
        cursor.execute(
            """SELECT user_id, full_name, email, phone, password_hash, role, is_active, email_verified
               FROM users WHERE email = %s OR username = %s""",
            (identifier, identifier)
        )
        user = cursor.fetchone()
        cursor.close()

        if not user or not bcrypt.checkpw(password.encode('utf-8'), user['password_hash'].encode('utf-8')):
            record_failed_attempt(f"api_login:{ip}")
            return jsonify({'success': False, 'error': 'Incorrect email or password.'}), 401

        if not user['is_active']:
            return jsonify({'success': False, 'error': 'This account has been deactivated.'}), 403

        if not user.get('email_verified', 1):
            issue_email_otp(connection, user['email'], purpose='signup', enforce_cooldown=True)
            return jsonify({
                'success': False,
                'code': 'EMAIL_NOT_VERIFIED',
                'email': user['email'],
                'error': 'Please verify your email address. A verification code has been sent.',
            }), 403

        clear_attempts(f"api_login:{ip}")
        user_data = {
            'user_id': user['user_id'],
            'full_name': user['full_name'],
            'email': user['email'],
            'phone': user['phone'],
            'role': user['role'],
        }
        return jsonify({
            'success': True,
            'access_token': create_access_token(user_data),
            'refresh_token': create_refresh_token(user_data),
            'user': user_data,
        }), 200
    except Exception as e:
        print(f"[API Login Error] {e}")
        return jsonify({'success': False, 'error': 'Authentication failed.'}), 500
    finally:
        connection.close()


@api_bp.route('/auth/forgot-password', methods=['POST'])
@api_rate_limit('api_forgot_pw', max_requests=6, window_seconds=300)
def api_forgot_password():
    """Sends a 6-digit password reset OTP without revealing account existence."""
    data = request.get_json(silent=True) or {}
    email = (data.get('email') or '').strip().lower()
    if not is_valid_email(email):
        return jsonify({'success': False, 'error': 'Please enter a valid email address.'}), 400

    connection = get_db_connection()
    if not connection:
        return jsonify({'success': False, 'error': 'Database connection failed.'}), 500

    try:
        ensure_otp_schema(connection)
        cursor = connection.cursor(dictionary=True)
        cursor.execute("SELECT user_id, is_active FROM users WHERE email = %s", (email,))
        user = cursor.fetchone()
        cursor.close()

        if user and user['is_active']:
            issue_email_otp(connection, email, purpose='reset', enforce_cooldown=True)

        return jsonify({
            'success': True,
            'message': 'If an account exists for that email, a 6-digit reset code has been sent.',
        }), 200
    finally:
        connection.close()


@api_bp.route('/auth/reset-password', methods=['POST'])
@api_rate_limit('api_reset_pw', max_requests=10, window_seconds=300)
def api_reset_password():
    """Verifies the 6-digit reset OTP and updates the password."""
    data = request.get_json(silent=True) or {}
    email = (data.get('email') or '').strip().lower()
    otp_code = (data.get('otp') or '').strip()
    new_password = data.get('new_password') or ''

    if not is_valid_email(email):
        return jsonify({'success': False, 'error': 'Valid email is required.'}), 400

    pw_err = password_strength_error(new_password)
    if pw_err:
        return jsonify({'success': False, 'error': pw_err}), 400

    connection = get_db_connection()
    if not connection:
        return jsonify({'success': False, 'error': 'Database connection failed.'}), 500

    try:
        ok, err_msg = verify_email_otp(connection, email, otp_code, purpose='reset', consume=True)
        if not ok:
            return jsonify({'success': False, 'error': err_msg}), 400

        new_hash = bcrypt.hashpw(new_password.encode('utf-8'), bcrypt.gensalt()).decode('utf-8')
        cursor = connection.cursor()
        cursor.execute(
            "UPDATE users SET password_hash = %s, email_verified = 1 WHERE email = %s",
            (new_hash, email),
        )
        connection.commit()
        cursor.close()
        return jsonify({'success': True, 'message': 'Password reset successfully. You can now sign in.'}), 200
    finally:
        connection.close()


@api_bp.route('/auth/refresh', methods=['POST'])
@api_rate_limit('api_refresh', max_requests=20, window_seconds=60)
def api_refresh():
    """Exchanges a valid refresh token for a fresh access token."""
    data = request.get_json(silent=True) or {}
    refresh_token = (data.get('refresh_token') or '').strip()
    if not refresh_token:
        return jsonify({'success': False, 'error': 'Refresh token is required.'}), 400

    try:
        claims = decode_token(refresh_token, expected_type='refresh')
        user_id = int(claims['sub'])
    except (jwt.PyJWTError, ValueError):
        return jsonify({'success': False, 'error': 'Invalid or expired refresh token.'}), 401

    connection = get_db_connection()
    if not connection:
        return jsonify({'success': False, 'error': 'Database connection failed.'}), 500

    try:
        cursor = connection.cursor(dictionary=True)
        cursor.execute(
            "SELECT user_id, full_name, email, phone, role, is_active FROM users WHERE user_id = %s",
            (user_id,)
        )
        user = cursor.fetchone()
        cursor.close()

        if not user or not user['is_active']:
            return jsonify({'success': False, 'error': 'Account is inactive or not found.'}), 401

        return jsonify({
            'success': True,
            'access_token': create_access_token(user),
            'user': serialize_row(user),
        }), 200
    finally:
        connection.close()


@api_bp.route('/auth/me', methods=['GET'])
@jwt_required()
def api_me():
    """Returns the authenticated user's profile and customer address details."""
    user = dict(g.current_user)
    connection = get_db_connection()
    if not connection:
        return jsonify({'success': False, 'error': 'Database connection failed.'}), 500

    try:
        cursor = connection.cursor(dictionary=True)
        if user['role'] == 'customer':
            cursor.execute(
                "SELECT customer_id, address, city FROM customers WHERE user_id = %s",
                (user['user_id'],)
            )
            cust = cursor.fetchone()
            if cust:
                if not cust.get('address'):
                    cursor.execute(
                        "SELECT delivery_address FROM orders WHERE customer_id = %s ORDER BY created_at DESC LIMIT 1",
                        (cust['customer_id'],)
                    )
                    last_ord = cursor.fetchone()
                    if last_ord and last_ord.get('delivery_address'):
                        addr_str = last_ord['delivery_address'].split('|')[0].strip()
                        parts = [p.strip() for p in addr_str.split(',')]
                        if len(parts) >= 3:
                            cust['city'] = cust.get('city') or parts[-1]
                            cust['address'] = ', '.join(parts[1:-1])
                user.update(cust)
        cursor.close()
        return jsonify({'success': True, 'user': serialize_row(user)}), 200
    finally:
        connection.close()


@api_bp.route('/auth/profile', methods=['PUT'])
@jwt_required()
def api_update_profile():
    """Updates authenticated user's full_name, phone, and customer address/city."""
    user = g.current_user
    data = request.get_json(silent=True) or {}
    full_name = (data.get('full_name') or user['full_name']).strip()
    phone = (data.get('phone') or user['phone'] or '').strip()
    address = (data.get('address') or '').strip() or None
    city = (data.get('city') or '').strip() or None

    if not is_valid_full_name(full_name):
        return jsonify({'success': False, 'error': 'Please enter a valid full name.'}), 400
    if phone and not is_valid_phone(phone):
        return jsonify({'success': False, 'error': 'Please enter a valid Pakistani mobile number.'}), 400

    connection = get_db_connection()
    if not connection:
        return jsonify({'success': False, 'error': 'Database connection failed.'}), 500

    try:
        cursor = connection.cursor()
        cursor.execute(
            "UPDATE users SET full_name = %s, phone = %s WHERE user_id = %s",
            (full_name, phone, user['user_id'])
        )
        if user['role'] == 'customer':
            cursor.execute(
                "UPDATE customers SET address = %s, city = %s WHERE user_id = %s",
                (address, city, user['user_id'])
            )
        connection.commit()
        cursor.close()
        return jsonify({'success': True, 'message': 'Profile updated successfully.'}), 200
    except Exception as e:
        connection.rollback()
        print(f"[API Update Profile Error] {e}")
        return jsonify({'success': False, 'error': 'Could not update profile.'}), 500
    finally:
        connection.close()


@api_bp.route('/auth/change-password', methods=['POST'])
@jwt_required()
def api_change_password():
    """Verifies current password before updating to a strong new password."""
    user = g.current_user
    data = request.get_json(silent=True) or {}
    current_password = data.get('current_password') or ''
    new_password = data.get('new_password') or ''

    pw_err = password_strength_error(new_password)
    if pw_err:
        return jsonify({'success': False, 'error': pw_err}), 400

    connection = get_db_connection()
    if not connection:
        return jsonify({'success': False, 'error': 'Database connection failed.'}), 500

    try:
        cursor = connection.cursor(dictionary=True)
        cursor.execute("SELECT password_hash FROM users WHERE user_id = %s", (user['user_id'],))
        row = cursor.fetchone()
        if not row or not bcrypt.checkpw(current_password.encode('utf-8'), row['password_hash'].encode('utf-8')):
            cursor.close()
            return jsonify({'success': False, 'error': 'Current password is incorrect.'}), 400

        new_hash = bcrypt.hashpw(new_password.encode('utf-8'), bcrypt.gensalt()).decode('utf-8')
        cursor.execute("UPDATE users SET password_hash = %s WHERE user_id = %s", (new_hash, user['user_id']))
        connection.commit()
        cursor.close()
        return jsonify({'success': True, 'message': 'Password updated successfully.'}), 200
    finally:
        connection.close()
