import os
import time

from dotenv import load_dotenv
from flask import Flask, jsonify, render_template_string, request
import paho.mqtt.client as mqtt

load_dotenv()

# ====== KONFIGURASI DARI .ENV ======
MQTT_HOST = os.getenv("MQTT_BROKER_HOST", os.getenv("MQTT_HOST", "192.168.1.5"))
MQTT_PORT = int(os.getenv("MQTT_BROKER_PORT", os.getenv("MQTT_PORT", "1883")))
MQTT_USER = os.getenv("MQTT_USERNAME", os.getenv("MQTT_USER", "flask"))
MQTT_PASS = os.getenv("MQTT_PASSWORD", os.getenv("MQTT_PASS", "flask4321"))

app = Flask(__name__)

# Menyimpan nilai terakhir tiap topic: {"sensor/suhu": {"value": "28.5", "time": 1700000000}}
data = {}


def on_connect(client, userdata, flags, reason_code, properties=None):
    print("MQTT terhubung:", reason_code)
    if str(reason_code) == "0" or getattr(reason_code, "value", None) == 0:
        client.subscribe("sensor/#", qos=1)


def on_message(client, userdata, msg):
    data[msg.topic] = {
        "value": msg.payload.decode(errors="replace"),
        "time": time.time(),
    }


# Kompatibel dengan paho-mqtt 2.x dan 1.x
try:
    mqtt_client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)
except AttributeError:
    mqtt_client = mqtt.Client()

if MQTT_USER:
    mqtt_client.username_pw_set(MQTT_USER, MQTT_PASS)

mqtt_client.on_connect = on_connect
mqtt_client.on_message = on_message
mqtt_client.connect(MQTT_HOST, MQTT_PORT, 60)
mqtt_client.loop_start()


HTML = """
<!doctype html>
<html lang="id">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Dashboard Monitoring Cabai</title>
<style>
  :root { --bg:#f4f6f8; --card:#ffffff; --text:#1d2733; --muted:#6b7785; --ok:#1f9d55; --off:#8a94a0; }
  @media (prefers-color-scheme: dark) {
    :root { --bg:#12171d; --card:#1c242d; --text:#e8edf2; --muted:#93a0ad; --ok:#3ecf7a; --off:#6b7785; }
  }
  body { margin:0; font-family: system-ui, sans-serif; background:var(--bg); color:var(--text); }
  main { max-width:760px; margin:0 auto; padding:24px 16px; }
  h1 { font-size:1.3rem; margin:0 0 4px; }
  .sub { color:var(--muted); font-size:.85rem; margin-bottom:20px; }
  .grid { display:grid; grid-template-columns:repeat(auto-fit,minmax(150px,1fr)); gap:12px; }
  .card { background:var(--card); border-radius:12px; padding:16px; }
  .label { color:var(--muted); font-size:.8rem; }
  .value { font-size:1.8rem; font-weight:600; margin-top:6px; }
  .unit { font-size:.9rem; color:var(--muted); font-weight:400; }
  .on { color:var(--ok); } .off { color:var(--off); }
  #status { margin-top:16px; font-size:.8rem; color:var(--muted); }
</style>
</head>
<body>
<main>
  <h1>Dashboard Monitoring Cabai</h1>
  <div class="sub">Data dari ESP8266 via MQTT, diperbarui otomatis tiap 2 detik</div>
  <div class="grid">
    <div class="card"><div class="label">Suhu</div><div class="value" id="suhu">-</div></div>
    <div class="card"><div class="label">Kelembapan Udara</div><div class="value" id="kelembapan">-</div></div>
    <div class="card"><div class="label">Kelembapan Tanah</div><div class="value" id="tanah">-</div></div>
    <div class="card"><div class="label">Pompa</div><div class="value" id="pompa">-</div></div>
    <div class="card"><div class="label">Kipas</div><div class="value" id="kipas">-</div></div>
  </div>
  <div id="status">Menunggu data...</div>
</main>
<script>
function nilai(d, topik) { return d["sensor/" + topik] ? d["sensor/" + topik].value : null; }

function tampil(id, v, unit) {
  const el = document.getElementById(id);
  if (v === null) { el.textContent = "-"; el.className = "value"; return; }
  if (unit === "onoff") {
    el.textContent = v;
    el.className = "value " + (v === "ON" ? "on" : "off");
  } else {
    el.innerHTML = v + ' <span class="unit">' + unit + '</span>';
    el.className = "value";
  }
}

async function muat() {
  try {
    const r = await fetch("/api/data");
    const d = await r.json();
    tampil("suhu", nilai(d, "suhu"), "°C");
    tampil("kelembapan", nilai(d, "kelembapan"), "%");
    tampil("tanah", nilai(d, "tanah"), "/ 40");
    tampil("pompa", nilai(d, "pompa"), "onoff");
    tampil("kipas", nilai(d, "kipas"), "onoff");

    const waktu = Object.values(d).map(x => x.time);
    const status = document.getElementById("status");
    if (waktu.length) {
      const umur = Math.round(Date.now() / 1000 - Math.max(...waktu));
      status.textContent = "Data terakhir diterima " + umur + " detik lalu";
    } else {
      status.textContent = "Belum ada data dari ESP8266";
    }
  } catch (e) {
    document.getElementById("status").textContent = "Gagal menghubungi server Flask";
  }
}
setInterval(muat, 2000);
muat();
</script>
</body>
</html>
"""


@app.route("/")
def index():
    return render_template_string(HTML)


@app.route("/api/data")
def api_data():
    return jsonify(data)


@app.route("/api/perintah", methods=["POST"])
def api_perintah():
    body = request.get_json(silent=True) or {}
    topik_suffix = str(body.get("topik", "")).lstrip("/")
    pesan = body.get("pesan")
    if not topik_suffix or pesan is None:
        return jsonify({"ok": False, "error": "Wajib menyertakan 'topik' dan 'pesan'"}), 400

    topik_penuh = f"perintah/{topik_suffix}"
    res = mqtt_client.publish(topik_penuh, str(pesan), qos=1)
    return jsonify({"ok": res.rc == mqtt.MQTT_ERR_SUCCESS, "topic": topik_penuh, "payload": str(pesan)})


if __name__ == "__main__":
    # use_reloader=False supaya koneksi MQTT tidak terduplikasi
    app.run(host="0.0.0.0", port=5000, use_reloader=False)