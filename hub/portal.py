"""
Web portal for the star hub (Flask).
hub.py starts this in a background thread immediately on boot.
Open http://10.42.0.1 from any device connected to StarNet Wi-Fi
(or http://localhost on the Pi).
To open the full log directly: http://10.42.0.1/?view=logs
"""
import logging
import os

from flask import Flask, jsonify, request, send_from_directory


def run(get_state, do_send, do_settings, do_power, port=80):
    here = os.path.dirname(os.path.abspath(__file__))
    app = Flask(__name__, static_folder=os.path.join(here, "static"), static_url_path="/static")
    logging.getLogger("werkzeug").setLevel(logging.ERROR)

    @app.route("/")
    def index():
        return send_from_directory(app.static_folder, "index.html")

    @app.route("/api/state")
    def state():
        since = request.args.get("since", 0, type=int)
        hb_since = request.args.get("hb_since", 0, type=int)
        return jsonify(get_state(since, hb_since))

    @app.route("/api/send", methods=["POST"])
    def send():
        data = request.get_json(silent=True) or {}
        to = str(data.get("to", "ALL"))
        text = str(data.get("text", "")).strip()
        ok, info = do_send(to, text)
        return jsonify({"ok": ok, "info": info}), (200 if ok else 400)

    @app.route("/api/settings", methods=["POST"])
    def settings():
        data = request.get_json(silent=True) or {}
        return jsonify(do_settings(data))

    @app.route("/api/power", methods=["POST"])
    def power():
        data = request.get_json(silent=True) or {}
        online = bool(data.get("online", True))
        ok, info = do_power(online)
        return jsonify({"ok": ok, "info": info}), (200 if ok else 400)

    app.run(host="0.0.0.0", port=port, threaded=True, use_reloader=False)
