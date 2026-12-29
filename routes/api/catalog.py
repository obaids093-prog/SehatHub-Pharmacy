"""
SehatHub API v1 - Catalog, Categories, Brands & Reviews
Public read endpoints for the mobile home screen, catalog filters, and product detail screens.
"""

from flask import request, jsonify, g
from config.database import get_db_connection
from routes.api import api_bp, serialize_row
from utils.jwt_auth import jwt_required
from utils.security import parse_bounded_int


@api_bp.route('/home', methods=['GET'])
def api_home():
    """
    Returns rich curated sections for the Mobile Home screen (mirrors website home()):
    - categories (with counts)
    - bestsellers
    - category_sections (grouped up to 4 medicines per category)
    - brands (top companies with medicine counts)
    - stats (customers, orders_delivered, pharmacists, cities)
    """
    connection = get_db_connection()
    if not connection:
        return jsonify({'success': False, 'error': 'Database connection failed.'}), 500

    try:
        cursor = connection.cursor(dictionary=True)

        cursor.execute("""
            SELECT c.category_id, c.name, COUNT(m.medicine_id) AS medicine_count
            FROM categories c
            LEFT JOIN medicines m ON c.category_id = m.category_id AND m.is_active = TRUE
            GROUP BY c.category_id, c.name
            ORDER BY c.name
        """)
        categories = cursor.fetchall()

        cursor.execute("""
            SELECT m.medicine_id, m.name, m.generic_name, m.type, m.image_url,
                   b.name AS brand_name, c.name AS category_name,
                   MIN(mv.price) AS min_price,
                   COALESCE(SUM(mv.stock_qty), 0) AS total_stock,
                   (SELECT mv2.variant_id FROM medicine_variants mv2
                    WHERE mv2.medicine_id = m.medicine_id ORDER BY mv2.price ASC LIMIT 1) AS default_variant_id
            FROM medicines m
            LEFT JOIN brands b ON m.brand_id = b.brand_id
            LEFT JOIN categories c ON m.category_id = c.category_id
            LEFT JOIN medicine_variants mv ON m.medicine_id = mv.medicine_id
            WHERE m.is_active = TRUE
            GROUP BY m.medicine_id, m.name, m.generic_name, m.type, m.image_url, b.name, c.name
            ORDER BY m.medicine_id ASC
            LIMIT 10
        """)
        bestsellers = cursor.fetchall()

        cursor.execute("""
            WITH RankedMedicines AS (
                SELECT
                    m.medicine_id, m.name, m.generic_name, m.type, m.image_url,
                    b.name AS brand_name,
                    COALESCE(c.name, 'Other') AS category_name,
                    c.category_id,
                    MIN(mv.price) AS min_price,
                    COALESCE(SUM(mv.stock_qty), 0) AS total_stock,
                    (SELECT mv2.variant_id FROM medicine_variants mv2
                     WHERE mv2.medicine_id = m.medicine_id ORDER BY mv2.price ASC LIMIT 1) AS default_variant_id,
                    ROW_NUMBER() OVER(PARTITION BY COALESCE(c.name, 'Other') ORDER BY m.medicine_id ASC) AS rn
                FROM medicines m
                LEFT JOIN brands b ON m.brand_id = b.brand_id
                LEFT JOIN categories c ON m.category_id = c.category_id
                LEFT JOIN medicine_variants mv ON m.medicine_id = mv.medicine_id
                WHERE m.is_active = TRUE
                GROUP BY m.medicine_id, m.name, m.generic_name, m.type, m.image_url, b.name, c.name, c.category_id
            )
            SELECT * FROM RankedMedicines WHERE rn <= 4
        """)
        sec_rows = cursor.fetchall()
        section_map = {}
        for row in sec_rows:
            cid = row['category_id']
            cname = row['category_name']
            key = (cid, cname)
            if key not in section_map:
                section_map[key] = {'category_id': cid, 'category_name': cname, 'items': []}
            section_map[key]['items'].append(row)
        category_sections = list(section_map.values())

        cursor.execute("""
            SELECT b.brand_id, b.name, COUNT(m.medicine_id) AS medicine_count
            FROM brands b
            JOIN medicines m ON b.brand_id = m.brand_id AND m.is_active = TRUE
            WHERE b.name IS NOT NULL
            GROUP BY b.brand_id, b.name
            ORDER BY medicine_count DESC, b.name ASC
            LIMIT 12
        """)
        brands = cursor.fetchall()

        stats = {'customers': 0, 'orders_delivered': 0, 'pharmacists': 0, 'cities': 0}
        cursor.execute("SELECT COUNT(*) AS count FROM customers")
        stats['customers'] = cursor.fetchone()['count'] or 0
        cursor.execute("SELECT COUNT(*) AS count FROM orders WHERE status = 'delivered'")
        stats['orders_delivered'] = cursor.fetchone()['count'] or 0
        cursor.execute("SELECT COUNT(*) AS count FROM pharmacists")
        stats['pharmacists'] = cursor.fetchone()['count'] or 0
        cursor.execute("SELECT COUNT(DISTINCT city) AS count FROM customers WHERE city IS NOT NULL AND city != ''")
        stats['cities'] = cursor.fetchone()['count'] or 0

        cursor.close()

        return jsonify({
            'success': True,
            'data': {
                'categories': serialize_row(categories),
                'featured': serialize_row(bestsellers),
                'bestsellers': serialize_row(bestsellers),
                'category_sections': serialize_row(category_sections),
                'brands': serialize_row(brands),
                'stats': stats,
            }
        }), 200
    finally:
        connection.close()


