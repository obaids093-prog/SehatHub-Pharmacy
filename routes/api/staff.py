"""
SehatHub API v1 - Staff Endpoints (Pharmacist, Admin, Delivery Manager)
Strictly protected by JWT Role-Based Access Control (RBAC) for staff mobile portals.
"""

import bcrypt
from flask import request, jsonify, g
from config.database import get_db_connection
from routes.api import api_bp, serialize_row
from utils.jwt_auth import jwt_required
from utils.audit import log_audit_action
from utils.security import parse_bounded_int
import utils.medicine_helpers as med


# ============================================================
# PHARMACIST ENDPOINTS
# ============================================================

@api_bp.route('/pharmacist/dashboard', methods=['GET'])
@jwt_required('pharmacist')
def api_pharmacist_dashboard():
    connection = get_db_connection()
    if not connection:
        return jsonify({'success': False, 'error': 'Database connection failed.'}), 500

    try:
        cursor = connection.cursor(dictionary=True)
        cursor.execute("SELECT COUNT(*) AS count FROM prescriptions WHERE status = 'pending'")
        pending_verifications = cursor.fetchone()['count']

        cursor.execute("SELECT COUNT(*) AS count FROM orders WHERE DATE(created_at) = CURDATE()")
        new_orders_today = cursor.fetchone()['count']

        cursor.execute("SELECT COUNT(*) AS count FROM medicine_variants WHERE stock_qty <= 20")
        low_stock_count = cursor.fetchone()['count']

        cursor.execute("SELECT COUNT(*) AS count FROM prescriptions WHERE status IN ('approved', 'rejected')")
        completed_reviews = cursor.fetchone()['count']

        cursor.execute("""
            SELECT p.prescription_id, p.image_path, p.status, p.uploaded_at, p.order_id,
                   u.full_name AS patient_name,
                   GROUP_CONCAT(CONCAT(m.name, ' (x', oi.quantity, ')') SEPARATOR ', ') AS requested_medicines
            FROM prescriptions p
            JOIN customers c ON p.customer_id = c.customer_id
            JOIN users u ON c.user_id = u.user_id
            LEFT JOIN order_items oi ON p.order_id = oi.order_id
            LEFT JOIN medicine_variants mv ON oi.variant_id = mv.variant_id
            LEFT JOIN medicines m ON mv.medicine_id = m.medicine_id
            WHERE p.status = 'pending'
            GROUP BY p.prescription_id, p.image_path, p.status, p.uploaded_at, p.order_id, u.full_name
            ORDER BY p.uploaded_at DESC LIMIT 5
        """)
        prescriptions = cursor.fetchall()

        cursor.execute("""
            SELECT mv.variant_id, mv.pack_size, mv.stock_qty, m.name AS medicine_name
            FROM medicine_variants mv
            JOIN medicines m ON mv.medicine_id = m.medicine_id
            WHERE mv.stock_qty <= 20
            ORDER BY mv.stock_qty ASC LIMIT 5
        """)
        low_stock_items = cursor.fetchall()
        cursor.close()

        return jsonify({
            'success': True,
            'data': serialize_row({
                'stats': {
                    'pending_verifications': pending_verifications,
                    'new_orders_today': new_orders_today,
                    'low_stock_count': low_stock_count,
                    'completed_reviews': completed_reviews,
                },
                'pending_prescriptions': prescriptions,
                'low_stock_items': low_stock_items,
            })
        }), 200
    finally:
        connection.close()


