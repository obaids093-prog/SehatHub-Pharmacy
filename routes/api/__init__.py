"""
SehatHub - Versioned Mobile & Client REST API Package (/api/v1)
Registers modular API sub-routes for Auth, Catalog, Customer Orders, AI, and Staff Panels.
"""

from decimal import Decimal
from datetime import datetime, date
from flask import Blueprint, jsonify

api_bp = Blueprint('api_v1', __name__, url_prefix='/api/v1')


def serialize_row(row):
    """Converts MySQL Decimal and datetime values into JSON-safe primitives."""
    if row is None:
        return None
    if isinstance(row, list):
        return [serialize_row(item) for item in row]
    if isinstance(row, dict):
        out = {}
        for k, v in row.items():
            if isinstance(v, Decimal):
                out[k] = float(v)
            elif isinstance(v, (datetime, date)):
                out[k] = v.isoformat()
            else:
                out[k] = v
        return out
    return row


@api_bp.route('/health', methods=['GET'])
def health_check():
    """Lightweight liveness & database connectivity probe."""
    from config.database import get_db_connection
    conn = get_db_connection()
    db_ok = False
    if conn:
        try:
            cur = conn.cursor()
            cur.execute("SELECT 1")
            cur.fetchone()
            cur.close()
            db_ok = True
        finally:
            conn.close()

    status_code = 200 if db_ok else 503
    return jsonify({
        'success': db_ok,
        'service': 'sehathub-api',
        'version': 'v1',
        'database': 'connected' if db_ok else 'unreachable',
    }), status_code


# Import route modules so decorators register onto api_bp
from routes.api import auth, catalog, customer, ai, staff  # noqa: E402, F401
