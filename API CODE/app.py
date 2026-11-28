import json
import os
import re
import time
import queue
import threading
import traceback
from typing import Any

import requests
from flask import Flask, Response, jsonify, request, render_template_string


# --------------------------------------------------------------------------
# config
# --------------------------------------------------------------------------

HOST    = os.getenv("HOST", "0.0.0.0")
PORT    = int(os.getenv("PORT", "8090"))
TIMEOUT = float(os.getenv("TIMEOUT", "30"))
PROXY   = os.getenv("PROXY", "")
API_KEY = os.getenv("API_KEY", "")

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/143.0.0.0 Safari/537.36"
)

BASE  = "https://vahan.parivahan.gov.in/vahanservice/vahan/ui"
HOME  = f"{BASE}/statevalidation/homepage.xhtml"
HOME_B64 = HOME + "?statecd=Mzc2MzM2MzAzNjY0MzIzODM3NjIzNjY0MzY2MjM3NDQ0Yw=="
LOGIN = f"{BASE}/usermgmt/login.xhtml"
FORM  = f"{BASE}/balanceservice/form_reschedule_fitness.xhtml"

app = Flask(__name__)


# --------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------

def _viewstate(html: str) -> str | None:
    for pat in (
        r'name=["\']javax\.faces\.ViewState["\'][^>]*value=["\']([^"\']*)["\']',
        r'value=["\']([^"\']*)["\'][^>]*name=["\']javax\.faces\.ViewState["\']',
    ):
        m = re.search(pat, html)
        if m:
            return m.group(1)
    return None


def _viewstate_ajax(txt: str) -> str | None:
    m = re.search(
        r'<update id="j_id1:javax\.faces\.ViewState:0"><!\[CDATA\[(.*?)\]\]></update>',
        txt,
    )
    return m.group(1) if m else None


def _proxy_dict() -> dict[str, str]:
    return {"http": PROXY, "https": PROXY} if PROXY else {}


def _clean(s: Any, upper: bool = True) -> str:
    s = re.sub(r"[^A-Za-z0-9]", "", str(s or ""))
    return s.upper() if upper else s


# --------------------------------------------------------------------------
# the walk
# --------------------------------------------------------------------------