@api_bp.route('/pharmacist/prescriptions', methods=['GET'])
@jwt_required('pharmacist')
def api_pharmacist_prescriptions():
    status = (request.args.get('status') or 'all').strip().lower()
    connection = get_db_connection()
    if not connection:
        return jsonify({'success': False, 'error': 'Database connection failed.'}), 500

    try:
        cursor = connection.cursor(dictionary=True)
        where = ""
        params = []
        if status in ('pending', 'approved', 'rejected'):
            where = "WHERE p.status = %s"
            params.append(status)

        cursor.execute(f"""
            SELECT p.prescription_id, p.image_path, p.status, p.uploaded_at, p.order_id,
                   p.rejection_reason, u.full_name AS patient_name, u.phone AS patient_phone,
                   GROUP_CONCAT(CONCAT(m.name, ' (x', oi.quantity, ')') SEPARATOR ', ') AS requested_medicines
            FROM prescriptions p
            JOIN customers c ON p.customer_id = c.customer_id
            JOIN users u ON c.user_id = u.user_id
            LEFT JOIN order_items oi ON p.order_id = oi.order_id
            LEFT JOIN medicine_variants mv ON oi.variant_id = mv.variant_id
            LEFT JOIN medicines m ON mv.medicine_id = m.medicine_id
            {where}
            GROUP BY p.prescription_id, p.image_path, p.status, p.uploaded_at, p.order_id,
                     p.rejection_reason, u.full_name, u.phone
            ORDER BY p.uploaded_at DESC LIMIT 50
        """, tuple(params))
        rows = cursor.fetchall()
        cursor.close()
        return jsonify({'success': True, 'data': serialize_row(rows)}), 200
    finally:
        connection.close()


@api_bp.route('/pharmacist/prescriptions/<int:prescription_id>/verify', methods=['POST'])
@jwt_required('pharmacist')
def api_pharmacist_verify_rx(prescription_id):
    data = request.get_json(silent=True) or {}
    decision = (data.get('decision') or '').strip().lower()
    reason = (data.get('reason') or '').strip()[:255] or None

    if decision not in ('approved', 'rejected'):
        return jsonify({'success': False, 'error': "Decision must be 'approved' or 'rejected'."}), 400
    if decision == 'rejected' and not reason:
        reason = 'Rejected by pharmacist during review'

    connection = get_db_connection()
    if not connection:
        return jsonify({'success': False, 'error': 'Database connection failed.'}), 500

    try:
        cursor = connection.cursor(dictionary=True)
        cursor.execute(
            "SELECT prescription_id, customer_id, order_id FROM prescriptions WHERE prescription_id = %s",
            (prescription_id,)
        )
        rx = cursor.fetchone()
        if not rx:
            cursor.close()
            return jsonify({'success': False, 'error': 'Prescription not found.'}), 404

        cursor.execute("""
            UPDATE prescriptions
            SET status = %s, rejection_reason = %s, customer_seen = FALSE
            WHERE prescription_id = %s
        """, (decision, reason, prescription_id))

        if decision == 'approved' and rx['order_id']:
            cursor.execute("UPDATE orders SET status = 'confirmed' WHERE order_id = %s AND status = 'placed'", (rx['order_id'],))

        connection.commit()
        cursor.close()
        log_audit_action(
            g.current_user['user_id'],
            f"PRESCRIPTION_{decision.upper()}",
            f"Pharmacist {decision} prescription #{prescription_id}"
        )
        return jsonify({'success': True, 'message': f'Prescription {decision}.'}), 200
    finally:
        connection.close()


@api_bp.route('/pharmacist/inventory', methods=['GET'])
@jwt_required('pharmacist')
def api_pharmacist_inventory():
    search = (request.args.get('search') or '').strip()
    page = parse_bounded_int(request.args.get('page'), default=1, min_val=1, max_val=200)
    limit = 15
    offset = (page - 1) * limit

    connection = get_db_connection()
    if not connection:
        return jsonify({'success': False, 'error': 'Database connection failed.'}), 500

    try:
        cursor = connection.cursor(dictionary=True)
        where = "WHERE m.is_active = TRUE"
        params = []
        if search:
            like = f"%{search}%"
            where += " AND (m.name LIKE %s OR b.name LIKE %s)"
            params.extend([like, like])

        cursor.execute(f"""
            SELECT mv.variant_id, mv.pack_size, mv.price, mv.stock_qty,
                   m.medicine_id, m.name AS medicine_name, b.name AS brand_name
            FROM medicine_variants mv
            JOIN medicines m ON mv.medicine_id = m.medicine_id
            LEFT JOIN brands b ON m.brand_id = b.brand_id
            {where}
            ORDER BY mv.stock_qty ASC, m.name ASC
            LIMIT %s OFFSET %s
        """, (*params, limit, offset))
        items = cursor.fetchall()
        cursor.close()
        return jsonify({'success': True, 'data': serialize_row(items), 'page': page}), 200
    finally:
        connection.close()


