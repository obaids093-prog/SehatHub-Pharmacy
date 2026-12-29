"""
SehatHub API v1 - Customer Cart, Checkout, Orders, Prescriptions & Notifications
Enforces strict IDOR ownership checks and atomic SQL row locks (FOR UPDATE) on checkout.
"""

import os
import time
from flask import request, jsonify, g
from werkzeug.utils import secure_filename
from config.database import get_db_connection
from routes.api import api_bp, serialize_row
from utils.jwt_auth import jwt_required
from utils.pricing import calculate_delivery_charge, FREE_DELIVERY_THRESHOLD
from utils.security import validate_image_upload, parse_bounded_int, api_rate_limit
from utils.validators import is_valid_full_name, is_valid_phone


def _get_or_create_customer_id(connection, user_id):
    cursor = connection.cursor(dictionary=True)
    cursor.execute("SELECT customer_id FROM customers WHERE user_id = %s", (user_id,))
    row = cursor.fetchone()
    if row:
        cursor.close()
        return row['customer_id']
    cursor.execute("INSERT INTO customers (user_id) VALUES (%s)", (user_id,))
    connection.commit()
    new_id = cursor.lastrowid
    cursor.close()
    return new_id


def _load_cart_summary(cursor, customer_id):
    cursor.execute("""
        SELECT ci.cart_item_id, ci.variant_id, ci.quantity,
               mv.pack_size, mv.price, mv.stock_qty,
               m.medicine_id, m.name AS medicine_name, m.image_url, m.type,
               b.name AS brand_name
        FROM cart_items ci
        JOIN medicine_variants mv ON ci.variant_id = mv.variant_id
        JOIN medicines m ON mv.medicine_id = m.medicine_id
        LEFT JOIN brands b ON m.brand_id = b.brand_id
        WHERE ci.customer_id = %s
        ORDER BY ci.added_at DESC
    """, (customer_id,))
    items = cursor.fetchall()
    subtotal = sum(item['price'] * item['quantity'] for item in items) if items else 0
    from decimal import Decimal
    subtotal_dec = Decimal(str(subtotal))
    delivery_charge = calculate_delivery_charge(subtotal_dec) if items else Decimal('0.00')
    total = subtotal_dec + delivery_charge
    requires_prescription = any(item['type'] == 'Prescription' for item in items)

    return {
        'items': serialize_row(items),
        'subtotal': float(subtotal_dec),
        'delivery_charge': float(delivery_charge),
        'free_delivery_threshold': float(FREE_DELIVERY_THRESHOLD),
        'total': float(total),
        'item_count': sum(item['quantity'] for item in items),
        'requires_prescription': requires_prescription,
    }


@api_bp.route('/cart', methods=['GET'])
@jwt_required('customer')
def api_get_cart():
    connection = get_db_connection()
    if not connection:
        return jsonify({'success': False, 'error': 'Database connection failed.'}), 500
    try:
        customer_id = _get_or_create_customer_id(connection, g.current_user['user_id'])
        cursor = connection.cursor(dictionary=True)
        summary = _load_cart_summary(cursor, customer_id)
        cursor.close()
        return jsonify({'success': True, 'data': summary}), 200
    finally:
        connection.close()


@api_bp.route('/cart/add', methods=['POST'])
@jwt_required('customer')
def api_cart_add():
    data = request.get_json(silent=True) or {}
    variant_id = data.get('variant_id')
    quantity = parse_bounded_int(data.get('quantity'), default=1, min_val=1, max_val=50)

    if not isinstance(variant_id, int):
        return jsonify({'success': False, 'error': 'Valid variant_id is required.'}), 400

    connection = get_db_connection()
    if not connection:
        return jsonify({'success': False, 'error': 'Database connection failed.'}), 500

    try:
        customer_id = _get_or_create_customer_id(connection, g.current_user['user_id'])
        cursor = connection.cursor(dictionary=True)

        cursor.execute("""
            SELECT mv.variant_id, mv.stock_qty, m.is_active
            FROM medicine_variants mv
            JOIN medicines m ON mv.medicine_id = m.medicine_id
            WHERE mv.variant_id = %s
        """, (variant_id,))
        variant = cursor.fetchone()
        if not variant or not variant['is_active']:
            cursor.close()
            return jsonify({'success': False, 'error': 'Medicine variant not found.'}), 404

        cursor.execute(
            "SELECT cart_item_id, quantity FROM cart_items WHERE customer_id = %s AND variant_id = %s",
            (customer_id, variant_id)
        )
        existing = cursor.fetchone()
        new_qty = (existing['quantity'] if existing else 0) + quantity

        if new_qty > variant['stock_qty']:
            cursor.close()
            return jsonify({'success': False, 'error': f"Only {variant['stock_qty']} unit(s) available in stock."}), 400

        if existing:
            cursor.execute("UPDATE cart_items SET quantity = %s WHERE cart_item_id = %s", (new_qty, existing['cart_item_id']))
        else:
            cursor.execute(
                "INSERT INTO cart_items (customer_id, variant_id, quantity) VALUES (%s, %s, %s)",
                (customer_id, variant_id, quantity)
            )
        connection.commit()
        summary = _load_cart_summary(cursor, customer_id)
        cursor.close()
        return jsonify({'success': True, 'message': 'Added to cart.', 'data': summary}), 200
    except Exception as e:
        connection.rollback()
        print(f"[API Cart Add Error] {e}")
        return jsonify({'success': False, 'error': 'Failed to update cart.'}), 500
    finally:
        connection.close()


