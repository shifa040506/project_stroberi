from datetime import datetime
import logging
import math
import os
from flask import Blueprint, request, jsonify
from firebase_admin import db
import mysql.connector

from auth_backend import device_required
from parameter_backend import _db_error, save_sensor_report_for_device
from state import lock, latest_sensor, control_state

iot_bp = Blueprint("iot", __name__)
logger = logging.getLogger(__name__)
FIREBASE_LATEST_PATH = os.getenv(
    "FIREBASE_LATEST_PATH",
    "sensor_greenhouse/latest",
).strip("/")

_SENSOR_FIELD_ALIASES = {
    "suhu": "suhu",
    "suhu_udara": "suhu",
    "temperature": "suhu",
    "temp": "suhu",
    "kelembapan_tanah": "kelembapan_tanah",
    "kelembaban_tanah": "kelembapan_tanah",
    "soil": "kelembapan_tanah",
    "soil_moisture": "kelembapan_tanah",
    "tanah": "kelembapan_tanah",
    "kipas": "kipas",
    "fan": "kipas",
    "pompa": "pompa",
    "pump": "pompa",
}


def _normalize_sensor_payload(payload):
    normalized = {}
    for raw_key, value in payload.items():
        key = _SENSOR_FIELD_ALIASES.get(str(raw_key).strip().lower())
        if key is None:
            continue
        if key == "suhu":
            number = float(value)
            if not math.isfinite(number):
                raise ValueError("Nilai suhu tidak valid.")
            normalized[key] = round(number, 1)
        elif key == "kelembapan_tanah":
            number = float(value)
            if not math.isfinite(number):
                raise ValueError("Nilai kelembapan tanah tidak valid.")
            normalized[key] = round(number, 1)
        else:
            normalized[key] = str(value).upper()
    return normalized


def update_sensor_from_mqtt(topic, payload, waktu):
    values = payload if isinstance(payload, dict) else {
        str(topic).split("/")[-1]: payload
    }
    try:
        normalized = _normalize_sensor_payload(values)
    except (TypeError, ValueError):
        logger.exception("Payload sensor MQTT tidak valid pada topik %s", topic)
        return
    if not normalized:
        return

    with lock:
        latest_sensor.update(normalized)
        latest_sensor["waktu"] = waktu
        sensor = dict(latest_sensor)
    if sensor["suhu"] is None or sensor["kelembapan_tanah"] is None:
        return
    try:
        saved = save_sensor_report_for_device(
            None,
            suhu_udara=sensor["suhu"],
            kelembaban_tanah=sensor["kelembapan_tanah"],
            sumber="mqtt",
        )
        if not saved:
            logger.warning(
                "Data MQTT belum dicatat: profil kebun perangkat tidak unik."
            )
    except mysql.connector.Error:
        logger.exception("Gagal menyimpan pembacaan sensor MQTT ke laporan")


def _firebase_sensor_snapshot():
    try:
        payload = db.reference(FIREBASE_LATEST_PATH).get()
    except Exception:
        logger.exception("Gagal membaca data sensor dari Firebase")
        with lock:
            snapshot = dict(latest_sensor)
        snapshot["sumber_data"] = "cache"
        snapshot["firebase_error"] = "Firebase tidak dapat dibaca."
        return snapshot

    if not isinstance(payload, dict):
        logger.warning("Data sensor Firebase bukan objek pada %s", FIREBASE_LATEST_PATH)
        with lock:
            snapshot = dict(latest_sensor)
        snapshot["sumber_data"] = "cache"
        snapshot["firebase_error"] = "Data Firebase tidak memiliki format sensor."
        return snapshot

    try:
        normalized = _normalize_sensor_payload(payload)
    except (TypeError, ValueError):
        logger.exception("Data sensor Firebase tidak valid")
        normalized = {}
    if not normalized:
        logger.warning("Firebase tidak mengirim field suhu/tanah yang dikenali")
        with lock:
            snapshot = dict(latest_sensor)
        snapshot["sumber_data"] = "cache"
        snapshot["firebase_error"] = "Field suhu/tanah tidak ditemukan di Firebase."
        return snapshot

    with lock:
        latest_sensor.update(normalized)
        latest_sensor["waktu"] = payload.get("waktu") or datetime.now().strftime(
            "%Y-%m-%d %H:%M:%S"
        )
        snapshot = dict(latest_sensor)
    snapshot["sumber_data"] = "firebase"

    if snapshot["suhu"] is None or snapshot["kelembapan_tanah"] is None:
        return snapshot
    try:
        report_saved = save_sensor_report_for_device(
            payload.get("kode_perangkat"),
            suhu_udara=snapshot["suhu"],
            kelembaban_tanah=snapshot["kelembapan_tanah"],
            sumber="api",
        )
        snapshot["report_saved"] = report_saved
        if not report_saved:
            snapshot["report_error"] = (
                "Profil perangkat tidak ditemukan; isi kode_perangkat "
                "atau pastikan hanya satu profil kebun terdaftar."
            )
    except mysql.connector.Error:
        logger.exception("Gagal menyimpan pembacaan Firebase ke laporan")
        snapshot["report_saved"] = False
        snapshot["report_error"] = "Pembacaan Firebase gagal disimpan ke MySQL."
    return snapshot

