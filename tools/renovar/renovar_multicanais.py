#!/usr/bin/env python3
"""
Renova os wrappers HLS dos canais vindos do Multicanais (e.ebtv2.lat).

Mecanismo (descoberto e testado em 2026-12-13, sem navegador):
  1. A página https://multicanaishd.bayern/canal/<slug-fonte> embute um
     iframe https://e.ebtv2.lat/<slug-ebtv>. O slug do ebtv é o slug fonte
     com hífen trocado por underscore (pt-sportv1 -> pt_sportv1,
     24h-chaves -> 24h_chaves; sem hífen, é idêntico).
  2. GET https://e.ebtv2.lat/<slug-ebtv> devolve o HTML do player (hls.js)
     com, embutido no JS:  const src = "https://<host>.lat/stream/<hash>/error.txt";
     Não exige referer, cookie nem User-Agent específico (testado sem UA,
     com UA de curl/Python e com/sem referer do Multicanais).
     O <hash> muda a cada GET da página do player, mas o hash antigo
     continua respondendo por pelo menos alguns minutos (validade longa
     ainda não medida; renovar periodicamente, ex.: junto do EPG 3/3h).
  3. Esse src é uma MEDIA playlist HLS (não master): Content-Type
     application/vnd.apple.mpegurl apesar do nome error.txt, CORS *,
     4-5 segmentos. Segmentos .ts em /assets/<hash>.ts no mesmo host,
     ou .png#key=<hash> em lb02.*.lat (Max/UFC etc.) — que na verdade são
     MPEG-TS disfarçado (sync 0x47, h264+aac), Content-Type image/png,
     CORS *. hls.js (site) lê os dois formatos; o ffmpeg/Kodi rejeita o
     .png#key (allowed_segment_extensions), então canal .png pode não
     tocar no Kodi pelo player padrão.
  4. O wrapper streams/<nosso-slug>.m3u8 é uma master playlist de uma
     variante apontando para o src atual, no mesmo padrão dos wrappers
     cnn-portugal/tvi/tvi-internacional já publicados.

Comportamento:
  - Valida a playlist (#EXTM3U + segmentos) e faz um Range de 188 bytes
    no último segmento (confere 200/206 e o sync byte TS / ftyp).
    BANDWIDTH do wrapper é estimado pelo tamanho do segmento / EXTINF.
  - O servidor derruba conexões com frequência (RemoteDisconnected):
    cada canal tem até 4 tentativas com backoff. Se o slug derivado
    falhar, tenta descobrir o slug real pelo iframe da página do
    Multicanais (auto-cura se eles renomearem o embed).
  - Status por canal: OK (playlist+segmento fresco), DEGRADADO (playlist
    ok mas segmento falhou ou está congelado — Last-Modified do último
    segmento com mais de 30 min, ex.: Max 1-3/SBT RJ parados há dias em
    2026-12-13, Disney+/Prime Video 2 com segmento 404; wrapper escrito
    mesmo assim, porque o src é um endpoint ao vivo do canal e volta
    sozinho quando a fonte volta),
    FALHA (sem playlist válida — wrapper antigo mantido, nada escrito).
  - Grava estado em multicanais-estado.json ao lado deste script
    (src/hash/horário/status por canal) para acompanhar a validade.
  - NÃO publica nada: só escreve os .m3u8 em streams/ na raiz do repo
    (RENOVAR_STREAMS_DIR/RENOVAR_ESTADO sobrescrevem os destinos).
    Quem publica é o workflow .github/workflows/renovar.yml, que roda
    este script e o renovar_tvi.py a cada 3h no GitHub Actions
    (migração aprovada por Léo em 2026-12-26, igual ao EPG permanente).

Uso:
  python3 renovar_multicanais.py              # todos os 44
  python3 renovar_multicanais.py --only espn3,max1
  python3 renovar_multicanais.py --workers 4 --tentativas 5
Saída: tabela por canal + resumo. Exit 0 = todos OK; 2 = algum
DEGRADADO/FALHA; 1 = erro de uso/ambiente.
"""
import argparse
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path

BASE = Path(__file__).resolve().parent
REPO = BASE.parents[1]
STREAMS_DIR = Path(os.environ.get("RENOVAR_STREAMS_DIR", REPO / "streams"))
ESTADO = Path(os.environ.get("RENOVAR_ESTADO", BASE / "multicanais-estado.json"))

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")

