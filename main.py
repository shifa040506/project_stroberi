import json
import os
import threading
import time
from dotenv import load_dotenv
import mysql.connector
import paho.mqtt.client as mqtt

import firebase_admin
from firebase_admin import credentials, db
from flask import Flask, jsonify, request
from flask_cors import CORS

from state import BASE_DIR, latest_sensor, latest_result
from auth_backend import auth_bp
from ai_backend import create_ai_routes
from parameter_backend import garden_bp
from roi_backend import roi_bp
from web_backend import web_bp
from iot_sensor_backend import iot_bp, update_sensor_from_mqtt
from camera_backend import camera_bp
from leaf_mobile_backend import leaf_mobile_bp

# =====================================================
# INISIALISASI FLASK, ENV, MYSQL & FIREBASE
# =====================================================
load_dotenv(os.path.join(BASE_DIR, ".env"))

app = Flask(__name__)
app.secret_key = os.getenv("JWT_SECRET", "strawberry_greenhouse_secret_2026")
CORS(app)
app.config["MAX_CONTENT_LENGTH"] = 15 * 1024 * 1024

DB_CONFIG = {
    "host": os.getenv("DB_HOST"),
    "port": int(os.getenv("DB_PORT", 3306)),
    "user": os.getenv("DB_USER"),
    "password": os.getenv("DB_PASSWORD"),
    "database": os.getenv("DB_NAME"),
}


def get_db_connection():
    return mysql.connector.connect(**DB_CONFIG)


try:
    conn = get_db_connection()
    print("Koneksi MySQL berhasil!")
    conn.close()
except Exception as e:
    print("Koneksi MySQL gagal:", e)

firebase_ready = False
FIREBASE_LATEST_PATH = os.getenv("FIREBASE_LATEST_PATH", "sensor_greenhouse/latest").strip("/")

try:
    firebase_credentials = {
        "type": "service_account",
        "project_id": os.getenv("FIREBASE_PROJECT_ID", ""),
        "private_key_id": os.getenv("FIREBASE_PRIVATE_KEY_ID", ""),
        "private_key": os.getenv("FIREBASE_PRIVATE_KEY", "").replace("\\n", "\n"),
        "client_email": os.getenv("FIREBASE_CLIENT_EMAIL", ""),
        "client_id": os.getenv("FIREBASE_CLIENT_ID", ""),
        "token_uri": "https://oauth2.googleapis.com/token",
    }
    FIREBASE_DB_URL = os.getenv("FIREBASE_DATABASE_URL", "").strip()
    if not FIREBASE_DB_URL or not all((
        firebase_credentials["project_id"],
        firebase_credentials["private_key"],
        firebase_credentials["client_email"],
    )):
        raise RuntimeError("Konfigurasi Firebase belum lengkap di .env.")
    cred = credentials.Certificate(firebase_credentials)
    firebase_admin.initialize_app(cred, {"databaseURL": FIREBASE_DB_URL})
    firebase_ready = True
    print("Firebase berhasil diinisialisasi!")
except Exception as e:
    print("Gagal inisialisasi Firebase:", e)

# =====================================================
# INISIALISASI MQTT MOSQUITTO & SINKRONISASI FIREBASE
# =====================================================
MQTT_HOST = os.getenv("MQTT_BROKER_HOST", os.getenv("MQTT_HOST", "127.0.0.1"))
MQTT_PORT = int(os.getenv("MQTT_BROKER_PORT", os.getenv("MQTT_PORT", "1883")))
MQTT_USER = os.getenv("MQTT_USERNAME", os.getenv("MQTT_USER", ""))
MQTT_PASS = os.getenv("MQTT_PASSWORD", os.getenv("MQTT_PASS", ""))
MQTT_TOPICS = os.getenv("MQTT_TOPICS", "sensor/#")

mqtt_data = {}
_mqtt_lock = threading.Lock()
_mqtt_started = False


def _cast_value(val):
    if isinstance(val, (int, float, bool)) or val is None:
        return val
    s = str(val).strip()
    if s == "":
        return s
    try:
        num = float(s)
        return int(num) if num.is_integer() else num
    except ValueError:
        return s


def _sync_mqtt_to_firebase(topic: str, parsed_payload, waktu_str: str):
    if not firebase_ready or not firebase_admin._apps:
        return

    updates = {}
    if isinstance(parsed_payload, dict):
        for k, v in parsed_payload.items():
            clean_key = str(k).strip()
            if clean_key:
                updates[clean_key] = _cast_value(v)
    else:
        topic_key = topic.split("/")[-1].strip()
        if topic_key:
            updates[topic_key] = _cast_value(parsed_payload)

    if not updates:
        return

    updates["waktu"] = waktu_str

    try:
        db.reference(FIREBASE_LATEST_PATH).update(updates)
    except Exception as e:
        print(f"Gagal update Firebase ({FIREBASE_LATEST_PATH}):", e)


