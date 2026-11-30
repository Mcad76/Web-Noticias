#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Tu Vecina Cotilla — Supervisor diario con autorreparación.

Comprueba que la actualización del día se ha ejecutado, que hay noticias y todas
tienen imagen local, que news-data.js coincide con el histórico, que existe la
página estática de cada noticia y responde por HTTP, que el workflow sigue
versionando `noticias/` y que no han vuelto los huecos de publicidad.

Si encuentra un problema intenta arreglarlo solo:
  * Sin actualización del día -> ejecuta actualizar_noticias.py.
  * Imágenes ausentes -> busca la og:image (o Bing) y las descarga.
  * JS/páginas/sitemap desincronizados -> los regenera desde el histórico.
  * index.html/sitemap.xml/robots.txt borrados -> los restaura desde git.

Escribe datos/supervision.json con lo detectado y lo reparado para MCad Hub.
Sale con código 1 si, tras reparar, sigue habiendo algún problema.
"""

import json
import subprocess
import sys
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

import actualizar_noticias as gen

BASE = Path(__file__).resolve().parent
ARCHIVOS_BASE = ('index.html', 'sitemap.xml', 'robots.txt')


def estado_enlace(url):
    """Devuelve None si responde, o un texto con el error."""
    for intento in range(2):
        try:
            req = urllib.request.Request(
                url, method='HEAD', headers={'User-Agent': 'TVC-Supervisor/1.0'})
            with urllib.request.urlopen(req, timeout=12) as resp:
                if 200 <= resp.status < 400:
                    return None
                return f'HTTP {resp.status}'
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return 'HTTP 404'
            if intento == 1:
                return f'HTTP {e.code}'
        except Exception as e:
            if intento == 1:
                return str(e)[:80]
    return None


def comprobar_enlaces(noticias):
    urls = sorted({gen.url_para(n) for n in noticias})
    if not urls:
        return [], 0
    fallos = []
    with ThreadPoolExecutor(max_workers=8) as pool:
        for url, error in zip(urls, pool.map(estado_enlace, urls)):
            if error:
                fallos.append(f'{url}: {error}')
    return fallos, len(urls)


def analizar(comprobar_urls=True):
    """Devuelve el estado actual: errores, avisos, métricas y datos para reparar."""
    errores = []
    avisos = []
    historico = BASE / 'datos' / 'historico.json'
    resultado = {
        'datos': None, 'noticias': [], 'actualizado': '', 'errores': errores,
        'avisos': avisos, 'sin_imagen': [], 'imagenes_faltan': [],
        'malas_imagenes': [], 'salidas_incorrectas': False, 'faltan_paginas': [],
        'faltan_base': [], 'paginas': [], 'fallos_enlaces': [], 'total_enlaces': 0,
    }

    if not historico.exists():
        errores.append('no existe datos/historico.json')
        return resultado

    datos = json.loads(historico.read_text(encoding='utf-8'))
    noticias = datos.get('noticias', [])
    actualizado = datos.get('actualizado', '')
    hoy = datetime.now(timezone.utc).date().isoformat()
    resultado.update(datos=datos, noticias=noticias, actualizado=actualizado)

    if not actualizado.startswith(hoy):
        errores.append(f'la última actualización es {actualizado!r}, no de hoy ({hoy})')
    if len(noticias) < 100:
        errores.append(f'solo hay {len(noticias)} noticias')

    for n in noticias:
        img = n.get('image', '')
        ident = n.get('id', '?')
        if not img:
            resultado['sin_imagen'].append(ident)
            resultado['malas_imagenes'].append(ident)
            continue
        ruta = BASE / img if not Path(img).is_absolute() else Path(img)
        if not ruta.exists():
            resultado['imagenes_faltan'].append(f'{ident}: {img}')
            resultado['malas_imagenes'].append(ident)

    if resultado['sin_imagen']:
        errores.append(f'{len(resultado["sin_imagen"])} noticias sin imagen')
    if resultado['imagenes_faltan']:
        errores.append(
            f'{len(resultado["imagenes_faltan"])} imágenes ausentes: '
            f'{resultado["imagenes_faltan"][:3]}')

    js = BASE / 'js' / 'news-data.js'
    if not js.exists():
        errores.append('falta js/news-data.js')
        resultado['salidas_incorrectas'] = True
    else:
        texto = js.read_text(encoding='utf-8')
        if texto.count('  A("') != len(noticias):
            errores.append('news-data.js no coincide con el histórico')
            resultado['salidas_incorrectas'] = True

    paginas = list((BASE / 'noticias').glob('*.html'))
    resultado['paginas'] = paginas
    if len(paginas) != len(noticias):
        avisos.append(f'{len(paginas)} páginas estáticas para {len(noticias)} noticias')
        resultado['salidas_incorrectas'] = True
    for n in noticias:
        nombre = gen.slug_para(n) + '.html'
        if not (BASE / 'noticias' / nombre).exists():
            resultado['faltan_paginas'].append(nombre)
            errores.append(f'falta la página local de {n.get("id", "?")}: {nombre}')
            resultado['salidas_incorrectas'] = True
            break

    if comprobar_urls:
        fallos, total = comprobar_enlaces(noticias)
        resultado['fallos_enlaces'] = fallos
        resultado['total_enlaces'] = total
        if fallos:
            errores.append(f'{len(fallos)} de {total} enlaces fallan: {fallos[:3]}')

    for archivo in ARCHIVOS_BASE:
        ruta = BASE / archivo
        if not ruta.exists() or ruta.stat().st_size < 40:
            errores.append(f'{archivo} ausente o vacío')
            if archivo == 'index.html':
                resultado['faltan_base'].append(archivo)
            else:
                resultado['salidas_incorrectas'] = True

    index = BASE / 'index.html'
    if index.exists() and 'PON AQUÍ TU PUBLICIDAD' in index.read_text(encoding='utf-8'):
        errores.append('han vuelto los huecos de publicidad en index.html')
        resultado['faltan_base'].append('index.html')

    workflow = BASE / '.github' / 'workflows' / 'actualizar-noticias.yml'
    if not workflow.exists() or 'noticias/' not in workflow.read_text(encoding='utf-8'):
        errores.append('el workflow no versiona noticias/ (riesgo de 404)')

    return resultado


def necesita_actualizacion(estado):
    hoy = datetime.now(timezone.utc).date().isoformat()
    return (estado['datos'] is None
            or not estado['actualizado'].startswith(hoy)
            or len(estado['noticias']) < 100)


def ejecutar_actualizacion():
    """Lanza el generador completo. Devuelve (hecho, error)."""
    try:
        proc = subprocess.run(
            [sys.executable, str(BASE / 'actualizar_noticias.py')],
            cwd=BASE, text=True, capture_output=True, timeout=25 * 60)
        salida = ' | '.join(
            linea.strip() for linea in (proc.stdout + '\n' + proc.stderr).splitlines()
            if linea.strip())[-400:]
        if proc.returncode != 0:
            return None, f'la actualización falló: {salida or "sin salida"}'
        return 'actualización completa ejecutada', None
    except Exception as e:
        return None, f'no se pudo ejecutar la actualización: {str(e)[:200]}'


def regenerar_salidas(datos):
    """Reescribe JS, páginas, sitemap y robots desde el histórico."""
    if datos is None:
        return
    gen.generar_js(datos)
    gen.generar_paginas(datos)
    gen.generar_sitemap(datos)


def reparar_imagenes(estado):
    """Descarga de nuevo las fotos ausentes desde og:image o Bing."""
    if not estado['malas_imagenes']:
        return None, None
    cambiadas = 0
    for n in estado['noticias']:
        img = n.get('image', '')
        ruta = BASE / img if img and not Path(img).is_absolute() else Path(img) if img else None
        if img and ruta and ruta.exists():
            continue
        url = ''
        enlace = n.get('link', '')
        if enlace.startswith('http'):
            try:
                url = gen.og_image(enlace) or ''
            except Exception:
                url = ''
        if not url:
            try:
                url = gen.imagen_respaldo(n.get('titulo', '')) or ''
            except Exception:
                url = ''
        if url:
            try:
                nueva = gen.descargar_imagen(url, n['id'])
            except Exception:
                nueva = ''
            if nueva:
                n['image'] = nueva
                cambiadas += 1
    if not cambiadas:
        return None, 'no se pudieron recuperar las imágenes ausentes'
    gen.guardar_historico(estado['datos'])
    regenerar_salidas(estado['datos'])
    return f'{cambiadas} imágenes recuperadas', None


def restaurar_archivos_base(nombres):
    """Recupera del commit anterior los archivos estáticos que faltan."""
    arreglados = []
    for nombre in nombres:
        try:
            proc = subprocess.run(
                ['git', 'checkout', 'HEAD', '--', nombre],
                cwd=BASE, text=True, capture_output=True, timeout=60)
            if proc.returncode == 0 and (BASE / nombre).exists():
                arreglados.append(nombre)
        except Exception:
            pass
    return arreglados


def guardar_informe(informe):
    """Escribe datos/supervision.json para que MCad Hub pueda mostrarlo."""
    ruta = BASE / 'datos' / 'supervision.json'
    ruta.parent.mkdir(parents=True, exist_ok=True)
    ruta.write_text(json.dumps(informe, ensure_ascii=False, indent=2) + '\n',
                    encoding='utf-8')


def main():
    reparaciones = []
    fallos_reparacion = []
    solo_revisar = '--solo-revisar' in sys.argv

    estado = analizar(comprobar_urls=False)

    if not solo_revisar:
        if necesita_actualizacion(estado):
            hecho, error = ejecutar_actualizacion()
            if hecho:
                reparaciones.append(hecho)
            if error:
                fallos_reparacion.append(error)
            estado = analizar(comprobar_urls=False)

        if estado['malas_imagenes']:
            hecho, error = reparar_imagenes(estado)
            if hecho:
                reparaciones.append(hecho)
            if error:
                fallos_reparacion.append(error)
            estado = analizar(comprobar_urls=False)

        if estado['salidas_incorrectas'] and estado['datos'] is not None:
            try:
                regenerar_salidas(estado['datos'])
                reparaciones.append('js/news-data.js, páginas y sitemap regenerados')
            except Exception as e:
                fallos_reparacion.append(f'error al regenerar salidas: {str(e)[:200]}')
            estado = analizar(comprobar_urls=False)

        if estado['faltan_base']:
            arreglados = restaurar_archivos_base(estado['faltan_base'])
            if arreglados:
                reparaciones.append('archivos restaurados: ' + ', '.join(arreglados))
                estado = analizar(comprobar_urls=False)

    estado = analizar(comprobar_urls=True)
    errores = estado['errores'] + fallos_reparacion
    informe = {
        'revisado': datetime.now(timezone.utc).isoformat(),
        'resultado': 'error' if errores else 'ok',
        'reparado': bool(reparaciones) and not errores,
        'portal': 'Tu Vecina Cotilla',
        'actualizado': estado['actualizado'],
        'actualizacion_hoy': estado['actualizado'].startswith(
            datetime.now(timezone.utc).date().isoformat()),
        'noticias': len(estado['noticias']),
        'con_imagen': sum(1 for n in estado['noticias'] if n.get('image')),
        'sin_imagen': len(estado['sin_imagen']),
        'imagenes_ausentes': len(estado['imagenes_faltan']),
        'paginas': len(estado['paginas']),
        'enlaces': {
            'total': estado['total_enlaces'],
            'fallidos': len(estado['fallos_enlaces']),
            'ejemplos': estado['fallos_enlaces'][:5],
        },
        'reparaciones': reparaciones,
        'fallos_reparacion': fallos_reparacion,
        'errores': errores,
        'avisos': estado['avisos'],
    }
    guardar_informe(informe)

    print('=== SUPERVISOR TU VECINA COTILLA ===')
    print(f'Fecha UTC: {informe["revisado"]}')
    print(f'Actualizado: {informe["actualizado"]}')
    print(f'Noticias: {informe["noticias"]}')
    print(f'Con imagen: {informe["con_imagen"]}')
    print(f'Páginas estáticas: {informe["paginas"]}')
    print(f'Enlaces comprobados: {informe["enlaces"]["total"]} '
          f'({informe["enlaces"]["fallidos"]} fallidos)')
    for aviso in informe['avisos']:
        print('AVISO:', aviso)
    for arreglo in reparaciones:
        print('REPARADO:', arreglo)
    for error in fallos_reparacion:
        print('FALLO AL REPARAR:', error)
    if errores:
        print('RESULTADO: FALLIDO')
        for error in errores:
            print('  -', error)
        return 1
    print('RESULTADO: CORRECTO')
    return 0


if __name__ == '__main__':
    sys.exit(main())