@iot_bp.route("/api/control", methods=["GET", "POST"])
def handle_control():
    if request.method == "POST":
        data = request.get_json(silent=True) or {}
        device = str(data.get("device", "")).lower()
        action = str(data.get("action", "")).upper()

        with lock:
            if action == "AUTO":
                control_state["mode"] = "AUTO"
                latest_sensor["mode"] = "AUTO"
            elif action == "PULSE_1S":
                if device == "kipas":
                    control_state["kipas_pulse"] = True
                    latest_sensor["kipas"] = "ON (1s)"
                elif device == "pompa":
                    control_state["pompa_pulse"] = True
                    latest_sensor["pompa"] = "ON (1s)"
            elif action in ["ON", "OFF"]:
                control_state["mode"] = "MANUAL"
                latest_sensor["mode"] = "MANUAL"
                if device == "kipas":
                    control_state["kipas_manual"] = action
                    latest_sensor["kipas"] = action
                elif device == "pompa":
                    control_state["pompa_manual"] = action
                    latest_sensor["pompa"] = action

        return jsonify({"status": "success", "control": control_state}), 200
    return jsonify(control_state), 200

@iot_bp.get("/api/sensor")
def sensor_read():
    return jsonify(_firebase_sensor_snapshot()), 200

@iot_bp.post("/api/sensor")
@device_required
def sensor_receive():
    data = request.get_json(silent=True) or {}
    if not isinstance(data, dict):
        return jsonify({"status": "error", "error": "Payload sensor harus berupa objek JSON."}), 400
    waktu_sekarang = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    try:
        normalized = _normalize_sensor_payload(data)
    except (TypeError, ValueError) as error:
        return jsonify({"status": "error", "error": str(error)}), 400
    if not normalized:
        return jsonify({
            "status": "error",
            "error": "Payload tidak berisi suhu atau kelembapan tanah yang dikenali.",
        }), 400

    with lock:
        cmd_to_esp = {
            "mode": control_state["mode"],
            "kipas_manual": control_state["kipas_manual"],
            "pompa_manual": control_state["pompa_manual"],
            "kipas_pulse": control_state["kipas_pulse"],
            "pompa_pulse": control_state["pompa_pulse"],
        }
        control_state["kipas_pulse"] = False
        control_state["pompa_pulse"] = False

        latest_sensor.update(normalized)
        latest_sensor.update({
            "mode": control_state["mode"],
            "waktu": waktu_sekarang,
        })
        sensor = dict(latest_sensor)

    report_saved = False
    if sensor["suhu"] is not None and sensor["kelembapan_tanah"] is not None:
        try:
            report_saved = save_sensor_report_for_device(
                data.get("kode_perangkat"),
                suhu_udara=sensor["suhu"],
                kelembaban_tanah=sensor["kelembapan_tanah"],
            )
        except mysql.connector.Error:
            return _db_error()

    try:
        db.reference("sensor_greenhouse/latest").set(latest_sensor)
    except Exception as fb_err:
        print("Gagal simpan sensor ke Firebase:", fb_err)

    response = {"status": "success", "control": cmd_to_esp, "report_saved": report_saved}
    if not report_saved:
        response["report_error"] = (
            "Profil perangkat tidak ditemukan. Isi kode_perangkat "
            "atau pastikan hanya satu profil kebun terdaftar."
            if sensor["suhu"] is not None and sensor["kelembapan_tanah"] is not None
            else "Kirim suhu dan kelembapan tanah agar laporan sensor dapat disimpan."
        )
    return jsonify(response), 200