def _on_mqtt_connect(client, userdata, flags, reason_code, properties=None):
    is_ok = str(reason_code) == "0" or getattr(reason_code, "value", None) == 0
    if is_ok:
        print(f"MQTT terhubung ke {MQTT_HOST}:{MQTT_PORT} (user={MQTT_USER or 'anonim'})")
        for topic in [t.strip() for t in MQTT_TOPICS.split(",") if t.strip()]:
            client.subscribe(topic, qos=1)
            print(f"Subscribed ke topik MQTT: {topic}")
    else:
        print(f"MQTT gagal terhubung, kode status: {reason_code}")


def _on_mqtt_message(client, userdata, msg):
    raw_payload = msg.payload.decode("utf-8", errors="replace").strip()
    try:
        parsed = json.loads(raw_payload)
    except json.JSONDecodeError:
        parsed = _cast_value(raw_payload)

    waktu_str = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime())
    entry = {
        "value": parsed,
        "time": time.time(),
    }
    mqtt_data[msg.topic] = entry
    update_sensor_from_mqtt(msg.topic, parsed, waktu_str)
    _sync_mqtt_to_firebase(msg.topic, parsed, waktu_str)
    print(f"[MQTT -> Firebase] {msg.topic} -> {parsed} ({waktu_str})")


def _on_mqtt_disconnect(client, userdata, disconnect_flags, reason_code, properties=None):
    print(f"MQTT terputus (rc={reason_code}), mencoba reconnect otomatis.")


try:
    mqtt_client = mqtt.Client(
        callback_api_version=mqtt.CallbackAPIVersion.VERSION2,
        client_id=f"flask_main_{os.getpid()}",
    )
except AttributeError:
    mqtt_client = mqtt.Client(client_id=f"flask_main_{os.getpid()}")

if MQTT_USER:
    mqtt_client.username_pw_set(MQTT_USER, MQTT_PASS)

mqtt_client.on_connect = _on_mqtt_connect
mqtt_client.on_message = _on_mqtt_message
mqtt_client.on_disconnect = _on_mqtt_disconnect

app.config["MQTT_CLIENT"] = mqtt_client
app.config["MQTT_DATA"] = mqtt_data


def start_mqtt():
    global _mqtt_started
    with _mqtt_lock:
        if _mqtt_started:
            return
        mqtt_client.connect_async(MQTT_HOST, MQTT_PORT, keepalive=60)
        mqtt_client.loop_start()
        _mqtt_started = True


def publish_mqtt_command(subtopic_or_topic: str, payload, qos: int = 1) -> bool:
    clean_topic = subtopic_or_topic.lstrip("/")
    topic = clean_topic if clean_topic.startswith("perintah/") else f"perintah/{clean_topic}"
    message = payload if isinstance(payload, str) else json.dumps(payload)
    res = mqtt_client.publish(topic, payload=message, qos=qos)
    return res.rc == mqtt.MQTT_ERR_SUCCESS


start_mqtt()


@app.get("/api/mqtt/data")
def get_mqtt_data():
    return jsonify(mqtt_data)


@app.post("/api/mqtt/perintah")
def post_mqtt_command():
    body = request.get_json(silent=True) or {}
    topik = str(body.get("topik", "")).strip()
    pesan = body.get("pesan")
    if not topik or pesan is None:
        return jsonify({"ok": False, "error": "Wajib menyertakan 'topik' dan 'pesan'"}), 400

    ok = publish_mqtt_command(topik, pesan)
    final_topic = topik.lstrip("/")
    if not final_topic.startswith("perintah/"):
        final_topic = f"perintah/{final_topic}"
    return jsonify({"ok": ok, "topic": final_topic, "payload": pesan}), (200 if ok else 500)


# =====================================================
# REGISTRASI SEMUA BLUEPRINT
# =====================================================
app.register_blueprint(auth_bp)
app.register_blueprint(garden_bp)
app.register_blueprint(
    create_ai_routes(
        lambda: {"sensor": latest_sensor, "diagnosis": latest_result}
    )
)
app.register_blueprint(roi_bp)
app.register_blueprint(web_bp)
app.register_blueprint(iot_bp)
app.register_blueprint(camera_bp)
app.register_blueprint(leaf_mobile_bp)

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5000, debug=False, use_reloader=False)