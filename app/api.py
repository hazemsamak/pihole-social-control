from flask import Blueprint, jsonify, request, current_app
from .services.discord_notifier import send_notification
from .services.pihole_client import PiHoleServiceError
from .services.service_catalog import get_service
import os
from .auth import login_required

api_v1 = Blueprint('api_v1', __name__)

@api_v1.route('/social/status', methods=['GET'])
@login_required
def get_social_status():
    pihole = current_app.config['PIHOLE_CLIENT']
    status = pihole.get_status()
    return jsonify({"status": status})

@api_v1.route('/social/toggle', methods=['POST'])
@login_required
def toggle_social_status():
    pihole = current_app.config['PIHOLE_CLIENT']
    socketio = current_app.config['SOCKETIO']
    client_ip = current_app.config['CLIENT_IP']
    
    target_action = request.json.get('action') # 'block' or 'unblock'
    enabled = (target_action == 'block')
    
    new_status = pihole.set_social_block(client_ip, enabled=enabled)
    
    if new_status != "Error":
        send_notification(new_status)
        socketio.emit('status_change', {'status': new_status}, namespace='/')
        return jsonify({"success": True, "status": new_status})
    else:
        return jsonify({"success": False, "message": "Failed to toggle status"}), 500


@api_v1.route('/services', methods=['GET'])
@login_required
def get_services():
    pihole = current_app.config['PIHOLE_CLIENT']
    try:
        return jsonify(pihole.get_services_status())
    except PiHoleServiceError:
        return jsonify({
            "error": "Upstream Error",
            "message": "Unable to load services from Pi-hole",
        }), 502


@api_v1.route('/services/<service_id>/toggle', methods=['POST'])
@login_required
def toggle_service(service_id):
    if get_service(service_id) is None:
        return jsonify({"success": False, "message": "Unknown service"}), 404

    data = request.get_json(silent=True)
    if not isinstance(data, dict) or not isinstance(data.get('enabled'), bool):
        return jsonify({
            "success": False,
            "message": "Field 'enabled' must be a boolean",
        }), 400

    enabled = data['enabled']
    pihole = current_app.config['PIHOLE_CLIENT']
    socketio = current_app.config['SOCKETIO']

    try:
        result = pihole.set_service_enabled(service_id, enabled)
    except PiHoleServiceError:
        return jsonify({
            "success": False,
            "message": "Failed to update service in Pi-hole",
        }), 502

    socketio.emit(
        'service_change',
        {
            'service_id': service_id,
            'enabled': result['service']['enabled'],
            'active_count': result['active_count'],
        },
        namespace='/',
    )
    return jsonify({
        "success": True,
        "service": result['service'],
        "active_count": result['active_count'],
        "total_count": result['total_count'],
    })
