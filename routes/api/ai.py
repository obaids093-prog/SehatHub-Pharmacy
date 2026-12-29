"""
SehatHub API v1 - AI Prescription Scanner & Health Chatbot Endpoints
Protected by JWT authentication, strict rate limiting, and image magic-byte validation.
"""

import os
import time
from flask import request, jsonify
from werkzeug.utils import secure_filename
from routes.api import api_bp
from utils.jwt_auth import jwt_required
from utils.security import validate_image_upload, api_rate_limit
from utils.ai_prescription import analyze_prescription_image
from utils.ai_chatbot import get_ai_response


@api_bp.route('/ai/scan-prescription', methods=['POST'])
@jwt_required()
@api_rate_limit('api_ai_scan', max_requests=8, window_seconds=60)
def api_v1_scan_prescription():
    """Accepts a mobile camera/gallery prescription upload and extracts structured medicines via Groq Vision."""
    if 'prescription' not in request.files:
        return jsonify({'success': False, 'error': 'Please upload a prescription image.'}), 400

    file = request.files['prescription']
    is_valid, err_msg, _ = validate_image_upload(file, allow_pdf=False)
    if not is_valid:
        return jsonify({'success': False, 'error': err_msg}), 400

    upload_dir = os.path.join('static', 'uploads', 'prescriptions')
    os.makedirs(upload_dir, exist_ok=True)
    safe_name = secure_filename(file.filename)
    saved_path = os.path.join(upload_dir, f"mob_scan_{int(time.time())}_{safe_name}")

    try:
        file.save(saved_path)
        result = analyze_prescription_image(saved_path)
        status_code = 200 if result.get('success') else 422
        return jsonify(result), status_code
    except Exception as e:
        print(f"[API AI Scan Error] {e}")
        return jsonify({'success': False, 'error': 'Failed to analyze prescription image.'}), 500


@api_bp.route('/ai/chat', methods=['POST'])
@jwt_required()
@api_rate_limit('api_ai_chat', max_requests=15, window_seconds=60)
def api_v1_ai_chat():
    """Clinical pharmacy assistant endpoint for mobile chat screen."""
    data = request.get_json(silent=True) or {}
    message = (data.get('message') or '').strip()
    history = data.get('history') if isinstance(data.get('history'), list) else []

    if not message:
        return jsonify({'success': False, 'error': 'Message is required.'}), 400
    if len(message) > 300:
        return jsonify({'success': False, 'error': 'Message must be 300 characters or fewer.'}), 400

    # Sanitize client-provided history turns
    safe_history = []
    for turn in history[-6:]:
        if isinstance(turn, dict) and turn.get('role') in ('user', 'model') and isinstance(turn.get('text'), str):
            safe_history.append({'role': turn['role'], 'text': turn['text'][:500]})

    try:
        reply = get_ai_response(message, session_history=safe_history)
        return jsonify({'success': True, 'data': {'reply': reply}}), 200
    except Exception as e:
        print(f"[API AI Chat Error] {e}")
        return jsonify({'success': False, 'error': 'AI assistant is temporarily unavailable.'}), 500
