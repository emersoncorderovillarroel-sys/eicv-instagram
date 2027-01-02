"""Reels EICV. Copia los reels del perfil para el sitio web y publica los reels aprobados.
El token solo se lee del entorno y nunca se imprime ni se guarda. Los datos viven en la rama reels-sitio
(carpeta DATOS), para no interferir con el registro de publicaciones diarias."""
import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse
from urllib.request import urlopen
from zoneinfo import ZoneInfo

from publicar import ErrorSeguro, Instagram

ROOT = Path(__file__).resolve().parent
CHILE = ZoneInfo('America/Santiago')
MAX = 6
LIMITE = 60 * 1024 * 1024
HORA, HORA_FIN = 9, 22  # horario de Chile en que se publica un reel aprobado


def leer(path, vacio):
    return json.loads(path.read_text(encoding='utf-8')) if path.exists() else vacio


def guardar(datos, mensaje):
    """Guarda en la rama reels-sitio. Sin cambios no crea commit."""
    def git(*a):
        return subprocess.run(['git', *a], cwd=datos, capture_output=True, text=True)
    git('add', '-A')
    if git('diff', '--cached', '--quiet').returncode == 0:
        return False
    if git('commit', '-m', mensaje).returncode or git('push', 'origin', 'HEAD:reels-sitio').returncode:
        raise ErrorSeguro('No se pudo guardar la rama reels-sitio. Se detiene el proceso.')
    return True


