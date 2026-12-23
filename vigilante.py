"""Vigilante de WhatsApp del Pack de Repostería (Sazón de Origen · GoHighLevel).

Por qué existe: desde el 20 dic 2026 GHL atrasa sus flujos entre 20 y 90 minutos en las horas pico, mientras el bot
de IA contesta al instante. Los leads se quedaban sin bienvenida o sin los datos de pago. En cada revisión (cada 2 min):

  1. Lead nuevo sin bienvenida a los 2 min de su primer mensaje (aunque el bot ya le haya contestado): se le manda por
     API la bienvenida de PR01 (galletas, o roles si su mensaje dice «rol»), se le saca de PR01 para que la atrasada no
     le llegue doble y se le mete a PR28 (solo recordatorios). Los del Maestro Yunduh no se tocan.
  2. Datos de pago atrasados: el bot dijo «Te compartimos los datos 👇» hace 2 min o más y PR02 no los ha mandado. Se
     mandan por API (OXXO, transferencia o los dos, igual que PR02), se le saca de PR02, se etiqueta
     datos-pago-enviados y su oportunidad pasa de «Info» a «Datos de pago».
  3. Plática sin respuesta 5 min o más: aviso por WhatsApp al equipo (una sola vez por mensaje).

Este repo es público para que GitHub Actions no cobre minutos. Por eso:
  - La llave y la subcuenta vienen de los secretos GHL_API_KEY y GHL_LOCATION_ID.
  - Los datos bancarios se leen de los custom values de GHL al momento; en config.json solo hay {{custom_values.*}}.
  - El registro nunca lleva nombres, teléfonos ni mensajes: cada contacto aparece como una huella de 8 caracteres.
  - estado/estado.json guarda solo huellas (sha256) de lo ya atendido, para no repetir entre corridas.

Uso:
    python vigilante.py            # simula: dice qué haría, no manda nada
    python vigilante.py --enviar   # actúa
"""
import datetime
import hashlib
import json
import os
import re
import sys
import time
from pathlib import Path

import requests

import promo

AQUI = Path(__file__).resolve().parent
CFG = json.loads((AQUI / "config.json").read_text(encoding="utf-8"))
ESTADO = AQUI / "estado" / "estado.json"

LOC = os.environ["GHL_LOCATION_ID"]
B = "https://services.leadconnectorhq.com"
H = {"Authorization": f"Bearer {os.environ['GHL_API_KEY']}", "Version": "2021-04-15", "Accept": "application/json"}
H7 = dict(H, Version="2021-07-28")

ENVIAR = "--enviar" in sys.argv
MIN_BIENVENIDA = 2   # minutos desde su primer mensaje sin bienvenida
MIN_DATOS = 2        # minutos desde que el bot prometió los datos de pago
MIN_AVISO = 5        # minutos sin respuesta antes de avisar al equipo
VENTANA_MIN = 120    # solo pláticas con movimiento en las últimas 2 horas
AVISAR_A = CFG["avisar_a"]
NO_TOCAR = set(CFG["no_tocar_etiquetas"])


def huella(x):
    return hashlib.sha256(str(x).encode()).hexdigest()[:16]


def log(texto):
    print(f"{datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(hours=6):%Y-%m-%d %H:%M:%S} {texto}",
          flush=True)


def get(url, **params):
    for intento in range(3):
        r = requests.get(url, headers=H, params=params, timeout=30)
        if r.status_code == 429 or r.status_code >= 500:
            time.sleep(3 * (intento + 1))
            continue
        r.raise_for_status()
        return r.json()
    r.raise_for_status()


def sms(contact_id, texto, adjunto=None):
    body = {"type": "SMS", "contactId": contact_id, "message": texto}
    if adjunto:
        body["attachments"] = [adjunto]
    return requests.post(f"{B}/conversations/messages", headers=H, json=body, timeout=30).status_code


def fecha(m):
    return datetime.datetime.fromisoformat(m["dateAdded"].replace("Z", "+00:00"))


def valores(cache={}):
    if not cache:
        cache.update({x["name"]: x["value"] for x in
                      requests.get(f"{B}/locations/{LOC}/customValues", headers=H7, timeout=30).json()["customValues"]})
    return cache


def sin_espacios(t):
    return re.sub(r"[\s-]", "", t or "")


def tiene_bienvenida(salientes):
    """Candado (21 dic 2026): cualquier mensaje que haya mandado un flujo de GHL cuenta como bienvenida, diga lo que
    diga. Así, si cambian los textos de PR01 en GHL y nadie actualiza config.json, el vigilante no manda una segunda
    bienvenida a cada prospecto. Las respuestas del bot de IA llegan con source «api» y no cuentan."""
    return any(m.get("source") == "workflow" for m in salientes) or any(
        marca in (m.get("body") or "") for m in salientes for marca in CFG["marcas_bienvenida"])