@api_bp.route('/cart/update', methods=['PUT'])
@jwt_required('customer')
def api_cart_update():
    data = request.get_json(silent=True) or {}
    cart_item_id = data.get('cart_item_id')
    quantity = parse_bounded_int(data.get('quantity'), default=1, min_val=0, max_val=50)

    if not isinstance(cart_item_id, int):
        return jsonify({'success': False, 'error': 'Valid cart_item_id is required.'}), 400

    connection = get_db_connection()
    if not connection:
        return jsonify({'success': False, 'error': 'Database connection failed.'}), 500

    try:
        customer_id = _get_or_create_customer_id(connection, g.current_user['user_id'])
        cursor = connection.cursor(dictionary=True)
        cursor.execute("""
            SELECT ci.cart_item_id, mv.stock_qty
            FROM cart_items ci
            JOIN medicine_variants mv ON ci.variant_id = mv.variant_id
            WHERE ci.cart_item_id = %s AND ci.customer_id = %s
        """, (cart_item_id, customer_id))
        item = cursor.fetchone()
        if not item:
            cursor.close()
            return jsonify({'success': False, 'error': 'Cart item not found.'}), 404

        if quantity == 0:
            cursor.execute("DELETE FROM cart_items WHERE cart_item_id = %s AND customer_id = %s", (cart_item_id, customer_id))
        else:
            if quantity > item['stock_qty']:
                cursor.close()
                return jsonify({'success': False, 'error': f"Only {item['stock_qty']} unit(s) available."}), 400
            cursor.execute("UPDATE cart_items SET quantity = %s WHERE cart_item_id = %s AND customer_id = %s", (quantity, cart_item_id, customer_id))

        connection.commit()
        summary = _load_cart_summary(cursor, customer_id)
        cursor.close()
        return jsonify({'success': True, 'data': summary}), 200
    finally:
        connection.close()


@api_bp.route('/cart/remove/<int:cart_item_id>', methods=['DELETE'])
@jwt_required('customer')
def api_cart_remove(cart_item_id):
    connection = get_db_connection()
    if not connection:
        return jsonify({'success': False, 'error': 'Database connection failed.'}), 500
    try:
        customer_id = _get_or_create_customer_id(connection, g.current_user['user_id'])
        cursor = connection.cursor(dictionary=True)
        cursor.execute("DELETE FROM cart_items WHERE cart_item_id = %s AND customer_id = %s", (cart_item_id, customer_id))
        connection.commit()
        summary = _load_cart_summary(cursor, customer_id)
        cursor.close()
        return jsonify({'success': True, 'data': summary}), 200
    finally:
        connection.close()