def escribir(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')


def titulo(caption):
    t = re.sub(r'#\S+', '', (caption or '').strip().split('\n')[0]).strip()
    return t if len(t) <= 90 else t[:87] + '…'


def bajar(url, destino, tipo):
    host = urlparse(url)
    if host.scheme != 'https' or not (host.hostname or '').endswith(('.cdninstagram.com', '.fbcdn.net')):
        raise ErrorSeguro('Meta entregó una dirección de archivo inesperada.')
    with urlopen(url, timeout=120) as r:
        if not r.headers.get('Content-Type', '').startswith(tipo):
            raise ErrorSeguro('El archivo de Instagram no tiene el formato esperado.')
        data = r.read(LIMITE + 1)
    if len(data) > LIMITE:
        raise ErrorSeguro('El video supera el tamaño admitido.')
    destino.write_bytes(data)


def sincronizar(api, datos, descargar=bajar):
    """Deja en reels.json los últimos reels, con el video y la portada copiados una sola vez."""
    r = api.solicitar('GET', f'{api.uid}/media', {'fields': 'id,caption,media_type,media_product_type,media_url,thumbnail_url,permalink,timestamp', 'limit': 50})
    items = []
    for m in r.get('data', []):
        if len(items) == MAX:
            break
        if m.get('media_type') != 'VIDEO' or not re.fullmatch(r'\d+', str(m.get('id', ''))) or not str(m.get('permalink', '')).startswith('https://www.instagram.com/'):
            continue
        v, p = datos / f"{m['id']}.mp4", datos / f"{m['id']}.jpg"
        if not (v.exists() and p.exists()):
            if not m.get('media_url') or not m.get('thumbnail_url'):
                continue  # Meta omite el archivo si el audio tiene derechos de autor
            try:
                descargar(m['media_url'], v, 'video/')
                descargar(m['thumbnail_url'], p, 'image/')
            except (OSError, ErrorSeguro):
                v.unlink(missing_ok=True); p.unlink(missing_ok=True)
                print('Un reel no se pudo copiar; se intentará en la próxima revisión.')
                continue
        items.append({'id': m['id'], 't': titulo(m.get('caption')), 'l': m['permalink'], 'd': m.get('timestamp')})
    vivos = {i['id'] for i in items}
    for f in list(datos.glob('*.mp4')) + list(datos.glob('*.jpg')):
        if f.stem not in vivos:
            f.unlink()
    escribir(datos / 'reels.json', {'items': items})
    print(f'Reels encontrados en el perfil: {len(items)}')
    return items


def pendiente(cal, estado, now):
    """Reel aprobado que corresponde publicar ahora: uno por día, entre las 9:00 y las 22:00 de Chile."""
    local = now.astimezone(CHILE)
    if not HORA <= local.hour < HORA_FIN:
        return None
    if any(datetime.fromisoformat(x['published_at']).astimezone(CHILE).date() == local.date() for x in estado['published']):
        return None
    hechos = {x['item'] for x in estado['published']}
    for r in cal:
        if r['item'] not in hechos and r.get('aprobado') is True and r['publish_date'] <= local.date().isoformat():
            return r
    return None


def atrasados(cal, estado, now):
    """Reels aprobados cuyo día ya terminó (o cerró su horario) y que siguen sin publicarse."""
    local = now.astimezone(CHILE)
    hoy, hechos = local.date().isoformat(), {x['item'] for x in estado['published']}
    return [r['item'] for r in cal if r.get('aprobado') is True and r['item'] not in hechos
            and (r['publish_date'] < hoy or (r['publish_date'] == hoy and local.hour >= HORA_FIN))]


def publicar(api, datos, cal, now, persistir=guardar, espera=time.sleep):
    estado = leer(datos / 'estado_reels.json', {'published': []})
    if estado.get('pending'):
        raise ErrorSeguro('Hay un reel sin confirmar. Revisar el perfil antes de continuar; se bloquea para evitar duplicados.')
    r = pendiente(cal, estado, now)
    if not r:
        return None
    base = os.environ['PUBLIC_BASE_URL'].rstrip('/')
    cid = api.solicitar('POST', f'{api.uid}/media', {'media_type': 'REELS', 'video_url': f"{base}/reels/{r['item']:02d}.mp4",
                        'caption': r['caption'], 'thumb_offset': r['portada_ms'], 'share_to_feed': 'true'})['id']
    for _ in range(40):
        s = api.solicitar('GET', cid, {'fields': 'status_code'}).get('status_code')
        if s == 'FINISHED':
            break
        if s in ('ERROR', 'EXPIRED', 'PUBLISHED'):
            raise ErrorSeguro('Meta no pudo procesar el reel: ' + s)
        espera(8)
    else:
        raise ErrorSeguro('Meta no terminó de procesar el reel. No se publicó; se intentará en la próxima revisión.')
    # Se registra ANTES de publicar: si algo falla después, no se repite el envío.
    estado['pending'] = {'item': r['item'], 'container_id': cid}
    escribir(datos / 'estado_reels.json', estado); persistir(datos, 'Registrar envío de reel')
    media = api.solicitar('POST', f'{api.uid}/media_publish', {'creation_id': cid})
    if not media.get('id'):
        raise ErrorSeguro('Meta no confirmó el reel. Revisar Instagram antes de reintentar.')
    del estado['pending']
    estado['published'].append({'item': r['item'], 'media_id': media['id'], 'published_at': now.isoformat()})
    escribir(datos / 'estado_reels.json', estado); persistir(datos, 'Confirmar reel publicado')
    print(f"Reel {r['item']} publicado.")
    return media['id']


def revisar_vencimiento(api, token, now):
    """Avisa con anticipación si el token va a vencer. Solo imprime la fecha."""
    try:
        d = api.solicitar('GET', 'debug_token', {'input_token': token}).get('data', {})
    except ErrorSeguro:
        print('Vencimiento del token: Meta no lo informó.')
        return None
    fechas = {'token': d.get('expires_at'), 'acceso a datos': d.get('data_access_expires_at')}
    for k, v in fechas.items():
        print(f'Vencimiento ({k}):', datetime.fromtimestamp(v, CHILE).date().isoformat() if v else 'sin vencimiento')
    dias = [(v - now.timestamp()) / 86400 for v in fechas.values() if v]
    return min(dias) if dias else None


def main():
    datos = Path(os.environ['DATOS'])
    api = Instagram(os.environ['IG_ACCESS_TOKEN'], os.environ['IG_USER_ID'], 'eicvconsultores',
                    os.getenv('IG_API_VERSION', 'v26.0'), os.getenv('IG_API_BASE', 'auto'))
    api.comprobar_cuenta()
    fallo = None
    cal = leer(ROOT / 'reels_calendario.json', [])
    evento = os.getenv('GITHUB_EVENT_NAME')
    if evento == 'schedule' or (evento == 'workflow_dispatch' and os.getenv('PUBLICAR') == 'true'):
        try:
            publicar(api, datos, cal, datetime.now(timezone.utc))
        except ErrorSeguro as e:
            fallo = e  # la copia para el sitio continúa aunque falle una publicación
    sincronizar(api, datos)
    guardar(datos, 'Actualizar reels para el sitio web')
    ahora = datetime.now(timezone.utc)
    dias = revisar_vencimiento(api, os.environ['IG_ACCESS_TOKEN'], ahora)
    # Un aviso al día (GitHub envía correo cuando una ejecución falla)
    if dias is not None and dias < 10 and ahora.astimezone(CHILE).hour == 9:
        raise ErrorSeguro(f'El token de Instagram vence en {max(0, int(dias))} días. Hay que generar uno nuevo y reemplazar el secreto IG_ACCESS_TOKEN.')
    if fallo:
        raise fallo
    # Un reel atrasado hace fallar la ejecución, para que GitHub avise por correo.
    tarde = atrasados(cal, leer(datos / 'estado_reels.json', {'published': []}), ahora)
    if tarde:
        raise ErrorSeguro(f'Reel aprobado sin publicar en su fecha: {tarde}. Ejecutar el flujo Reels EICV con la opción publicar.')


if __name__ == '__main__':
    try:
        main()
    except ErrorSeguro as error:
        print(str(error), file=sys.stderr); sys.exit(1)
    except Exception as error:
        print('Error inesperado: ' + type(error).__name__, file=sys.stderr); sys.exit(1)