def datos_ya_enviados(salientes):
    """Candado (21 dic 2026): si en lo que salió aparece la CLABE o el número de tarjeta (de los custom values), ya se
    mandaron, aunque PR02 tenga otros textos. Los números nunca se escriben en el registro."""
    cuentas = [sin_espacios(valores().get(k)) for k in ("pago_transferencia_clabe", "pago_deposito_cuenta")]
    cuentas = [c for c in cuentas if len(c) >= 10]
    return any(c in sin_espacios(m.get("body")) for m in salientes for c in cuentas) or any(
        marca in (m.get("body") or "") for m in salientes for marca in CFG["marcas_datos"])


def llenar(textos, precio=None):
    """Pone los custom values de GHL en los textos. El resultado nunca se escribe en el registro."""
    v = dict(valores(), **({"pack_precio": precio} if precio else {}))
    salida = []
    for t in textos:
        t = re.sub(r"\{\{\s*custom_values\.(\w+)\s*\}\}", lambda m: v[m.group(1)], t)
        assert "{{" not in t, "quedó un custom value sin llenar"
        salida.append(t)
    return salida


def id_workflow(prefijo, cache={}):
    if prefijo not in cache:
        wfs = requests.get(f"{B}/workflows/", headers=H7, params={"locationId": LOC}, timeout=30).json()["workflows"]
        cache[prefijo] = next(w["id"] for w in wfs if w["name"].startswith(prefijo))
    return cache[prefijo]


def dar_bienvenida(cid, primero, ref):
    partes = CFG["bienvenida_roles"] if "rol" in primero.lower() else CFG["bienvenida_galletas"]
    textos = llenar([p[0] for p in partes])
    pr01, pr28 = id_workflow(CFG["pr01_prefijo"]), id_workflow(CFG["pr28_prefijo"])
    log(f"  {ref} sacar de PR01: {requests.delete(f'{B}/contacts/{cid}/workflow/{pr01}', headers=H7, timeout=30).status_code}")
    for i, (texto, (_, adjunto)) in enumerate(zip(textos, partes)):
        log(f"  {ref} parte {i + 1}: {sms(cid, texto, adjunto)}")
        time.sleep(7 if adjunto and adjunto.endswith(".mp4") else 4)
    log(f"  {ref} meter a PR28: {requests.post(f'{B}/contacts/{cid}/workflow/{pr28}', headers=H7, json={}, timeout=30).status_code}")


def revisar_datos(cid, ms, estado, ahora, ref, precio=None):
    """Si el bot prometió los datos de pago y no han salido en MIN_DATOS minutos, los manda."""
    for i, m in enumerate(ms):   # ms va del más nuevo al más viejo
        if m.get("direction") == "outbound" and any(f in (m.get("body") or "") for f in CFG["frases_datos"]):
            break
    else:
        return
    if huella(m["id"]) in estado["datos"] or (ahora - fecha(m)).total_seconds() / 60 < MIN_DATOS:
        return
    if (ahora - fecha(m)).total_seconds() / 60 > VENTANA_MIN:
        return   # promesa vieja en una plática que revivió (por ejemplo, con la promo): no se manda nada
    # Lo que salió después de la frase, o hasta 1 min antes (por si GHL registra los datos unos segundos antes).
    despues = [x for x in ms if x.get("direction") == "outbound" and (fecha(x) - fecha(m)).total_seconds() > -60]
    if datos_ya_enviados(despues):
        return
    pedido = next((x.get("body") or "" for x in ms[i + 1:] if x.get("direction") == "inbound"), "")
    pedido = pedido.split("\n\n📢")[0].lower()
    if any(p in pedido for p in CFG["palabras_oxxo"]):
        metodo, textos = "oxxo", CFG["pago_oxxo"]
    elif any(p in pedido for p in CFG["palabras_transferencia"]):
        metodo, textos = "transferencia", CFG["pago_transferencia"]
    else:
        metodo, textos = "los dos", CFG["pago_los_dos"]
    log(f"DATOS DE PAGO {ref}: el bot los prometió hace {(ahora - fecha(m)).total_seconds() / 60:.0f} min "
        f"y no han salido; van {metodo}")
    if not ENVIAR:
        return
    textos = llenar(textos, precio)
    pr02 = id_workflow(CFG["pr02_prefijo"])
    log(f"  {ref} sacar de PR02: {requests.delete(f'{B}/contacts/{cid}/workflow/{pr02}', headers=H7, timeout=30).status_code}")
    for n, t in enumerate(textos):
        log(f"  {ref} mensaje {n + 1}: {sms(cid, t)}")
        time.sleep(3)
    estado["datos"].append(huella(m["id"]))
    r = requests.post(f"{B}/contacts/{cid}/tags", headers=H7, json={"tags": ["datos-pago-enviados"]}, timeout=30)
    log(f"  {ref} etiqueta datos-pago-enviados: {r.status_code}")
    opps = requests.get(f"{B}/opportunities/search", headers=H7, timeout=30, params={
        "location_id": LOC, "contact_id": cid, "pipeline_id": CFG["pipeline"]}).json().get("opportunities", [])
    for o in opps:
        if o.get("pipelineStageId") == CFG["etapa_info"]:
            r = requests.put(f"{B}/opportunities/{o['id']}", headers=H7,
                             json={"pipelineStageId": CFG["etapa_pago"]}, timeout=30)
            log(f"  {ref} mover a Datos de pago: {r.status_code}")


