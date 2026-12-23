"""Promo de Navidad del Pack de Repostería: un mensaje por persona al día, uno por uno, con freno (22 dic 2026).

A quién: contactos con la etiqueta `promo-navidad-lista` (ya tenían los datos de pago y no compraron).
Cómo: vigilante.py llama a `paso()` en cada vuelta (2 min). Cada envío espera entre 5 y 8 minutos, al azar.
Antes de cada envío se vuelve a leer a la persona: si ya pagó, mandó comprobante, dijo que no o está platicando en este
momento, no se le escribe. El segundo día tampoco a quien no le llegó el mensaje del primero (quizá nos bloqueó).
Freno: si los últimos 3 no se entregaron, se detiene y avisa al equipo. Para seguir: `detenida` a false en estado/promo.json.
Aquí no hay nombres ni teléfonos: el estado y el registro llevan solo huellas.
"""
import datetime
import json
import random
import time
from pathlib import Path

import requests

AQUI = Path(__file__).resolve().parent
CFG = json.loads((AQUI / "promo.json").read_text(encoding="utf-8"))
ESTADO = AQUI / "estado" / "promo.json"
MX = datetime.timezone(datetime.timedelta(hours=-6))
MARCA_PRECIO = f"*{CFG['precio']}*"
ENTREGADO = ("delivered", "read")


def leer():
    e = json.loads(ESTADO.read_text(encoding="utf-8")) if ESTADO.exists() else {}
    for k, v in (("dias", {}), ("siguiente", 0), ("detenida", False), ("valor_puesto", []), ("avisado_fin", []),
                 ("cerrada", False)):
        e.setdefault(k, v)
    return e


def guardar(e):
    ESTADO.parent.mkdir(exist_ok=True)
    ESTADO.write_text(json.dumps(e, indent=0) + "\n", encoding="utf-8")


def personas(v, etiqueta):
    """Contactos con la etiqueta, del más nuevo al más viejo."""
    todos, pagina = [], 1
    while True:
        r = requests.post(f"{v.B}/contacts/search", headers=v.H7, timeout=30, json={
            "locationId": v.LOC, "page": pagina, "pageLimit": 100,
            "filters": [{"field": "tags", "operator": "contains", "value": [etiqueta]}]})
        r.raise_for_status()
        lote = r.json().get("contacts", [])
        todos += lote
        if len(lote) < 100:
            break
        pagina += 1
    todos = [c for c in todos if etiqueta in (c.get("tags") or [])]
    return sorted(todos, key=lambda c: c.get("dateAdded") or "", reverse=True)


def etiquetas(v, cid):
    r = requests.get(f"{v.B}/contacts/{cid}", headers=v.H7, timeout=30)
    r.raise_for_status()
    c = r.json()["contact"]
    return set(c.get("tags") or []), bool(c.get("dnd"))


def mensajes(v, cid):
    """Del más nuevo al más viejo, sin las actividades."""
    ms = []
    for c in v.get(f"{v.B}/conversations/search", locationId=v.LOC, contactId=cid)["conversations"]:
        ms += v.get(f"{v.B}/conversations/{c['id']}/messages", limit=50)["messages"]["messages"]
    ms = [m for m in ms if not str(m.get("messageType", "")).startswith("TYPE_ACTIVITY")]
    return sorted(ms, key=lambda m: m["dateAdded"], reverse=True)


def el_de(ms, marca):
    """El mensaje de la promo de ese día, si ya salió."""
    return next((m for m in ms if m.get("direction") == "outbound" and marca in (m.get("body") or "")
                 and MARCA_PRECIO in (m.get("body") or "")), None)


def avisar(v, texto):
    for a in v.AVISAR_A:
        v.log(f"  aviso al equipo: {v.sms(a, texto)}")


def poner_valor(v, e):
    """Las ventas de la promo valen $39 en el pipeline (PR05 y PR09 ponen $59)."""
    for c in personas(v, CFG["etiqueta_precio"]):
        h = v.huella(c["id"])
        if "pack-entregado" not in (c.get("tags") or []) or h in e["valor_puesto"]:
            continue
        ops = requests.get(f"{v.B}/opportunities/search", headers=v.H7, timeout=30, params={
            "location_id": v.LOC, "contact_id": c["id"], "pipeline_id": v.CFG["pipeline"]}).json().get("opportunities", [])
        listo = [requests.put(f"{v.B}/opportunities/{o['id']}", headers=v.H7, timeout=30,
                              json={"monetaryValue": CFG["valor"]}).status_code for o in ops]
        v.log(f"PROMO venta {h[:8]}: valor de la oportunidad {listo}")
        if listo and all(s < 300 for s in listo):
            e["valor_puesto"].append(h)