# slug fonte (multicanaishd.bayern/canal/<slug>) -> nosso slug (streams/<slug>.m3u8)
CANAIS = {
    "espn3": "espn-3",
    "24h-chaves": "chaves-24h",
    "24h-naruto": "naruto-24h",
    "24h-odeiachris": "todo-mundo-odeia-o-cris-24h",
    "premiere": "premiere-1",
    "hbomundi": "hbo-mundi",
    "primevideo": "prime-video-1",
    "primevideo2": "prime-video-2",
    "pt-abola": "a-bola",
    "pt-benficatv": "benfica-tv",
    "pt-canal11": "canal-11",
    "pt-eleven1": "eleven-1",
    "pt-eleven2": "eleven-2",
    "pt-eleven3": "eleven-3",
    "pt-sportv1": "sport-tv-1",
    "pt-sportv2": "sport-tv-2",
    "pt-sportv3": "sport-tv-3",
    "pt-sportv4": "sport-tv-4",
    "pt-sportv5": "sport-tv-5",
    "pt-sportv6": "sport-tv-6",
    "pt-sportv7": "sport-tv-7",
    "globoam": "globo-am",
    "globoce": "globo-ce",
    "globodf": "globo-df",
    "globoes": "globo-es",
    "globogo": "globo-go",
    "globomg": "globo-mg",
    "globopb": "globo-pb",
    "globope": "globo-pe",
    "globors": "globo-rs",
    "globosp": "globo-sp",
    "recordgo": "record-go",
    "recordmg": "record-mg",
    "recordrj": "record-rj",
    "recordsp": "record-sp",
    "sbtrj": "sbt-rj",
    "sbtsp": "sbt-sp",
    "bandrj": "band-rj",
    "bandsp": "band-sp",
    "disneyplus1": "disney-plus-1",
    "max1": "max-1",
    "max2": "max-2",
    "max3": "max-3",
    "ufcfightpass": "ufc-fight-pass",
}
assert len(CANAIS) == 44, len(CANAIS)
assert len(set(CANAIS.values())) == 44

SRC_RE = re.compile(r'const src = "([^"]+)"')
IFRAME_RE = re.compile(r'<iframe[^>]+src="https://e\.ebtv2\.lat/([^"]+)"')


def http_get(url, headers=None, timeout=25):
    req = urllib.request.Request(url, headers={"User-Agent": UA, **(headers or {})})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.status, {k.lower(): v for k, v in r.headers.items()}, r.read()


def descobrir_slug_ebtv(slug_fonte):
    """Fallback: lê a página do Multicanais e extrai o slug do iframe ebtv."""
    _, _, body = http_get(f"https://multicanaishd.bayern/canal/{slug_fonte}")
    m = IFRAME_RE.search(body.decode("utf-8", "replace"))
    return m.group(1).strip("/") if m else None


def parse_playlist(texto, base_url):
    """Retorna (segmentos [(dur,url)], eh_master). Levanta ValueError se inválida."""
    linhas = [l.strip() for l in texto.splitlines() if l.strip()]
    if not linhas or linhas[0] != "#EXTM3U":
        raise ValueError("playlist sem #EXTM3U")
    segmentos, dur = [], None
    eh_master = any(l.startswith("#EXT-X-STREAM-INF") for l in linhas)
    for l in linhas:
        if l.startswith("#EXTINF:"):
            try:
                dur = float(l.split(":", 1)[1].split(",")[0])
            except ValueError:
                dur = None
        elif not l.startswith("#"):
            segmentos.append((dur, urllib.parse.urljoin(base_url, l)))
            dur = None
    if not segmentos:
        raise ValueError("playlist sem segmentos/variantes")
    return segmentos, eh_master


def checar_segmento(seg_url):
    """Range de 188 bytes: (ok, detalhe, tamanho_total_ou_None, idade_min_ou_None)."""
    url = seg_url.split("#")[0]  # fragmento #key= não vai ao servidor
    try:
        status, headers, body = http_get(url, {"Range": "bytes=0-187"}, timeout=20)
    except urllib.error.HTTPError as e:
        return False, f"segmento HTTP {e.code}", None, None
    except Exception as e:  # RemoteDisconnected, timeout etc.
        return False, f"segmento {type(e).__name__}: {e}", None, None
    if status not in (200, 206) or not body:
        return False, f"segmento HTTP {status} vazio", None, None
    total = None
    cr = headers.get("content-range", "")
    m = re.search(r"/(\d+)\s*$", cr)
    if m:
        total = int(m.group(1))
    elif status == 200 and headers.get("content-length", "").isdigit():
        total = int(headers["content-length"])
    if body[0] == 0x47:
        tipo = "TS"
    elif len(body) > 8 and body[4:8] == b"ftyp":
        tipo = "fMP4"
    else:
        return False, f"segmento magic desconhecido {body[:8]!r}", total, None
    ext = urllib.parse.urlparse(url).path.rsplit(".", 1)[-1].lower()
    idade_min = None
    lm = headers.get("last-modified")
    if lm:
        try:
            idade_min = (datetime.now(timezone.utc)
                         - parsedate_to_datetime(lm)).total_seconds() / 60
        except Exception:
            pass
    return True, f"{tipo}/.{ext}", total, idade_min