def lookup(vehicle: str, chassis: str, log: "queue.Queue[dict[str, Any]]") -> str:
    t0 = time.time()

    def emit(step: str, detail: Any = None, status: str = "ok"):
        log.put({
            "t": round(time.time() - t0, 2),
            "step": step,
            "status": status,
            "detail": detail,
        })

    s = requests.Session()
    s.headers.update({
        "User-Agent": UA,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9",
    })
    s.proxies.update(_proxy_dict())

    ajax = {
        "Accept": "application/xml, text/xml, */*; q=0.01",
        "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
        "Faces-Request": "partial/ajax",
        "X-Requested-With": "XMLHttpRequest",
        "Origin": "https://vahan.parivahan.gov.in",
    }

    # 1. homepage
    emit("homepage", "GET " + HOME_B64[:80] + "...", "run")
    r = s.get(HOME_B64, timeout=TIMEOUT)
    vs = _viewstate(r.text)
    if not vs:
        emit("homepage", "ViewState missing - not Indian IP? Set PROXY env.", "fail")
        return "Not Found"
    emit("homepage", {"status": r.status_code, "viewstate_len": len(vs)}, "ok")

    cb = "j_idt193"
    m = re.search(r'<div[^>]*id="(j_idt\d+)"[^>]*class="[^"]*ui-chkbox', r.text)
    if m:
        cb = m.group(1)
    emit("homepage", f"checkbox id = {cb}", "info")
    ajax["Referer"] = HOME_B64

    def step(label: str, url: str, data: dict):
        nonlocal vs
        emit(label, "POST", "run")
        resp = s.post(url, data=data, headers=ajax, timeout=TIMEOUT)
        vs = _viewstate_ajax(resp.text) or vs
        emit(label, {"status": resp.status_code, "viewstate_len": len(vs)}, "ok")
        return resp

    # 2. office
    step("select_office", HOME, {
        "javax.faces.partial.ajax": "true",
        "javax.faces.source": "fit_c_office_to",
        "javax.faces.partial.execute": "fit_c_office_to",
        "javax.faces.behavior.event": "change",
        "javax.faces.partial.event": "change",
        "homepageformid": "homepageformid",
        "fit_c_office_to_input": "1",
        "javax.faces.ViewState": vs,
    })

    # 3. checkbox
    step("tick_checkbox", HOME, {
        "javax.faces.partial.ajax": "true",
        "javax.faces.source": cb,
        "javax.faces.partial.execute": cb,
        "javax.faces.partial.render": "proccedHomeButtonId",
        "javax.faces.behavior.event": "change",
        "homepageformid": "homepageformid",
        f"{cb}_input": "on",
        "javax.faces.ViewState": vs,
    })

    # 4. proceed
    r4 = step("proceed", HOME, {
        "javax.faces.partial.ajax": "true",
        "javax.faces.source": "proccedHomeButtonId",
        "javax.faces.partial.execute": "@all",
        "proccedHomeButtonId": "proccedHomeButtonId",
        "homepageformid": "homepageformid",
        f"{cb}_input": "on",
        "javax.faces.ViewState": vs,
    })

    # 5. dialog
    db = "j_idt536"
    m = re.search(r'id="(j_idt\d+)"[^>]*class="[^"]*ui-button', r4.text)
    if m:
        db = m.group(1)
    emit("dialog", f"OK button id = {db}", "info")
    step("dialog_ok", HOME, {
        "javax.faces.partial.ajax": "true",
        "javax.faces.source": db,
        "javax.faces.partial.execute": "@all",
        db: db,
        "homepageformid": "homepageformid",
        f"{cb}_input": "on",
        "javax.faces.ViewState": vs,
    })

    # 6. login page
    emit("login_page", "GET " + LOGIN, "run")
    r6 = s.get(LOGIN + "?faces-redirect=true", timeout=TIMEOUT, allow_redirects=True)
    vs = _viewstate(r6.text)
    if not vs:
        emit("login_page", "ViewState missing", "fail")
        return "Not Found"
    emit("login_page", {"status": r6.status_code}, "ok")

    fb = "j_idt506"
    m = re.search(r'id="(j_idt\d+)"[^>]*name="\1"[^>]*type="submit"', r6.text)
    if m:
        fb = m.group(1)
    emit("login_page", f"fitness button id = {fb}", "info")

    # 7. click fitness
    emit("click_fitness", "POST", "run")
    s.post(LOGIN, data={
        "loginForm": "loginForm",
        fb: fb,
        "javax.faces.ViewState": vs,
        "fitbalcTest": "fitbalcTest",
        "pur_cd": "86",
    }, headers={
        "Content-Type": "application/x-www-form-urlencoded",
        "Origin": "https://vahan.parivahan.gov.in",
        "Referer": LOGIN + "?faces-redirect=true",
        "User-Agent": UA,
    }, timeout=TIMEOUT, allow_redirects=True)
    emit("click_fitness", "done", "ok")

    # 8. form page
    emit("form_page", "GET " + FORM, "run")
    r8 = s.get(FORM, headers={
        "Referer": LOGIN + "?faces-redirect=true",
        "User-Agent": UA,
    }, timeout=TIMEOUT)
    vs = _viewstate(r8.text)
    if not vs:
        emit("form_page", "ViewState missing", "fail")
        return "Not Found"
    emit("form_page", {"status": r8.status_code}, "ok")

    # 9. submit
    emit("submit_form", {"vehicle": vehicle, "chassis_last5": chassis[-5:]}, "run")
    ajax["Referer"] = FORM
    r9 = s.post(FORM, data={
        "javax.faces.partial.ajax": "true",
        "javax.faces.source": "balanceFeesFine:validate_dtls",
        "javax.faces.partial.execute": "@all",
        "javax.faces.partial.render": "balanceFeesFine:auth_panel",
        "balanceFeesFine:validate_dtls": "balanceFeesFine:validate_dtls",
        "balanceFeesFine": "balanceFeesFine",
        "balanceFeesFine:tf_reg_no": vehicle,
        "balanceFeesFine:tf_chasis_no": chassis[-5:],
        "javax.faces.ViewState": vs,
    }, headers=ajax, timeout=TIMEOUT)
    emit("submit_form", {"status": r9.status_code, "body_len": len(r9.text)}, "ok")

    # 10. parse
    txt = r9.text
    for pat in (
        r'id="balanceFeesFine:tf_mobile"[^>]*value="(\d{10})"',
        r'value="(\d{10})"[^>]*id="balanceFeesFine:tf_mobile"',
    ):
        m = re.search(pat, txt, re.DOTALL)
        if m:
            emit("parse_mobile", {"mobile": m.group(1)}, "ok")
            return m.group(1)

    fallback = re.findall(r"\b[6-9]\d{9}\b", txt)
    if fallback:
        emit("parse_mobile", {"mobile": fallback[0], "source": "fallback"}, "ok")
        return fallback[0]

    emit("parse_mobile", "no mobile in response", "fail")
    return "Not Found"


# --------------------------------------------------------------------------
# auth + health
# --------------------------------------------------------------------------

@app.before_request
def _auth():
    if request.path == "/healthz":
        return None
    if API_KEY and request.path.startswith("/api/"):
        key = request.headers.get("X-API-Key") or request.args.get("api_key")
        if key != API_KEY:
            return jsonify({"error": "unauthorized"}), 401
    return None