@api_bp.route('/pharmacist/inventory/<int:variant_id>/stock', methods=['POST'])
@jwt_required('pharmacist')
def api_pharmacist_update_stock(variant_id):
    data = request.get_json(silent=True) or {}
    try:
        new_stock = int(data.get('stock_qty'))
    except (TypeError, ValueError):
        return jsonify({'success': False, 'error': 'Valid stock_qty integer is required.'}), 400
    if new_stock < 0 or new_stock > 100000:
        return jsonify({'success': False, 'error': 'Stock must be between 0 and 100,000.'}), 400

    connection = get_db_connection()
    if not connection:
        return jsonify({'success': False, 'error': 'Database connection failed.'}), 500

    try:
        cursor = connection.cursor(dictionary=True)
        cursor.execute("""
            SELECT mv.stock_qty, mv.pack_size, m.name AS medicine_name
            FROM medicine_variants mv
            JOIN medicines m ON mv.medicine_id = m.medicine_id
            WHERE mv.variant_id = %s
        """, (variant_id,))
        row = cursor.fetchone()
        if not row:
            cursor.close()
            return jsonify({'success': False, 'error': 'Variant not found.'}), 404

        cursor.execute("UPDATE medicine_variants SET stock_qty = %s WHERE variant_id = %s", (new_stock, variant_id))
        connection.commit()
        cursor.close()
        log_audit_action(
            g.current_user['user_id'],
            'STOCK_UPDATE',
            f"{row['medicine_name']} ({row['pack_size']}) stock changed from {row['stock_qty']} to {new_stock}"
        )
        return jsonify({'success': True, 'message': 'Stock updated.', 'stock_qty': new_stock}), 200
    finally:
        connection.close()


# ============================================================
# DELIVERY MANAGER ENDPOINTS
# ============================================================

@api_bp.route('/delivery/dashboard', methods=['GET'])
@jwt_required('delivery')
def api_delivery_dashboard():
    connection = get_db_connection()
    if not connection:
        return jsonify({'success': False, 'error': 'Database connection failed.'}), 500

    try:
        cursor = connection.cursor(dictionary=True)
        cursor.execute("SELECT COUNT(*) AS count FROM orders WHERE status = 'packed'")
        ready_count = cursor.fetchone()['count']

        cursor.execute("SELECT COUNT(*) AS count FROM orders WHERE status = 'shipped'")
        shipped_count = cursor.fetchone()['count']

        cursor.execute("SELECT COUNT(*) AS count FROM orders WHERE status = 'delivered' AND DATE(created_at) = CURDATE()")
        delivered_today = cursor.fetchone()['count']

        cursor.execute("""
            SELECT o.order_id, o.status, o.total_amount, o.delivery_address, o.created_at,
                   SUBSTRING_INDEX(o.delivery_address, ',', 1) AS customer_name,
                   SUBSTRING_INDEX(o.delivery_address, '| Phone: ', -1) AS customer_phone,
                   COUNT(oi.order_item_id) AS item_count
            FROM orders o
            LEFT JOIN order_items oi ON o.order_id = oi.order_id
            WHERE o.status = 'packed'
            GROUP BY o.order_id, o.status, o.total_amount, o.delivery_address, o.created_at
            ORDER BY o.created_at DESC
        """)
        ready_to_ship = cursor.fetchall()

        cursor.execute("""
            SELECT o.order_id, o.status, o.total_amount, o.delivery_address, o.created_at,
                   SUBSTRING_INDEX(o.delivery_address, ',', 1) AS customer_name,
                   SUBSTRING_INDEX(o.delivery_address, '| Phone: ', -1) AS customer_phone,
                   COUNT(oi.order_item_id) AS item_count
            FROM orders o
            LEFT JOIN order_items oi ON o.order_id = oi.order_id
            WHERE o.status = 'shipped'
            GROUP BY o.order_id, o.status, o.total_amount, o.delivery_address, o.created_at
            ORDER BY o.created_at DESC
        """)
        out_for_delivery = cursor.fetchall()
        cursor.close()

        return jsonify({
            'success': True,
            'data': serialize_row({
                'stats': {
                    'ready_count': ready_count,
                    'shipped_count': shipped_count,
                    'delivered_today': delivered_today,
                },
                'ready_to_ship': ready_to_ship,
                'out_for_delivery': out_for_delivery,
            })
        }), 200
    finally:
        connection.close()