def revisar(c, estado, ahora):
    cid = c["contactId"]
    ref = huella(cid)[:8]
    ms = get(f"{B}/conversations/{c['id']}/messages", limit=30)["messages"]["messages"]
    ms = [m for m in ms if not str(m.get("messageType", "")).startswith("TYPE_ACTIVITY")]
    if not ms:
        return
    salientes = [m for m in ms if m.get("direction") == "outbound"]
    primero = ms[-1].get("body") or ""
    es_yunduh = "lead-yunduh" in (c.get("tags") or []) or any(p in primero.lower() for p in CFG["palabras_yunduh"])
    desde_primero = (ahora - fecha(ms[-1])).total_seconds() / 60
    ya_bienvenida = tiene_bienvenida(salientes)

    # Lead nuevo (toda su plática cabe en la ventana y empezó él) sin bienvenida, aunque el bot ya le haya contestado:
    # cuando GHL se atrasa, el bot responde a su 2.º mensaje y PR01 llega una hora después.
    if (not ya_bienvenida and not es_yunduh and len(ms) < 30 and ms[-1].get("direction") == "inbound"
            and desde_primero <= VENTANA_MIN):
        if desde_primero >= MIN_BIENVENIDA and huella(cid) not in estado["bienvenidas"]:
            log(f"BIENVENIDA {ref}: escribió hace {desde_primero:.0f} min y no le ha llegado "
                f"({len(salientes)} respuestas del bot)")
            if ENVIAR:
                dar_bienvenida(cid, primero, ref)
                estado["bienvenidas"].append(huella(cid))
        return

    precio = promo.CFG["precio"] if promo.CFG["etiqueta_precio"] in (c.get("tags") or []) else None
    revisar_datos(cid, ms, estado, ahora, ref, precio)

    ultimo = ms[0]
    if ultimo.get("direction") != "inbound":
        return
    minutos = (ahora - fecha(ultimo)).total_seconds() / 60
    if minutos < MIN_AVISO or huella(ultimo["id"]) in estado["avisados"]:
        return
    nombre = c.get("fullName") or c.get("contactName") or c.get("phone") or "Un cliente"
    texto_cliente = (ultimo.get("body") or "").split("\n\n📢")[0].strip() or "[mandó una foto, audio o archivo]"
    aviso = (f"⚠️ *{nombre}* lleva {minutos:.0f} min sin respuesta en WhatsApp.\n"
             f"Escribió: «{texto_cliente[:200]}»\n"
             + ("Es del Maestro Yunduh y no le salió la bienvenida." if es_yunduh and not salientes else
                "Contéstenle desde el celular o desde GHL."))
    log(f"AVISO {ref}: {minutos:.0f} min sin respuesta")
    if ENVIAR:
        for a in AVISAR_A:
            log(f"  aviso al equipo: {sms(a, aviso)}")
        estado["avisados"].append(huella(ultimo["id"]))


def main():
    estado = json.loads(ESTADO.read_text(encoding="utf-8")) if ESTADO.exists() else {}
    for k in ("avisados", "bienvenidas", "datos"):
        estado.setdefault(k, [])
    ahora = datetime.datetime.now(datetime.timezone.utc)
    convs = get(f"{B}/conversations/search", locationId=LOC, limit=100, sort="desc",
                sortBy="last_message_date")["conversations"]
    errores = 0
    for c in convs:
        if c.get("contactId") in AVISAR_A or NO_TOCAR & set(c.get("tags") or []):
            continue
        if (ahora.timestamp() * 1000 - (c.get("lastMessageDate") or 0)) > VENTANA_MIN * 60000:
            break   # vienen ordenadas: de aquí para abajo son más viejas
        try:
            revisar(c, estado, ahora)
        except Exception as e:   # una plática con problema no frena a las demás; sin detalles (pueden traer ids)
            errores += 1
            codigo = getattr(getattr(e, "response", None), "status_code", "")
            log(f"ERROR en una plática: {type(e).__name__} {codigo}")
    for k in ("avisados", "bienvenidas", "datos"):
        estado[k] = estado[k][-500:]
    if ENVIAR:
        ESTADO.parent.mkdir(exist_ok=True)
        ESTADO.write_text(json.dumps(estado, indent=0) + "\n", encoding="utf-8")
    log(f"revisión hecha ({'real' if ENVIAR else 'simulación'}){f', {errores} con error' if errores else ''}")


if __name__ == "__main__":
    try:
        main()
    except Exception as e:   # que una falla de red no tumbe el bucle
        codigo = getattr(getattr(e, "response", None), "status_code", "")
        log(f"ERROR general: {type(e).__name__} {codigo}")
    try:   # aparte: una falla de la promo no toca la vigilancia
        promo.paso(sys.modules[__name__])
    except Exception as e:
        codigo = getattr(getattr(e, "response", None), "status_code", "")
        log(f"ERROR en la promo: {type(e).__name__} {codigo}")