@api_bp.route('/prescriptions/upload', methods=['POST'])
@jwt_required('customer')
@api_rate_limit('api_rx_upload', max_requests=10, window_seconds=300)
def api_upload_prescription():
    """Uploads a prescription image/PDF with magic-byte validation for pharmacist review."""
    if 'prescription_file' not in request.files:
        return jsonify({'success': False, 'error': 'prescription_file is required.'}), 400

    file = request.files['prescription_file']
    is_valid, err_msg, _ = validate_image_upload(file, allow_pdf=True)
    if not is_valid:
        return jsonify({'success': False, 'error': err_msg}), 400

    connection = get_db_connection()
    if not connection:
        return jsonify({'success': False, 'error': 'Database connection failed.'}), 500

    try:
        customer_id = _get_or_create_customer_id(connection, g.current_user['user_id'])
        original_name = secure_filename(file.filename)
        unique_name = f"customer{customer_id}_{int(time.time())}_{original_name}"
        upload_folder = os.path.join('uploads', 'prescriptions')
        os.makedirs(upload_folder, exist_ok=True)
        file_path = os.path.join(upload_folder, unique_name)
        file.save(file_path)

        cursor = connection.cursor()
        cursor.execute(
            "INSERT INTO prescriptions (customer_id, image_path, status) VALUES (%s, %s, 'pending')",
            (customer_id, file_path.replace('\\', '/'))
        )
        prescription_id = cursor.lastrowid
        connection.commit()
        cursor.close()

        return jsonify({
            'success': True,
            'message': 'Prescription uploaded successfully.',
            'data': {'prescription_id': prescription_id, 'status': 'pending'},
        }), 201
    except Exception as e:
        connection.rollback()
        print(f"[API Prescription Upload Error] {e}")
        return jsonify({'success': False, 'error': 'Failed to save prescription.'}), 500
    finally:
        connection.close()


@api_bp.route('/prescriptions', methods=['GET'])
@jwt_required('customer')
def api_list_prescriptions():
    connection = get_db_connection()
    if not connection:
        return jsonify({'success': False, 'error': 'Database connection failed.'}), 500
    try:
        customer_id = _get_or_create_customer_id(connection, g.current_user['user_id'])
        cursor = connection.cursor(dictionary=True)
        cursor.execute("""
            SELECT prescription_id, order_id, status, uploaded_at, rejection_reason
            FROM prescriptions
            WHERE customer_id = %s
            ORDER BY uploaded_at DESC
        """, (customer_id,))
        rows = cursor.fetchall()
        cursor.close()
        return jsonify({'success': True, 'data': serialize_row(rows)}), 200
    finally:
        connection.close()


@api_bp.route('/checkout', methods=['POST'])
@jwt_required('customer')
@api_rate_limit('api_checkout', max_requests=10, window_seconds=120)
def api_checkout():
    """
    Places a COD order inside an ACID transaction with row-level FOR UPDATE locking
    to eliminate stock race conditions across concurrent mobile & web users.
    """
    data = request.get_json(silent=True) or {}
    full_name = (data.get('full_name') or '').strip()
    phone = (data.get('phone') or '').strip()
    address_line = (data.get('address_line') or '').strip()
    city = (data.get('city') or '').strip()
    payment_method = (data.get('payment_method') or 'cash_on_delivery').strip()
    special_instructions = (data.get('special_instructions') or '').strip()[:300] or None

    if payment_method not in ('cash_on_delivery', 'card', 'easypaisa', 'jazzcash'):
        return jsonify({'success': False, 'error': 'Unsupported payment method.'}), 400
    if not is_valid_full_name(full_name):
        return jsonify({'success': False, 'error': 'Valid full name is required.'}), 400
    if not is_valid_phone(phone):
        return jsonify({'success': False, 'error': 'Valid Pakistani mobile number is required.'}), 400
    if len(address_line) < 5 or len(city) < 2:
        return jsonify({'success': False, 'error': 'Complete delivery address and city are required.'}), 400

    connection = get_db_connection()
    if not connection:
        return jsonify({'success': False, 'error': 'Database connection failed.'}), 500

    try:
        customer_id = _get_or_create_customer_id(connection, g.current_user['user_id'])
        cursor = connection.cursor(dictionary=True)

        # Lock cart variant rows during checkout to guarantee stock consistency
        cursor.execute("""
            SELECT ci.cart_item_id, ci.quantity, ci.variant_id,
                   mv.price, mv.stock_qty, m.name AS medicine_name, m.type
            FROM cart_items ci
            JOIN medicine_variants mv ON ci.variant_id = mv.variant_id
            JOIN medicines m ON mv.medicine_id = m.medicine_id
            WHERE ci.customer_id = %s
            FOR UPDATE
        """, (customer_id,))
        cart_items = cursor.fetchall()

        if not cart_items:
            connection.rollback()
            cursor.close()
            return jsonify({'success': False, 'error': 'Your cart is empty.'}), 400

        for item in cart_items:
            if item['quantity'] > item['stock_qty']:
                connection.rollback()
                cursor.close()
                return jsonify({
                    'success': False,
                    'error': f"Only {item['stock_qty']} of {item['medicine_name']} available in stock.",
                }), 400

        requires_prescription = any(item['type'] == 'Prescription' for item in cart_items)
        selected_prescription_id = None
        if requires_prescription:
            cursor.execute("""
                SELECT prescription_id FROM prescriptions
                WHERE customer_id = %s AND status != 'rejected' AND order_id IS NULL
                  AND uploaded_at >= NOW() - INTERVAL 1 HOUR
                ORDER BY uploaded_at DESC LIMIT 1
            """, (customer_id,))
            rx = cursor.fetchone()
            if not rx:
                connection.rollback()
                cursor.close()
                return jsonify({
                    'success': False,
                    'code': 'PRESCRIPTION_REQUIRED',
                    'error': 'A prescription upload is required for prescription-only medicines in your cart.',
                }), 400
            selected_prescription_id = rx['prescription_id']

        subtotal = sum(item['price'] * item['quantity'] for item in cart_items)
        delivery_charge = calculate_delivery_charge(subtotal)
        total = subtotal + delivery_charge
        full_address = f"{full_name}, {address_line}, {city} | Phone: {phone}"

        cursor.execute("""
            INSERT INTO orders (customer_id, total_amount, status, delivery_address, special_instructions, payment_method)
            VALUES (%s, %s, 'placed', %s, %s, %s)
        """, (customer_id, total, full_address, special_instructions, payment_method))
        new_order_id = cursor.lastrowid

        if selected_prescription_id:
            cursor.execute(
                "UPDATE prescriptions SET order_id = %s WHERE prescription_id = %s AND customer_id = %s",
                (new_order_id, selected_prescription_id, customer_id)
            )

        for item in cart_items:
            cursor.execute(
                "INSERT INTO order_items (order_id, variant_id, quantity, price_at_purchase) VALUES (%s, %s, %s, %s)",
                (new_order_id, item['variant_id'], item['quantity'], item['price'])
            )
            cursor.execute(
                "UPDATE medicine_variants SET stock_qty = stock_qty - %s WHERE variant_id = %s",
                (item['quantity'], item['variant_id'])
            )

        cursor.execute("DELETE FROM cart_items WHERE customer_id = %s", (customer_id,))
        connection.commit()
        cursor.close()

        return jsonify({
            'success': True,
            'message': 'Order placed successfully.',
            'data': {
                'order_id': new_order_id,
                'status': 'placed',
                'total_amount': float(total),
                'delivery_charge': float(delivery_charge),
            }
        }), 201
    except Exception as e:
        connection.rollback()
        print(f"[API Checkout Error] {e}")
        return jsonify({'success': False, 'error': 'Checkout failed.'}), 500
    finally:
        connection.close()