@api_bp.route('/delivery/orders/<int:order_id>/advance', methods=['POST'])
@jwt_required('delivery')
def api_delivery_advance_order(order_id):
    connection = get_db_connection()
    if not connection:
        return jsonify({'success': False, 'error': 'Database connection failed.'}), 500

    try:
        cursor = connection.cursor(dictionary=True)
        cursor.execute("SELECT order_id, status FROM orders WHERE order_id = %s FOR UPDATE", (order_id,))
        order = cursor.fetchone()
        if not order:
            connection.rollback()
            cursor.close()
            return jsonify({'success': False, 'error': 'Order not found.'}), 404

        next_map = {'packed': 'shipped', 'shipped': 'delivered'}
        next_status = next_map.get(order['status'])
        if not next_status:
            connection.rollback()
            cursor.close()
            return jsonify({'success': False, 'error': f"Cannot advance order from '{order['status']}'."}), 400

        cursor.execute("UPDATE orders SET status = %s WHERE order_id = %s", (next_status, order_id))
        connection.commit()
        cursor.close()
        return jsonify({'success': True, 'data': {'order_id': order_id, 'status': next_status}}), 200
    finally:
        connection.close()


# ============================================================
# ADMIN ENDPOINTS
# ============================================================

@api_bp.route('/admin/dashboard', methods=['GET'])
@jwt_required('admin')
def api_admin_dashboard():
    connection = get_db_connection()
    if not connection:
        return jsonify({'success': False, 'error': 'Database connection failed.'}), 500

    try:
        cursor = connection.cursor(dictionary=True)
        cursor.execute("SELECT COALESCE(SUM(total_amount), 0) AS total FROM orders WHERE status != 'cancelled'")
        total_sales = cursor.fetchone()['total']

        cursor.execute("SELECT COUNT(*) AS total FROM users WHERE is_active = TRUE")
        active_users = cursor.fetchone()['total']

        cursor.execute("SELECT COUNT(*) AS total FROM orders WHERE status = 'placed'")
        pending_orders = cursor.fetchone()['total']

        cursor.execute("SELECT COUNT(*) AS total FROM medicine_variants WHERE stock_qty <= 20")
        low_stock_count = cursor.fetchone()['total']

        cursor.execute("""
            SELECT DATE(created_at) AS day, COALESCE(SUM(total_amount), 0) AS revenue
            FROM orders
            WHERE created_at >= DATE_SUB(CURDATE(), INTERVAL 6 DAY) AND status != 'cancelled'
            GROUP BY DATE(created_at)
            ORDER BY day ASC
        """)
        revenue_trend = cursor.fetchall()

        cursor.execute("""
            SELECT m.name, SUM(oi.quantity) AS units_sold
            FROM order_items oi
            JOIN orders o ON oi.order_id = o.order_id
            JOIN medicine_variants mv ON oi.variant_id = mv.variant_id
            JOIN medicines m ON mv.medicine_id = m.medicine_id
            WHERE o.status != 'cancelled'
            GROUP BY m.medicine_id, m.name
            ORDER BY units_sold DESC LIMIT 5
        """)
        top_medicines = cursor.fetchall()

        cursor.execute("""
            SELECT o.order_id, o.total_amount, o.status, o.created_at, u.full_name AS customer_name
            FROM orders o
            JOIN customers c ON o.customer_id = c.customer_id
            JOIN users u ON c.user_id = u.user_id
            ORDER BY o.created_at DESC LIMIT 8
        """)
        recent_activity = cursor.fetchall()
        cursor.close()

        return jsonify({
            'success': True,
            'data': serialize_row({
                'stats': {
                    'total_sales': total_sales,
                    'active_users': active_users,
                    'pending_orders': pending_orders,
                    'low_stock_count': low_stock_count,
                },
                'revenue_trend': revenue_trend,
                'top_medicines': top_medicines,
                'recent_activity': recent_activity,
            })
        }), 200
    finally:
        connection.close()