def cerrar(v, e):
    """Al pasar el último día, quien no compró regresa al precio normal."""
    for c in personas(v, CFG["etiqueta_precio"]):
        if "pack-entregado" not in (c.get("tags") or []):
            requests.delete(f"{v.B}/contacts/{c['id']}/tags", headers=v.H7, timeout=30,
                            json={"tags": [CFG["etiqueta_precio"]]})
    e["cerrada"] = True
    v.log("PROMO: terminada; quien no compró regresa al precio normal")


def frenar(v, e, por_huella, marca):
    """True si los últimos N envíos del día no se entregaron."""
    n = CFG["no_entregados_seguidos_para_frenar"]
    ultimos = [h for h, r in e["dias"].get(e["hoy"], {}).items() if r == "enviado"][-n:]
    if len(ultimos) < n:
        return False
    for h in ultimos:
        m = el_de(mensajes(v, por_huella[h]), marca) if h in por_huella else None
        if m is None or (m.get("status") or "") in ENTREGADO:
            return False
    e["detenida"] = True
    v.log(f"PROMO DETENIDA: {n} seguidos sin entregarse")
    avisar(v, f"🛑 Detuve la promo de {CFG['precio']}: los últimos {n} mensajes no se entregaron. Revisen que el WhatsApp del "
              "negocio esté conectado y sin avisos. No se manda nada más hasta que la reactivemos.")
    return True


def paso(v):
    if not CFG["activa"]:
        return
    e = leer()
    ahora = datetime.datetime.now(MX)
    e["hoy"] = hoy = ahora.strftime("%Y-%m-%d")
    if hoy > max(CFG["dias"]):
        if not e["cerrada"]:
            if v.ENVIAR:
                poner_valor(v, e)
                cerrar(v, e)
                guardar(e)
        return
    dia = CFG["dias"].get(hoy)
    if v.ENVIAR:
        poner_valor(v, e)
        guardar(e)
    if not dia or e["detenida"] or not dia["desde"] <= ahora.strftime("%H:%M") < dia["hasta"]:
        return
    falta = e["siguiente"] - time.time()
    if falta > 100:
        return
    if falta > 0 and v.ENVIAR:
        time.sleep(falta)
    hechos = e["dias"].setdefault(hoy, {})
    lista = personas(v, CFG["etiqueta_lista"])
    if frenar(v, e, {v.huella(c["id"]): c["id"] for c in lista}, dia["marca"]):
        guardar(e)
        return
    anteriores = [d["marca"] for k, d in sorted(CFG["dias"].items()) if k < hoy]
    pendientes = 0
    for c in lista:
        cid, h = c["id"], v.huella(c["id"])
        if h in hechos:
            continue
        tags, dnd = etiquetas(v, cid)
        if dnd or tags & set(CFG["saltar_etiquetas"]):
            hechos[h] = "saltado"
            continue
        ms = mensajes(v, cid)
        if el_de(ms, dia["marca"]):       # candado: ya salió aunque no se haya guardado el estado
            hechos[h] = "enviado"
            continue
        previos = [m for m in (el_de(ms, x) for x in anteriores) if m]
        if any((m.get("status") or "") not in ENTREGADO for m in previos):
            hechos[h] = "no le llegó el anterior"
            continue
        if ms and (datetime.datetime.now(datetime.timezone.utc) - v.fecha(ms[0])).total_seconds() < 30 * 60:
            pendientes += 1               # está platicando ahorita: se le escribe más tarde
            continue
        texto = random.choice(dia["textos"])
        v.log(f"PROMO {h[:8]}: van {sum(r == 'enviado' for r in hechos.values()) + 1} de {len(lista)}")
        if not v.ENVIAR:
            return
        r = requests.post(f"{v.B}/contacts/{cid}/tags", headers=v.H7, timeout=30, json={"tags": [CFG["etiqueta_precio"]]})
        if r.status_code >= 300:
            v.log(f"  no se pudo poner el precio ({r.status_code}); se intenta en la siguiente vuelta")
            return
        for p in CFG["sacar_de_flujos"]:  # que no le lleguen recordatorios con el precio normal
            requests.delete(f"{v.B}/contacts/{cid}/workflow/{v.id_workflow(p + ' ')}", headers=v.H7, timeout=30)
        codigo = v.sms(cid, texto)
        v.log(f"  enviado: {codigo}")
        hechos[h] = "enviado" if codigo < 300 else f"error {codigo}"
        e["siguiente"] = time.time() + random.uniform(*CFG["minutos_entre_envios"]) * 60
        guardar(e)
        return
    if v.ENVIAR:
        if not pendientes and hoy not in e["avisado_fin"]:
            n = sum(r == "enviado" for r in hechos.values())
            v.log(f"PROMO: terminó la lista de hoy, {n} enviados")
            avisar(v, f"✅ Terminó la promo de {CFG['precio']} de hoy: {n} mensajes enviados, uno por uno.")
            e["avisado_fin"].append(hoy)
        guardar(e)