@api_bp.route('/orders', methods=['GET'])
@jwt_required('customer')
def api_order_history():
    connection = get_db_connection()
    if not connection:
        return jsonify({'success': False, 'error': 'Database connection failed.'}), 500
    try:
        customer_id = _get_or_create_customer_id(connection, g.current_user['user_id'])
        cursor = connection.cursor(dictionary=True)
        cursor.execute("""
            SELECT o.order_id, o.total_amount, o.status, o.payment_method,
                   o.delivery_address, o.created_at,
                   COUNT(oi.order_item_id) AS item_count,
                   (SELECT m.name FROM order_items oi2
                    JOIN medicine_variants mv2 ON oi2.variant_id = mv2.variant_id
                    JOIN medicines m ON mv2.medicine_id = m.medicine_id
                    WHERE oi2.order_id = o.order_id LIMIT 1) AS first_item_name,
                   (SELECT m.image_url FROM order_items oi2
                    JOIN medicine_variants mv2 ON oi2.variant_id = mv2.variant_id
                    JOIN medicines m ON mv2.medicine_id = m.medicine_id
                    WHERE oi2.order_id = o.order_id LIMIT 1) AS first_item_image
            FROM orders o
            LEFT JOIN order_items oi ON o.order_id = oi.order_id
            WHERE o.customer_id = %s
            GROUP BY o.order_id, o.total_amount, o.status, o.payment_method, o.delivery_address, o.created_at
            ORDER BY o.created_at DESC
        """, (customer_id,))
        orders = cursor.fetchall()
        cursor.close()
        return jsonify({'success': True, 'data': serialize_row(orders)}), 200
    finally:
        connection.close()