@api_bp.route('/categories', methods=['GET'])
def api_categories():
    """Lists all active medicine categories with product counts."""
    connection = get_db_connection()
    if not connection:
        return jsonify({'success': False, 'error': 'Database connection failed.'}), 500

    try:
        cursor = connection.cursor(dictionary=True)
        cursor.execute("""
            SELECT c.category_id, c.name, COUNT(m.medicine_id) AS medicine_count
            FROM categories c
            LEFT JOIN medicines m ON c.category_id = m.category_id AND m.is_active = TRUE
            GROUP BY c.category_id, c.name
            ORDER BY c.name
        """)
        rows = cursor.fetchall()
        cursor.close()
        return jsonify({'success': True, 'data': serialize_row(rows)}), 200
    finally:
        connection.close()


@api_bp.route('/medicines', methods=['GET'])
def api_medicines():
    """Paginated medicine catalog with search, category, brand, and type filters."""
    search = (request.args.get('search') or '').strip()
    category_id = request.args.get('category_id', type=int)
    brand_id = request.args.get('brand_id', type=int)
    med_type = (request.args.get('type') or '').strip()
    page = parse_bounded_int(request.args.get('page'), default=1, min_val=1, max_val=500)
    limit = parse_bounded_int(request.args.get('limit'), default=20, min_val=1, max_val=50)
    offset = (page - 1) * limit

    conditions = ["m.is_active = TRUE"]
    params = []

    if search:
        like = f"%{search}%"
        conditions.append("(m.name LIKE %s OR m.generic_name LIKE %s OR b.name LIKE %s)")
        params.extend([like, like, like])
    if category_id:
        conditions.append("m.category_id = %s")
        params.append(category_id)
    if brand_id:
        conditions.append("m.brand_id = %s")
        params.append(brand_id)
    if med_type in ('OTC', 'Prescription'):
        conditions.append("m.type = %s")
        params.append(med_type)

    where_clause = " AND ".join(conditions)

    connection = get_db_connection()
    if not connection:
        return jsonify({'success': False, 'error': 'Database connection failed.'}), 500

    try:
        cursor = connection.cursor(dictionary=True)
        cursor.execute(f"""
            SELECT m.medicine_id, m.name, m.generic_name, m.type, m.image_url,
                   b.name AS brand_name, c.name AS category_name, c.category_id,
                   MIN(mv.price) AS min_price,
                   MAX(mv.price) AS max_price,
                   COALESCE(SUM(mv.stock_qty), 0) AS total_stock,
                   (SELECT mv2.variant_id FROM medicine_variants mv2
                    WHERE mv2.medicine_id = m.medicine_id ORDER BY mv2.price ASC LIMIT 1) AS default_variant_id
            FROM medicines m
            LEFT JOIN brands b ON m.brand_id = b.brand_id
            LEFT JOIN categories c ON m.category_id = c.category_id
            LEFT JOIN medicine_variants mv ON m.medicine_id = mv.medicine_id
            WHERE {where_clause}
            GROUP BY m.medicine_id, m.name, m.generic_name, m.type, m.image_url, b.name, c.name, c.category_id
            ORDER BY m.name ASC
            LIMIT %s OFFSET %s
        """, (*params, limit, offset))
        items = cursor.fetchall()
        cursor.close()

        return jsonify({
            'success': True,
            'data': serialize_row(items),
            'pagination': {'page': page, 'limit': limit, 'count': len(items)},
        }), 200
    finally:
        connection.close()