@api_bp.route('/admin/users', methods=['GET'])
@jwt_required('admin')
def api_admin_users():
    role_filter = (request.args.get('role') or 'all').strip().lower()
    search = (request.args.get('search') or '').strip()

    connection = get_db_connection()
    if not connection:
        return jsonify({'success': False, 'error': 'Database connection failed.'}), 500

    try:
        cursor = connection.cursor(dictionary=True)
        conditions = []
        params = []
        if role_filter in ('customer', 'pharmacist', 'delivery', 'admin'):
            conditions.append("role = %s")
            params.append(role_filter)
        if search:
            like = f"%{search}%"
            conditions.append("(full_name LIKE %s OR email LIKE %s)")
            params.extend([like, like])

        where = ("WHERE " + " AND ".join(conditions)) if conditions else ""
        cursor.execute(f"""
            SELECT user_id, full_name, email, phone, role, is_active, created_at
            FROM users
            {where}
            ORDER BY created_at DESC LIMIT 100
        """, tuple(params))
        users = cursor.fetchall()

        cursor.execute("""
            SELECT
                COUNT(*) AS total_users,
                SUM(CASE WHEN role = 'pharmacist' THEN 1 ELSE 0 END) AS pharmacists,
                SUM(CASE WHEN role = 'delivery' THEN 1 ELSE 0 END) AS delivery_fleet,
                SUM(CASE WHEN is_active = 0 THEN 1 ELSE 0 END) AS inactive
            FROM users
        """)
        summary = cursor.fetchone()
        cursor.close()
        return jsonify({'success': True, 'data': serialize_row({'users': users, 'summary': summary})}), 200
    finally:
        connection.close()


@api_bp.route('/admin/users/create', methods=['POST'])
@jwt_required('admin')
def api_admin_create_user():
    data = request.get_json(silent=True) or {}
    full_name = (data.get('full_name') or '').strip()
    email = (data.get('email') or '').strip().lower()
    phone = (data.get('phone') or '').strip() or None
    password = data.get('password') or ''
    role = (data.get('role') or '').strip().lower()

    if not full_name or not email or len(password) < 8:
        return jsonify({'success': False, 'error': 'Name, email, and 8+ char password are required.'}), 400
    if role not in ('pharmacist', 'delivery', 'admin'):
        return jsonify({'success': False, 'error': 'Role must be pharmacist, delivery, or admin.'}), 400

    connection = get_db_connection()
    if not connection:
        return jsonify({'success': False, 'error': 'Database connection failed.'}), 500

    try:
        cursor = connection.cursor(dictionary=True)
        cursor.execute("SELECT user_id FROM users WHERE email = %s", (email,))
        if cursor.fetchone():
            cursor.close()
            return jsonify({'success': False, 'error': 'Email already exists.'}), 409

        pw_hash = bcrypt.hashpw(password.encode('utf-8'), bcrypt.gensalt()).decode('utf-8')
        cursor.execute(
            """INSERT INTO users (full_name, email, password_hash, phone, role, is_active)
               VALUES (%s, %s, %s, %s, %s, 1)""",
            (full_name, email, pw_hash, phone, role)
        )
        uid = cursor.lastrowid
        if role == 'pharmacist':
            cursor.execute(
                "INSERT INTO pharmacists (user_id, license_number, branch) VALUES (%s, %s, %s)",
                (uid, f"PHM-{uid:04d}", 'Main Branch')
            )
        elif role == 'delivery':
            cursor.execute("INSERT INTO delivery_managers (user_id, zone) VALUES (%s, %s)", (uid, 'Islamabad'))
        elif role == 'admin':
            cursor.execute("INSERT INTO admins (user_id, permission_level) VALUES (%s, 'manager')", (uid,))

        connection.commit()
        cursor.close()
        log_audit_action(g.current_user['user_id'], 'USER_CREATED', f"Created {role} account: {email}")
        return jsonify({'success': True, 'message': f'{role.title()} account created.'}), 201
    except Exception as e:
        connection.rollback()
        print(f"[API Admin Create User] {e}")
        return jsonify({'success': False, 'error': 'Failed to create user.'}), 500
    finally:
        connection.close()


