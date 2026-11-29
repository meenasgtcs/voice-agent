"""
Order webhook for the Bite N Eat voice agent (Vapi-style tool calls).
Run:  pip install fastapi uvicorn httpx
      uvicorn server:app --port 8000
The server NEVER trusts prices from the AI: it recomputes the total from menu.json.
"""
import json, os, time, datetime as dt
from zoneinfo import ZoneInfo
from fastapi import FastAPI, Request, HTTPException
from fastapi.responses import HTMLResponse
import httpx

app = FastAPI()
MENU = {i["id"]: i for i in json.load(open(os.path.join(os.path.dirname(__file__), "menu.json")))["items"]}
TZ = ZoneInfo("Asia/Kuala_Lumpur")
OPEN, CLOSE = dt.time(10, 30), dt.time(22, 0)
LAST_PICKUP = dt.time(21, 45)
ADMIN_KEY = os.getenv("ADMIN_KEY", "change-me")
POS_URL = os.getenv("POS_URL")          # your POS's online-order endpoint (see send_to_pos)
POS_TOKEN = os.getenv("POS_TOKEN")
ORDERS = []  # newest first; shown on the demo dashboard
STATE = {"closed_today": False, "prep_minutes": 20, "sold_out": set()}


def now():
    return dt.datetime.now(TZ)


def send_to_pos(order: dict) -> bool:
    """ADAPT THIS to your POS. Always keep the local log as a safety net."""
    ORDERS.insert(0, order)
    with open("orders.jsonl", "a") as f:
        f.write(json.dumps(order, ensure_ascii=False) + "\n")
    if not POS_URL:
        return True  # log-only mode while testing
    try:
        r = httpx.post(POS_URL, json=order, timeout=8,
                       headers={"Authorization": f"Bearer {POS_TOKEN}"})
        return r.status_code < 300
    except Exception:
        return False


def submit_order(args: dict) -> str:
    n = now()
    if STATE["closed_today"] or not (OPEN <= n.time() < CLOSE):
        return "ERROR: restaurant is closed right now. Tell the caller our hours are 10:30 AM to 10 PM."
    lines, total = [], 0.0
    for it in args.get("items", []):
        m = MENU.get(it.get("id"))
        qty = int(it.get("quantity", 1))
        if not m or qty < 1 or qty > 20:
            return f"ERROR: unknown item or bad quantity: {it}. Re-check the menu."
        if (not m["available"]) or m["id"] in STATE["sold_out"]:
            return f"ERROR: {m['name']} is sold out. Offer an alternative."
        if m["available_from"] and n.strftime("%H:%M") < m["available_from"]:
            return f"ERROR: {m['name']} is only served after {m['available_from']}."
        total += m["price_rm"] * qty
        lines.append({"id": m["id"], "name": m["name"], "quantity": qty,
                      "unit_price": m["price_rm"], "note": it.get("note", "")})
    if not lines:
        return "ERROR: empty order."
    ready = n + dt.timedelta(minutes=STATE["prep_minutes"])
    pickup = args.get("pickup_time", "ASAP")
    order = {
        "id": f"VA-{int(time.time())}", "created": n.isoformat(), "type": "PICKUP",
        "customer": {"name": args.get("customer_name", ""), "phone": args.get("customer_phone", "")},
        "pickup_time": pickup if pickup != "ASAP" else ready.strftime("%H:%M"),
        "items": lines, "total_rm": round(total, 2), "payment": "PAY_AT_PICKUP",
        "notes": args.get("notes", ""), "source": "AI phone agent",
    }
    if not send_to_pos(order):
        return "ERROR: could not reach the kitchen system. Transfer the call to staff."
    return (f"OK. Order {order['id']} confirmed. Total RM {order['total_rm']:.2f}. "
            f"Pickup at {order['pickup_time']}. Payment at counter.")


def get_status(_: dict) -> str:
    n = now()
    return json.dumps({"time": n.strftime("%H:%M"), "closed_today": STATE["closed_today"],
                       "prep_minutes": STATE["prep_minutes"], "sold_out": sorted(STATE["sold_out"])})


TOOLS = {"submit_order": submit_order, "get_status": get_status}


@app.post("/vapi")
async def vapi(req: Request):
    body = await req.json()
    msg = body.get("message", {})
    if msg.get("type") != "tool-calls":
        return {}
    results = []
    for tc in msg.get("toolCallList", []):
        fn = tc["function"]
        args = fn["arguments"]
        args = json.loads(args) if isinstance(args, str) else args
        out = TOOLS[fn["name"]](args) if fn["name"] in TOOLS else "ERROR: unknown tool"
        results.append({"toolCallId": tc["id"], "result": out})
    return {"results": results}


# ---- staff controls (call from a bookmark, WhatsApp bot, or small admin page) ----
def check(key):
    if key != ADMIN_KEY:
        raise HTTPException(401)

@app.post("/admin/closed/{flag}")
def closed(flag: bool, key: str):
    check(key); STATE["closed_today"] = flag; return STATE["closed_today"]