@api_bp.route('/orders/<int:order_id>', methods=['GET'])
@jwt_required('customer')
def api_order_detail(order_id):
    connection = get_db_connection()
    if not connection:
        return jsonify({'success': False, 'error': 'Database connection failed.'}), 500
    try:
        customer_id = _get_or_create_customer_id(connection, g.current_user['user_id'])
        cursor = connection.cursor(dictionary=True)
        cursor.execute("""
            SELECT order_id, total_amount, status, cancellation_reason,
                   delivery_address, special_instructions, payment_method, created_at
            FROM orders
            WHERE order_id = %s AND customer_id = %s
        """, (order_id, customer_id))
        order = cursor.fetchone()
        if not order:
            cursor.close()
            return jsonify({'success': False, 'error': 'Order not found.'}), 404

        cursor.execute("""
            SELECT oi.order_item_id, oi.quantity, oi.price_at_purchase,
                   mv.pack_size, m.medicine_id, m.name AS medicine_name, m.image_url
            FROM order_items oi
            JOIN medicine_variants mv ON oi.variant_id = mv.variant_id
            JOIN medicines m ON mv.medicine_id = m.medicine_id
            WHERE oi.order_id = %s
        """, (order_id,))
        items = cursor.fetchall()
        cursor.close()
        return jsonify({
            'success': True,
            'data': {'order': serialize_row(order), 'items': serialize_row(items)},
        }), 200
    finally:
        connection.close()


@api_bp.route('/orders/<int:order_id>/cancel', methods=['POST'])
@jwt_required('customer')
def api_cancel_order(order_id):
    data = request.get_json(silent=True) or {}
    reason = (data.get('reason') or 'Cancelled by customer via mobile app').strip()[:255]

    connection = get_db_connection()
    if not connection:
        return jsonify({'success': False, 'error': 'Database connection failed.'}), 500

    try:
        customer_id = _get_or_create_customer_id(connection, g.current_user['user_id'])
        cursor = connection.cursor(dictionary=True)
        cursor.execute(
            "SELECT order_id, status FROM orders WHERE order_id = %s AND customer_id = %s FOR UPDATE",
            (order_id, customer_id)
        )
        order = cursor.fetchone()
        if not order:
            connection.rollback()
            cursor.close()
            return jsonify({'success': False, 'error': 'Order not found.'}), 404

        if order['status'] not in ('placed', 'confirmed'):
            connection.rollback()
            cursor.close()
            return jsonify({'success': False, 'error': 'Order cannot be cancelled at this stage.'}), 400

        cursor.execute("SELECT variant_id, quantity FROM order_items WHERE order_id = %s", (order_id,))
        for item in cursor.fetchall():
            cursor.execute(
                "UPDATE medicine_variants SET stock_qty = stock_qty + %s WHERE variant_id = %s",
                (item['quantity'], item['variant_id'])
            )

        cursor.execute(
            "UPDATE orders SET status = 'cancelled', cancellation_reason = %s WHERE order_id = %s",
            (reason, order_id)
        )
        connection.commit()
        cursor.close()
        return jsonify({'success': True, 'message': 'Order cancelled and stock restored.'}), 200
    except Exception as e:
        connection.rollback()
        print(f"[API Cancel Order Error] {e}")
        return jsonify({'success': False, 'error': 'Could not cancel order.'}), 500
    finally:
        connection.close()


@api_bp.route('/notifications', methods=['GET'])
@jwt_required()
def api_get_notifications():
    connection = get_db_connection()
    if not connection:
        return jsonify({'success': False, 'error': 'Database connection failed.'}), 500
    try:
        cursor = connection.cursor(dictionary=True)
        cursor.execute("""
            SELECT notification_id, type, title, message, link, icon, is_read, created_at
            FROM notifications
            WHERE user_id = %s
            ORDER BY created_at DESC LIMIT 30
        """, (g.current_user['user_id'],))
        rows = cursor.fetchall()
        cursor.close()
        return jsonify({
            'success': True,
            'data': serialize_row(rows),
            'unread_count': sum(1 for r in rows if not r['is_read']),
        }), 200
    finally:
        connection.close()


@api_bp.route('/notifications/read', methods=['POST'])
@jwt_required()
def api_mark_notifications_read():
    connection = get_db_connection()
    if not connection:
        return jsonify({'success': False, 'error': 'Database connection failed.'}), 500
    try:
        cursor = connection.cursor()
        cursor.execute(
            "UPDATE notifications SET is_read = TRUE WHERE user_id = %s AND is_read = FALSE",
            (g.current_user['user_id'],)
        )
        connection.commit()
        cursor.close()
        return jsonify({'success': True, 'message': 'Notifications marked as read.'}), 200
    finally:
        connection.close()