@api_bp.route('/admin/users/<int:user_id>/toggle', methods=['POST'])
@jwt_required('admin')
def api_admin_toggle_user(user_id):
    if user_id == g.current_user['user_id']:
        return jsonify({'success': False, 'error': 'You cannot deactivate your own admin account.'}), 400

    connection = get_db_connection()
    if not connection:
        return jsonify({'success': False, 'error': 'Database connection failed.'}), 500

    try:
        cursor = connection.cursor(dictionary=True)
        cursor.execute("SELECT user_id, is_active FROM users WHERE user_id = %s", (user_id,))
        target = cursor.fetchone()
        if not target:
            cursor.close()
            return jsonify({'success': False, 'error': 'User not found.'}), 404

        new_status = 0 if target['is_active'] else 1
        cursor.execute("UPDATE users SET is_active = %s WHERE user_id = %s", (new_status, user_id))
        connection.commit()
        cursor.close()
        log_audit_action(
            g.current_user['user_id'],
            'USER_STATUS_TOGGLE',
            f"Admin set user #{user_id} is_active={new_status}"
        )
        return jsonify({'success': True, 'data': {'user_id': user_id, 'is_active': bool(new_status)}}), 200
    finally:
        connection.close()


@api_bp.route('/admin/users/<int:user_id>/reset-password', methods=['POST'])
@jwt_required('admin')
def api_admin_reset_user_pw(user_id):
    data = request.get_json(silent=True) or {}
    new_pw = data.get('password') or ''
    if len(new_pw) < 8:
        return jsonify({'success': False, 'error': 'Temporary password must be at least 8 characters.'}), 400

    connection = get_db_connection()
    if not connection:
        return jsonify({'success': False, 'error': 'Database connection failed.'}), 500
    try:
        pw_hash = bcrypt.hashpw(new_pw.encode('utf-8'), bcrypt.gensalt()).decode('utf-8')
        cursor = connection.cursor()
        cursor.execute("UPDATE users SET password_hash = %s WHERE user_id = %s", (pw_hash, user_id))
        connection.commit()
        cursor.close()
        log_audit_action(g.current_user['user_id'], 'PASSWORD_RESET', f"Admin reset password for user #{user_id}")
        return jsonify({'success': True, 'message': 'Password reset successfully.'}), 200
    finally:
        connection.close()


