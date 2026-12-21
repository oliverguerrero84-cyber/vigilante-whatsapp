# Vigilante WhatsApp

Revisa cada 2 minutos las pláticas de WhatsApp del Pack de Repostería en GoHighLevel. Cuando GHL atrasa sus flujos,
el vigilante:

- manda la **bienvenida** al lead nuevo que no la recibió;
- manda los **datos de pago** que el bot prometió y no salieron;
- **avisa al equipo** si un cliente lleva 5 minutos sin respuesta.

Corre en GitHub Actions (`.github/workflows/vigilante.yml`) con corridas de casi 6 horas, porque el cron de GitHub
no es confiable. El repo es público para no gastar minutos de Actions.

## Datos y privacidad

- La llave de GHL y la subcuenta van en los secretos del repo: `GHL_API_KEY` y `GHL_LOCATION_ID`.
- `config.json` trae los textos con `{{custom_values.*}}`. Los datos bancarios se leen de GHL al momento y nunca se
  guardan aquí ni salen en el registro.
- El registro y `estado/estado.json` solo tienen huellas (sha256) de contactos y mensajes. No hay nombres, teléfonos
  ni textos de clientes.

## Cambiar textos

`config.json` se genera con `exportar_vigilante.py` en el repo privado `lo-hice-yo`. No lo edites a mano.

## Probar

En la pestaña **Actions**, elige «Vigilante WhatsApp», luego **Run workflow** y el modo `simulacion`. Hace una sola
revisión y dice qué haría, sin mandar nada.