@app.route("/healthz")
def healthz():
    return jsonify({"ok": True}), 200


# --------------------------------------------------------------------------
# routes
# --------------------------------------------------------------------------

@app.route("/")
def index():
    return render_template_string(HTML)


@app.route("/api/lookup", methods=["POST"])
def api_lookup():
    body    = request.get_json(silent=True) or {}
    vehicle = _clean(body.get("vehicle_number"))
    chassis = _clean(body.get("chassis"))

    if not (6 <= len(vehicle) <= 12):
        return jsonify({"error": "invalid vehicle_number"}), 400
    if len(chassis) < 5:
        return jsonify({"error": "chassis required (min 5 chars)"}), 400

    try:
        mobile = lookup(vehicle, chassis, queue.Queue())
    except requests.RequestException as exc:
        return jsonify({"error": f"vahan unreachable: {exc}"}), 502
    except Exception as exc:
        traceback.print_exc()
        return jsonify({"error": f"{type(exc).__name__}: {exc}"}), 500

    return jsonify({
        "vehicle": vehicle,
        "chassis": chassis,
        "mobile":  mobile,
        "found":   mobile != "Not Found",
    })


@app.route("/api/stream")
def api_stream():
    vehicle = _clean(request.args.get("vehicle"))
    chassis = _clean(request.args.get("chassis"))

    def generate():
        if len(vehicle) < 6 or len(chassis) < 5:
            yield f"data: {json.dumps({'step':'validate','status':'fail','detail':'invalid input'})}\n\n"
            return

        log: "queue.Queue[dict[str, Any]]" = queue.Queue()
        result = {"mobile": "Not Found"}

        def worker():
            try:
                result["mobile"] = lookup(vehicle, chassis, log)
            except Exception as exc:
                log.put({"t": 0, "step": "error", "status": "fail", "detail": str(exc)})
            finally:
                log.put(None)

        threading.Thread(target=worker, daemon=True).start()

        while True:
            try:
                evt = log.get(timeout=90)
            except queue.Empty:
                yield f"data: {json.dumps({'step':'timeout','status':'fail'})}\n\n"
                return
            if evt is None:
                payload = {
                    "step": "done",
                    "status": "ok",
                    "detail": {
                        "mobile": result["mobile"],
                        "found":  result["mobile"] != "Not Found",
                    },
                }
                yield f"data: {json.dumps(payload)}\n\n"
                return
            yield f"data: {json.dumps(evt)}\n\n"

    return Response(generate(), mimetype="text/event-stream", headers={
        "Cache-Control": "no-cache",
        "X-Accel-Buffering": "no",
        "Connection": "keep-alive",
    })


# --------------------------------------------------------------------------
# dashboard
# --------------------------------------------------------------------------