@api_bp.route('/admin/medicines', methods=['GET'])
@jwt_required(('admin', 'pharmacist'))
def api_staff_medicines():
    search = (request.args.get('search') or '').strip()
    status = (request.args.get('status') or 'active').strip().lower()
    page = parse_bounded_int(request.args.get('page'), default=1, min_val=1, max_val=200)
    limit = 15
    offset = (page - 1) * limit

    connection = get_db_connection()
    if not connection:
        return jsonify({'success': False, 'error': 'Database connection failed.'}), 500

    try:
        cursor = connection.cursor(dictionary=True)
        conds = []
        params = []
        if status == 'active':
            conds.append("m.is_active = TRUE")
        elif status == 'inactive':
            conds.append("m.is_active = FALSE")
        if search:
            like = f"%{search}%"
            conds.append("(m.name LIKE %s OR m.generic_name LIKE %s)")
            params.extend([like, like])

        where = ("WHERE " + " AND ".join(conds)) if conds else ""
        cursor.execute(f"""
            SELECT m.medicine_id, m.name, m.generic_name, m.type, m.image_url, m.is_active,
                   b.name AS brand_name, c.name AS category_name,
                   MIN(mv.price) AS min_price, COALESCE(SUM(mv.stock_qty), 0) AS total_stock
            FROM medicines m
            LEFT JOIN brands b ON m.brand_id = b.brand_id
            LEFT JOIN categories c ON m.category_id = c.category_id
            LEFT JOIN medicine_variants mv ON m.medicine_id = mv.medicine_id
            {where}
            GROUP BY m.medicine_id, m.name, m.generic_name, m.type, m.image_url, m.is_active, b.name, c.name
            ORDER BY m.name ASC
            LIMIT %s OFFSET %s
        """, (*params, limit, offset))
        items = cursor.fetchall()
        cursor.close()
        return jsonify({'success': True, 'data': serialize_row(items), 'page': page}), 200
    finally:
        connection.close()


@api_bp.route('/admin/medicines', methods=['POST'])
@jwt_required(('admin', 'pharmacist'))
def api_staff_add_medicine():
    data = request.get_json(silent=True) or {}
    name = (data.get('name') or '').strip()
    generic_name = (data.get('generic_name') or '').strip() or None
    category_id = data.get('category_id') or None
    brand_name = (data.get('brand_name') or '').strip()
    med_type = (data.get('type') or 'OTC').strip()
    description = (data.get('description') or '').strip() or None
    usage_info = (data.get('usage_info') or '').strip() or None
    side_effects = (data.get('side_effects') or '').strip() or None
    pack_size = (data.get('pack_size') or '').strip()

    try:
        price = float(data.get('price'))
        stock_qty = int(data.get('stock_qty', 0))
    except (TypeError, ValueError):
        return jsonify({'success': False, 'error': 'Valid price and stock quantity are required.'}), 400

    if not name or not pack_size or price <= 0:
        return jsonify({'success': False, 'error': 'Medicine name, pack size, and positive price are required.'}), 400
    if med_type not in ('OTC', 'Prescription'):
        med_type = 'OTC'

    brand_id = med.get_or_create_brand(brand_name) if brand_name else None

    connection = get_db_connection()
    if not connection:
        return jsonify({'success': False, 'error': 'Database connection failed.'}), 500

    try:
        cursor = connection.cursor()
        cursor.execute("""
            INSERT INTO medicines (name, generic_name, category_id, brand_id, type, description, usage_info, side_effects, is_active)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, 1)
        """, (name, generic_name, category_id, brand_id, med_type, description, usage_info, side_effects))
        med_id = cursor.lastrowid
        cursor.execute(
            "INSERT INTO medicine_variants (medicine_id, pack_size, price, stock_qty) VALUES (%s, %s, %s, %s)",
            (med_id, pack_size, price, max(0, stock_qty))
        )
        connection.commit()
        cursor.close()
        log_audit_action(g.current_user['user_id'], 'MEDICINE_ADDED', f"Added medicine {name} ({pack_size}) at Rs. {price}")
        return jsonify({'success': True, 'message': 'Medicine added to catalog.', 'medicine_id': med_id}), 201
    except Exception as e:
        connection.rollback()
        print(f"[API Add Medicine] {e}")
        return jsonify({'success': False, 'error': 'Failed to add medicine.'}), 500
    finally:
        connection.close()


