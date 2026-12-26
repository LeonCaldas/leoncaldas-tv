#!/usr/bin/env python3
"""
Renova o token wmsAuthSign dos canais portugueses (CNN Portugal, TVI,
TVI Internacional) da LeonCaldas TV.

Mecanismo (verificado em 2026-12-12, sem navegador):
  GET https://services.iol.pt/matrix?userId devolve um token novo em
  texto puro (base64), válido por 1440 min = 24h, o mesmo para os três
  canais. Os wrappers estáveis streams/{cnn-portugal,tvi,
  tvi-internacional}.m3u8 apontam para os chunks.m3u8 da iol.pt com
  ?wmsAuthSign=<token>; site e playlist Kodi leem esses endereços
  fixos no GitHub, que nunca mudam.

Comportamento:
  - Busca o token (2 tentativas). Vazio/erro/formato inesperado =
    exit 1 sem tocar nos arquivos.
  - Monta as 3 URLs novas e valida cada chunks.m3u8 (#EXTM3U +
    segmentos) ANTES de escrever; se alguma falhar, exit 1 e nada é
    escrito (wrapper antigo, ainda válido, fica como está).
  - Escreve os 3 wrappers preservando o resto do arquivo (só troca o
    valor de wmsAuthSign=).
  - NÃO publica nada: quem publica é o workflow
    .github/workflows/renovar.yml (GitHub Actions a cada 3h, junto da
    renovação Multicanais; migração aprovada por Léo em 2026-12-26).
    RENOVAR_STREAMS_DIR sobrescreve a pasta streams/ (testes locais).

Uso: python3 renovar_tvi.py   (exit 0 = renovado e validado)
"""
import os
import re
import sys
import time
import urllib.request
from pathlib import Path

BASE = Path(__file__).resolve().parent
REPO = BASE.parents[1]
STREAMS_DIR = Path(os.environ.get("RENOVAR_STREAMS_DIR", REPO / "streams"))

TOKEN_URL = "https://services.iol.pt/matrix?userId"
CANAIS = ["cnn-portugal", "tvi", "tvi-internacional"]
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")
TOKEN_RE = re.compile(r"^[A-Za-z0-9+/=]{40,}$")
WMS_RE = re.compile(r"wmsAuthSign=[^&\s]+")


def http_get(url, timeout=25):
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.status, r.read()


def buscar_token():
    erros = []
    for tentativa in (1, 2):
        try:
            _, body = http_get(TOKEN_URL)
            token = body.decode("utf-8", "replace").strip()
            if TOKEN_RE.match(token):
                return token
            erros.append(f"t{tentativa}: token em formato inesperado ({token[:40]!r})")
        except Exception as e:
            erros.append(f"t{tentativa}: {type(e).__name__}: {e}")
        if tentativa == 1:
            time.sleep(3)
    raise RuntimeError("; ".join(erros))


def validar_playlist(url):
    """True se a URL devolve uma media playlist HLS com segmentos."""
    status, body = http_get(url)
    linhas = [l.strip() for l in body.decode("utf-8", "replace").splitlines() if l.strip()]
    return (status == 200 and linhas and linhas[0] == "#EXTM3U"
            and any(not l.startswith("#") for l in linhas))


def main():
    try:
        token = buscar_token()
    except Exception as e:
        print(f"FALHA ao buscar token: {e}", file=sys.stderr)
        return 1

    novos = {}
    for slug in CANAIS:
        caminho = STREAMS_DIR / f"{slug}.m3u8"
        if not caminho.exists():
            print(f"FALHA: wrapper não existe: {caminho}", file=sys.stderr)
            return 1
        texto = caminho.read_text(encoding="utf-8")
        if not WMS_RE.search(texto):
            print(f"FALHA: {slug}.m3u8 sem wmsAuthSign=", file=sys.stderr)
            return 1
        novo_texto = WMS_RE.sub(f"wmsAuthSign={token}", texto)
        url = next(l.strip() for l in novo_texto.splitlines()
                   if l.strip().startswith("http"))
        try:
            ok = validar_playlist(url)
        except Exception as e:
            print(f"FALHA: {slug} não validou: {type(e).__name__}: {e}",
                  file=sys.stderr)
            return 1
        if not ok:
            print(f"FALHA: {slug} playlist inválida com o token novo",
                  file=sys.stderr)
            return 1
        novos[caminho] = novo_texto
        print(f"OK {slug}: token novo validado")

    for caminho, novo_texto in novos.items():
        tmp = caminho.with_suffix(".m3u8.tmp")
        tmp.write_text(novo_texto, encoding="utf-8")
        os.replace(tmp, caminho)
    print(f"Resumo: {len(novos)} wrappers renovados em {STREAMS_DIR}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