@api_bp.route('/medicines/<int:medicine_id>', methods=['GET'])
def api_medicine_detail(medicine_id):
    """Returns full medicine metadata, pack variants, and customer reviews."""
    connection = get_db_connection()
    if not connection:
        return jsonify({'success': False, 'error': 'Database connection failed.'}), 500

    try:
        cursor = connection.cursor(dictionary=True)
        cursor.execute("""
            SELECT m.medicine_id, m.name, m.generic_name, m.type, m.description,
                   m.usage_info, m.side_effects, m.image_url, m.is_active,
                   b.name AS brand_name, c.name AS category_name, c.category_id
            FROM medicines m
            LEFT JOIN brands b ON m.brand_id = b.brand_id
            LEFT JOIN categories c ON m.category_id = c.category_id
            WHERE m.medicine_id = %s AND m.is_active = TRUE
        """, (medicine_id,))
        medicine = cursor.fetchone()
        if not medicine:
            cursor.close()
            return jsonify({'success': False, 'error': 'Medicine not found.'}), 404

        cursor.execute("""
            SELECT variant_id, pack_size, price, stock_qty
            FROM medicine_variants
            WHERE medicine_id = %s
            ORDER BY price ASC
        """, (medicine_id,))
        variants = cursor.fetchall()

        cursor.execute("""
            SELECT r.review_id, r.rating, r.comment, r.created_at, u.full_name AS author_name
            FROM reviews r
            JOIN customers cust ON r.customer_id = cust.customer_id
            JOIN users u ON cust.user_id = u.user_id
            WHERE r.medicine_id = %s
            ORDER BY r.created_at DESC
            LIMIT 20
        """, (medicine_id,))
        reviews = cursor.fetchall()
        cursor.close()

        avg_rating = round(sum(r['rating'] for r in reviews) / len(reviews), 1) if reviews else 0.0
        return jsonify({
            'success': True,
            'data': {
                'medicine': serialize_row(medicine),
                'variants': serialize_row(variants),
                'reviews': serialize_row(reviews),
                'rating_summary': {'average': avg_rating, 'count': len(reviews)},
            }
        }), 200
    finally:
        connection.close()


@api_bp.route('/medicines/<int:medicine_id>/reviews', methods=['POST'])
@jwt_required('customer')
def api_add_review(medicine_id):
    """Submits a rating (1-5) and optional comment from a customer."""
    data = request.get_json(silent=True) or {}
    rating = parse_bounded_int(data.get('rating'), default=0, min_val=0, max_val=5)
    comment = (data.get('comment') or '').strip()[:500] or None

    if rating < 1 or rating > 5:
        return jsonify({'success': False, 'error': 'Rating must be between 1 and 5.'}), 400

    connection = get_db_connection()
    if not connection:
        return jsonify({'success': False, 'error': 'Database connection failed.'}), 500

    try:
        cursor = connection.cursor(dictionary=True)
        cursor.execute("SELECT customer_id FROM customers WHERE user_id = %s", (g.current_user['user_id'],))
        cust = cursor.fetchone()
        if not cust:
            cursor.close()
            return jsonify({'success': False, 'error': 'Customer profile not found.'}), 404

        cursor.execute(
            "INSERT INTO reviews (customer_id, medicine_id, rating, comment) VALUES (%s, %s, %s, %s)",
            (cust['customer_id'], medicine_id, rating, comment)
        )
        connection.commit()
        cursor.close()
        return jsonify({'success': True, 'message': 'Review submitted.'}), 201
    finally:
        connection.close()