@api_bp.route('/admin/medicines/<int:medicine_id>/toggle', methods=['POST'])
@jwt_required(('admin', 'pharmacist'))
def api_staff_toggle_medicine(medicine_id):
    connection = get_db_connection()
    if not connection:
        return jsonify({'success': False, 'error': 'Database connection failed.'}), 500
    try:
        cursor = connection.cursor(dictionary=True)
        cursor.execute("SELECT name, is_active FROM medicines WHERE medicine_id = %s", (medicine_id,))
        row = cursor.fetchone()
        if not row:
            cursor.close()
            return jsonify({'success': False, 'error': 'Medicine not found.'}), 404
        new_val = 0 if row['is_active'] else 1
        cursor.execute("UPDATE medicines SET is_active = %s WHERE medicine_id = %s", (new_val, medicine_id))
        connection.commit()
        cursor.close()
        log_audit_action(g.current_user['user_id'], 'MEDICINE_TOGGLED', f"Set {row['name']} is_active={new_val}")
        return jsonify({'success': True, 'is_active': bool(new_val)}), 200
    finally:
        connection.close()


@api_bp.route('/admin/reports', methods=['GET'])
@jwt_required('admin')
def api_admin_reports():
    connection = get_db_connection()
    if not connection:
        return jsonify({'success': False, 'error': 'Database connection failed.'}), 500
    try:
        cursor = connection.cursor(dictionary=True)
        cursor.execute("""
            SELECT COALESCE(SUM(total_amount), 0) AS total_revenue,
                   COUNT(*) AS total_orders
            FROM orders WHERE status != 'cancelled'
        """)
        totals = cursor.fetchone()
        total_rev = float(totals['total_revenue'] or 0)
        total_ord = int(totals['total_orders'] or 0)
        avg_val = round(total_rev / total_ord, 2) if total_ord else 0.0

        cursor.execute("""
            SELECT c.name AS category_name, COALESCE(SUM(oi.quantity * oi.price_at_purchase), 0) AS revenue
            FROM order_items oi
            JOIN orders o ON oi.order_id = o.order_id
            JOIN medicine_variants mv ON oi.variant_id = mv.variant_id
            JOIN medicines m ON mv.medicine_id = m.medicine_id
            LEFT JOIN categories c ON m.category_id = c.category_id
            WHERE o.status != 'cancelled'
            GROUP BY c.category_id, c.name
            ORDER BY revenue DESC LIMIT 5
        """)
        by_category = cursor.fetchall()

        cursor.execute("""
            SELECT o.order_id, o.total_amount, o.status, o.created_at, u.full_name AS customer_name
            FROM orders o
            JOIN customers c ON o.customer_id = c.customer_id
            JOIN users u ON c.user_id = u.user_id
            ORDER BY o.created_at DESC LIMIT 20
        """)
        transactions = cursor.fetchall()
        cursor.close()

        return jsonify({
            'success': True,
            'data': serialize_row({
                'summary': {
                    'total_revenue': total_rev,
                    'total_orders': total_ord,
                    'avg_order_value': avg_val,
                },
                'by_category': by_category,
                'transactions': transactions,
            })
        }), 200
    finally:
        connection.close()


@api_bp.route('/admin/audit-logs', methods=['GET'])
@jwt_required('admin')
def api_admin_audit_logs():
    action_type = (request.args.get('action') or '').strip()
    connection = get_db_connection()
    if not connection:
        return jsonify({'success': False, 'error': 'Database connection failed.'}), 500
    try:
        cursor = connection.cursor(dictionary=True)
        where = "WHERE a.action_type = %s" if action_type else ""
        params = (action_type,) if action_type else ()
        cursor.execute(f"""
            SELECT a.log_id, a.action_type, a.description, a.created_at, u.full_name AS staff_name
            FROM audit_logs a
            LEFT JOIN users u ON a.user_id = u.user_id
            {where}
            ORDER BY a.created_at DESC LIMIT 50
        """, params)
        logs = cursor.fetchall()
        cursor.close()
        return jsonify({'success': True, 'data': serialize_row(logs)}), 200
    finally:
        connection.close()