HTML = r"""
<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>Vahan - Vehicle to Mobile</title>
<style>
  * { box-sizing: border-box; }
  body {
    margin: 0; padding: 28px;
    font: 14px/1.5 -apple-system, "Segoe UI", Roboto, sans-serif;
    background: #0e0f13; color: #e6e6e6;
    min-height: 100vh;
  }
  h1 { margin: 0 0 4px; font-size: 20px; font-weight: 600; letter-spacing: -0.02em; }
  .sub { color: #7a7f8a; font-size: 12px; margin-bottom: 24px; }
  .wrap { max-width: 820px; margin: 0 auto; }
  .card {
    background: #15171d; border: 1px solid #23262f; border-radius: 10px;
    padding: 18px; margin-bottom: 18px;
  }
  label { display: block; font-size: 11px; color: #7a7f8a;
          text-transform: uppercase; letter-spacing: 0.06em; margin-bottom: 6px; }
  input {
    width: 100%; padding: 10px 12px; font: inherit; font-family: ui-monospace, monospace;
    background: #0e0f13; color: #e6e6e6; border: 1px solid #2a2e38; border-radius: 6px;
    margin-bottom: 12px; outline: none; transition: border 0.15s;
  }
  input:focus { border-color: #4a6fe3; }
  .row { display: flex; gap: 12px; }
  .row > div { flex: 1; }
  button {
    padding: 10px 18px; font: inherit; font-weight: 500;
    background: #4a6fe3; color: #fff; border: 0; border-radius: 6px;
    cursor: pointer; transition: background 0.15s;
  }
  button:hover { background: #3d5ec9; }
  button:disabled { background: #2a2e38; color: #555; cursor: not-allowed; }
  #log { font-family: ui-monospace, monospace; font-size: 12px; line-height: 1.7;
         max-height: 400px; overflow-y: auto; }
  .entry { display: grid; grid-template-columns: 50px 160px 1fr; gap: 10px;
           padding: 6px 0; border-bottom: 1px solid #1c1f26; animation: fadein 0.25s; }
  .entry:last-child { border-bottom: 0; }
  @keyframes fadein { from { opacity: 0; transform: translateY(-3px); } to { opacity: 1; } }
  .t { color: #5a6070; }
  .step { color: #8fb4ff; }
  .detail { color: #c0c4cc; word-break: break-all; }
  .status-run  .step::before { content: "\25D0 "; color: #f5a623; }
  .status-ok   .step::before { content: "\2713 "; color: #4ade80; }
  .status-fail .step::before { content: "\2717 "; color: #f87171; }
  .status-info .step::before { content: "\00B7 "; color: #7a7f8a; }
  #result {
    margin-top: 18px; padding: 16px; border-radius: 8px;
    background: #0f1a10; border: 1px solid #1e3a22; display: none;
  }
  #result.show { display: block; animation: fadein 0.3s; }
  #result.fail { background: #1a0f0f; border-color: #3a1e1e; }
  .mob { font-size: 26px; font-weight: 600; letter-spacing: 0.02em;
         font-family: ui-monospace, monospace; color: #4ade80; }
  .mob.fail { color: #f87171; }
  .meta { color: #7a7f8a; font-size: 12px; margin-top: 6px; }
</style>
</head>
<body>
<div class="wrap">
  <h1>Vehicle &rarr; Mobile</h1>
  <div class="sub">public Vahan fitness flow &middot; Indian IP required</div>

  <div class="card">
    <div class="row">
      <div>
        <label>Vehicle number</label>
        <input id="v" placeholder="GJ14BM5799" autocomplete="off">
      </div>
      <div>
        <label>Chassis (full)</label>
        <input id="c" placeholder="ME4JC94CHTG382295" autocomplete="off">
      </div>
    </div>
    <button id="go">Lookup</button>
  </div>

  <div class="card">
    <label>Live trace</label>
    <div id="log">
      <div class="entry">
        <span class="t">&mdash;</span>
        <span class="step">idle</span>
        <span class="detail">waiting for input</span>
      </div>
    </div>
  </div>

  <div id="result"></div>
</div>

<script>
const $ = (id) => document.getElementById(id);
const logEl = $("log");
const resEl = $("result");
const btn   = $("go");

function addEntry(t, step, detail, status) {
  const div = document.createElement("div");
  div.className = "entry status-" + (status || "info");
  const detailStr = typeof detail === "string" ? detail : JSON.stringify(detail);
  div.innerHTML = `<span class="t">${t ?? "\\u2014"}</span>
                   <span class="step">${step}</span>
                   <span class="detail">${detailStr}</span>`;
  logEl.appendChild(div);
  logEl.scrollTop = logEl.scrollHeight;
}

function clearLog() { logEl.innerHTML = ""; }

btn.addEventListener("click", () => {
  const v = $("v").value.trim().toUpperCase();
  const c = $("c").value.trim().toUpperCase();
  if (!v || !c) return;

  clearLog();
  resEl.className = "";
  resEl.innerHTML = "";
  btn.disabled = true;
  addEntry("\u2014", "start", { vehicle: v, chassis: c }, "run");

  const params = new URLSearchParams(location.search);
  const key = params.get("api_key");
  let url = `/api/stream?vehicle=${encodeURIComponent(v)}&chassis=${encodeURIComponent(c)}`;
  if (key) url += `&api_key=${encodeURIComponent(key)}`;

  const es  = new EventSource(url);

  es.onmessage = (e) => {
    const d = JSON.parse(e.data);
    if (d.step === "done") {
      es.close();
      btn.disabled = false;
      const ok = d.detail.found;
      resEl.className = "show" + (ok ? "" : " fail");
      resEl.innerHTML = `
        <div class="mob ${ok ? "" : "fail"}">${d.detail.mobile}</div>
        <div class="meta">${ok ? "owner mobile" : "not found"} &middot; ${v}</div>`;
      return;
    }
    addEntry(d.t, d.step, d.detail, d.status);
    if (d.status === "fail") {
      es.close();
      btn.disabled = false;
    }
  };

  es.onerror = () => {
    es.close();
    btn.disabled = false;
    addEntry("\u2014", "stream", "connection closed", "fail");
  };
});

["v", "c"].forEach(id => {
  $(id).addEventListener("keydown", (e) => {
    if (e.key === "Enter") btn.click();
  });
});
</script>
</body>
</html>
"""


# --------------------------------------------------------------------------
# entrypoint
# --------------------------------------------------------------------------

if __name__ == "__main__":
    print(f"open http://{HOST}:{PORT}")
    app.run(host=HOST, port=PORT, threaded=True, debug=False)