@app.post("/admin/soldout/{item_id}/{flag}")
def soldout(item_id: str, flag: bool, key: str):
    check(key)
    (STATE["sold_out"].add if flag else STATE["sold_out"].discard)(item_id)
    return sorted(STATE["sold_out"])

@app.post("/admin/prep/{minutes}")
def prep(minutes: int, key: str):
    check(key); STATE["prep_minutes"] = minutes; return minutes


# ---------------- DEMO SCREENS ----------------
@app.get("/api/orders")
def api_orders(key: str):
    check(key); return ORDERS[:50]

@app.get("/api/state")
def api_state(key: str):
    check(key)
    return {"closed_today": STATE["closed_today"], "prep_minutes": STATE["prep_minutes"],
            "sold_out": sorted(STATE["sold_out"]),
            "items": [{"id": i["id"], "name": i["name"], "category": i["category"]} for i in MENU.values()]}

DASH = """<!doctype html><meta charset=utf-8><meta name=viewport content="width=device-width,initial-scale=1">
<title>Kitchen - Bite N Eat</title>
<style>body{font-family:system-ui;background:#111;color:#eee;margin:0;padding:16px}
h1{margin:0 0 12px}.o{background:#1e1e1e;border-left:6px solid #f5a623;border-radius:8px;padding:14px;margin:10px 0}
.o.new{border-color:#2ecc71;animation:p 1s 3}@keyframes p{50%{background:#244}}
.t{font-size:22px;font-weight:700}.m{color:#aaa;font-size:14px}li{font-size:18px;margin:2px 0}
.badge{background:#2ecc71;color:#000;padding:2px 8px;border-radius:12px;font-size:12px;font-weight:700}</style>
<h1>Incoming phone orders <span class=badge>AI voice agent</span></h1><div id=l>Waiting for orders...</div>
<script>
const k=new URLSearchParams(location.search).get('key');let seen=null;
function beep(){try{const c=new AudioContext(),o=c.createOscillator();o.connect(c.destination);o.frequency.value=880;o.start();setTimeout(()=>o.stop(),300)}catch(e){}}
async function poll(){try{const r=await fetch('/api/orders?key='+k);const d=await r.json();
const ids=d.map(x=>x.id);let isNew=seen!==null&&ids[0]&&!seen.includes(ids[0]);if(isNew)beep();
document.getElementById('l').innerHTML=d.length?d.map((o,i)=>`<div class="o ${isNew&&i==0?'new':''}"><div class=t>${o.customer.name} - Pickup ${o.pickup_time} - RM ${o.total_rm.toFixed(2)}</div>
<div class=m>${o.id} | ${o.customer.phone} | ${o.payment.replace(/_/g,' ')} | ${new Date(o.created).toLocaleTimeString()}</div>
<ul>${o.items.map(i=>`<li>${i.quantity} x ${i.name}${i.note?' <i>('+i.note+')</i>':''}</li>`).join('')}</ul>${o.notes?'<div class=m>Note: '+o.notes+'</div>':''}</div>`).join(''):'Waiting for orders...';
seen=ids}catch(e){}}
poll();setInterval(poll,3000);
</script>"""

STAFF = """<!doctype html><meta charset=utf-8><meta name=viewport content="width=device-width,initial-scale=1">
<title>Staff - Bite N Eat</title>
<style>body{font-family:system-ui;margin:0;padding:14px;background:#fafafa}h2{margin:18px 0 6px}
label{display:flex;justify-content:space-between;align-items:center;background:#fff;padding:10px;border:1px solid #ddd;border-radius:8px;margin:4px 0;font-size:16px}
.so{background:#ffe5e5}input[type=checkbox]{width:26px;height:26px}button,input[type=number]{font-size:16px;padding:8px}</style>
<h1>Staff controls</h1>
<label>Closed today <input type=checkbox id=cl></label>
<label>Prep time (minutes) <span><input type=number id=pm style="width:70px"> <button onclick=prep()>Save</button></span></label>
<div id=items></div>
<script>
const k=new URLSearchParams(location.search).get('key');
const post=u=>fetch(u+(u.includes('?')?'&':'?')+'key='+k,{method:'POST'});
async function prep(){await post('/admin/prep/'+document.getElementById('pm').value);alert('Saved')}
async function load(){const s=await (await fetch('/api/state?key='+k)).json();
cl.checked=s.closed_today;pm.value=s.prep_minutes;cl.onchange=()=>post('/admin/closed/'+cl.checked);
let cat='',h='';for(const i of s.items){if(i.category!==cat){cat=i.category;h+='<h2>'+cat+'</h2>'}
const so=s.sold_out.includes(i.id);h+=`<label class="${so?'so':''}">${i.name}<span>${so?'FINISHED ':''}<input type=checkbox ${so?'checked':''} onchange="post('/admin/soldout/${i.id}/'+this.checked).then(load)"></span></label>`}
items.innerHTML=h}
load();
</script>"""

@app.get("/dashboard", response_class=HTMLResponse)
def dashboard(key: str):
    check(key); return DASH

@app.get("/staff", response_class=HTMLResponse)
def staff(key: str):
    check(key); return STAFF