def processar(slug_fonte, nosso_slug, tentativas):
    slug_ebtv = slug_fonte.replace("-", "_")
    erros = []
    for tentativa in range(1, tentativas + 1):
        if tentativa == 3:
            # slug derivado pode estar errado/renomeado: confirma no Multicanais
            try:
                descoberto = descobrir_slug_ebtv(slug_fonte)
                if descoberto and descoberto != slug_ebtv:
                    slug_ebtv = descoberto
                    erros.append(f"slug ebtv descoberto: {slug_ebtv}")
            except Exception as e:
                erros.append(f"descoberta: {type(e).__name__}: {e}")
        try:
            _, _, body = http_get(f"https://e.ebtv2.lat/{slug_ebtv}",
                                  {"Referer": f"https://multicanaishd.bayern/canal/{slug_fonte}"})
            m = SRC_RE.search(body.decode("utf-8", "replace"))
            if not m:
                raise ValueError("const src não encontrado no player")
            src = m.group(1)
            _, pl_headers, pl_body = http_get(src)
            segmentos, eh_master = parse_playlist(pl_body.decode("utf-8", "replace"), src)
        except Exception as e:
            erros.append(f"t{tentativa}: {type(e).__name__}: {e}")
            if tentativa < tentativas:
                time.sleep(1.5 * tentativa)
            continue

        # playlist válida: checa o último segmento (o mais fresco)
        dur, seg_url = segmentos[-1]
        seg_ok, seg_detalhe, seg_total, seg_idade = checar_segmento(seg_url)
        if not seg_ok:  # uma segunda chance: pode ser só conexão derrubada
            time.sleep(1.0)
            seg_ok, seg_detalhe, seg_total, seg_idade = checar_segmento(seg_url)
        congelado = seg_ok and seg_idade is not None and seg_idade > 30
        if congelado:
            seg_detalhe += f" CONGELADO há {seg_idade / 60:.1f}h"

        bandwidth = 2_500_000
        if seg_total and dur:
            bandwidth = max(300_000, int(seg_total * 8 / dur))

        wrapper = (f"#EXTM3U\n#EXT-X-VERSION:3\n"
                   f"#EXT-X-STREAM-INF:BANDWIDTH={bandwidth}\n{src}\n")
        destino = STREAMS_DIR / f"{nosso_slug}.m3u8"
        tmp = destino.with_suffix(".m3u8.tmp")
        tmp.write_text(wrapper, encoding="utf-8")
        os.replace(tmp, destino)

        return {
            "fonte": slug_fonte, "nosso": nosso_slug, "slug_ebtv": slug_ebtv,
            "status": "OK" if seg_ok and not congelado else "DEGRADADO",
            "src": src, "bandwidth": bandwidth, "master": eh_master,
            "segmentos": len(segmentos), "segmento": seg_detalhe,
            "segmento_idade_min": round(seg_idade, 1) if seg_idade is not None else None,
            "cors_playlist": pl_headers.get("access-control-allow-origin"),
            "tentativas": tentativa, "erros": erros,
            "quando": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        }
    return {
        "fonte": slug_fonte, "nosso": nosso_slug, "slug_ebtv": slug_ebtv,
        "status": "FALHA", "src": None, "erros": erros,
        "quando": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[1])
    ap.add_argument("--only", help="slugs fonte separados por vírgula (ex.: espn3,max1)")
    ap.add_argument("--workers", type=int, default=6)
    ap.add_argument("--tentativas", type=int, default=4)
    args = ap.parse_args()

    canais = CANAIS
    if args.only:
        pedidos = [s.strip() for s in args.only.split(",") if s.strip()]
        desconhecidos = [s for s in pedidos if s not in CANAIS]
        if desconhecidos:
            print(f"slug(s) desconhecido(s): {desconhecidos}", file=sys.stderr)
            return 1
        canais = {s: CANAIS[s] for s in pedidos}

    STREAMS_DIR.mkdir(parents=True, exist_ok=True)
    resultados = {}
    with ThreadPoolExecutor(max_workers=args.workers) as ex:
        futuros = {ex.submit(processar, f, n, args.tentativas): f
                   for f, n in canais.items()}
        for fut in as_completed(futuros):
            r = fut.result()
            resultados[r["fonte"]] = r

    # estado acumulado (preserva canais fora de um --only)
    estado = {}
    if ESTADO.exists():
        try:
            estado = json.loads(ESTADO.read_text(encoding="utf-8"))
        except Exception:
            estado = {}
    estado.update(resultados)
    ESTADO.write_text(json.dumps(estado, ensure_ascii=False, indent=1), encoding="utf-8")

    ordem = [f for f in CANAIS if f in resultados]
    contagem = {"OK": 0, "DEGRADADO": 0, "FALHA": 0}
    for f in ordem:
        r = resultados[f]
        contagem[r["status"]] += 1
        if r["status"] == "FALHA":
            print(f"FALHA     {f:18s} -> {r['nosso']:32s} {'; '.join(r['erros'])}")
        else:
            print(f"{r['status']:9s} {f:18s} -> {r['nosso']:32s} "
                  f"bw={r['bandwidth']} seg={r['segmento']} "
                  f"tent={r['tentativas']} src={r['src']}")
            if r["status"] == "DEGRADADO":
                print(f"          motivo: {r['segmento']}")
    print(f"\nResumo: {contagem['OK']} OK, {contagem['DEGRADADO']} DEGRADADO, "
          f"{contagem['FALHA']} FALHA de {len(ordem)} canais. "
          f"Wrappers em {STREAMS_DIR}")
    return 0 if contagem["DEGRADADO"] == 0 and contagem["FALHA"] == 0 else 2


if __name__ == "__main__":
    sys.exit(main())
