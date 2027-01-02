#!/usr/bin/env python3
"""Extract now/next EPG for the LeonCaldas TV On-Line grid.

Sources (all fetched server-side; none of them allow browser CORS):
  br2   epgshare BR2 (meuguia.tv rip) - most Brazilian channels
  br1   epgshare BR1 (Claro rip)      - Adult Swim, Premiere 5
  pw    epg.pw BR XMLTV               - Premiere 2/3/4 (by display-name)
  ba    Broadcast Atlas               - CNN Brasil, Euronews PT, DW, AJ, Sky
  pluto mjh PlutoTV BR EPG            - the 9 Pluto channels
  tvmap TV Map public JSON API        - PlayTV (epgshare/epg.pw only carry a
                                        "Canal substituído por TV WA"
                                        placeholder for it; verified
                                        2026-12-12 against TV Plus listing:
                                        Game Over 19:00, Ponto Kpop 19:30,
                                        Play News 20:30 BRT)

Writes epg.json (compact; window EPG_HOURS, default 10h) and epg.b64.txt
(base64 copy published on a Blogger page as fallback; the theme reads
epg.json from GitHub raw first and falls back to that page).

Runs standalone in GitHub Actions (repo LeonCaldas/leoncaldas-tv) every 6h
with EPG_HOURS=36, EPG_OUT_DIR=<repo root> and EPG_MIN_CHANNELS as a guard
so a degraded extraction never overwrites a good guide.
"""
import base64
import gzip
import io
import json
import os
import re
import sys
import time
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
UA = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36"}

SOURCES = {
    "br2": "https://epgshare01.online/epgshare01/epg_ripper_BR2.xml.gz",
    "br1": "https://epgshare01.online/epgshare01/epg_ripper_BR1.xml.gz",
    "pw": "https://epg.pw/xmltv/epg_BR.xml.gz",
    "pwjp": "https://epg.pw/xmltv/epg_JP.xml.gz",
    "ba": "https://broadcastatlas.com/guide.xml",
    # Added 2026-12-12 (Léo: "Coloca EPG em todos que não tem")
    "pluto": "https://i.mjh.nz/PlutoTV/br.xml.gz",
    "plutoar": "https://i.mjh.nz/PlutoTV/ar.xml.gz",
    "plutous": "https://i.mjh.nz/PlutoTV/us.xml.gz",
    "pt1": "https://epgshare01.online/epgshare01/epg_ripper_PT1.xml.gz",
    "uk1": "https://epgshare01.online/epgshare01/epg_ripper_UK1.xml.gz",
    "fr1": "https://epgshare01.online/epgshare01/epg_ripper_FR1.xml.gz",
    "dearbr": "https://dearbulut.github.io/iptv/epg/br.xml.gz",
    "dearar": "https://dearbulut.github.io/iptv/epg/ar.xml.gz",
    "dearfr": "https://dearbulut.github.io/iptv/epg/fr.xml.gz",
    "limaclaro": "https://raw.githubusercontent.com/limaalef/BrazilTVEPG/main/claro.xml",
    "samsungus": "https://i.mjh.nz/SamsungTVPlus/us.xml.gz",
    "samsunggb": "https://i.mjh.nz/SamsungTVPlus/gb.xml.gz",
    "samsunges": "https://i.mjh.nz/SamsungTVPlus/es.xml.gz",
    "samsungfr": "https://i.mjh.nz/SamsungTVPlus/fr.xml.gz",
    "vivo": "https://epg.monster/epg.php?source=.br.vivo",
}

# blog slug -> (source, channel id; for "pw" the display-name)
MAP = {
    "dog-tv": ("vivo", "Dog.TV.br.vivo"),  # 2026-12-18 Léo; vivo grid confere Saimo
    "record-news": ("br2", "Record.News.br"),
    "record": ("br2", "Record.TV.br"),
    "sbt": ("br2", "SBT.br"),
    "globo": ("br2", "Globo.br"),
    "cnn-brasil": ("br1", "São.Paulo/SP..CNN.Brasil.br"),  # ba dropped it; br1 verified 2026-12-12
    "globo-news": ("br2", "Globo.News.br"),
    "tv-brasil": ("br2", "TV.Brasil.br"),
    "tv-cultura": ("br2", "TV.Cultura.br"),
    "tv-aparecida": ("br2", "TV.Aparecida.(aberta).br"),
    "cartoon-network": ("br2", "Cartoon.Network.br"),
    "tooncast": ("br2", "Tooncast.br"),
    "gloob": ("br2", "Gloob.br"),
    "adult-swim": ("br1", "Adult.Swim.HD.br"),
    "jp-news": ("br1", "Jovem.Pan.News.br"),
    "rede-brasil": ("br1", "Rede.Brasil.HD.br"),
    "rbtv": ("br1", "Rede.Brasil.HD.br"),
    "rede-vida": ("br2", "Rede.Vida.br"),
    "espn": ("br2", "ESPN.br"),
    "espn-2": ("br2", "ESPN.2.br"),
    "espn-3": ("br2", "ESPN.3.br"),
    "espn-4": ("br2", "ESPN.4.br"),
    "espn-5": ("br2", "ESPN.5.br"),
    "espn-6": ("br1", "ESPN.6.br"),
    "band-sports": ("br2", "Band.Sports.br"),
    "combate": ("br2", "Combate.br"),
    "euronews": ("dearfr", "EuronewsPortuguese.fr"),  # ba dropped PT; dearfr detailed (2026-12-12)
    "dw-news": ("ba", "DW.de@English"),
    "al-jazeera": ("ba", "AlJazeera.qa@English"),
    "sky-news": ("ba", "SkyNews.ie@SD"),
    "hbo": ("br2", "HBO.br"),
    "hbo2": ("br2", "HBO.2.br"),
    "hbo-plus": ("br2", "HBO.Plus.br"),
    "hbo-signature": ("br2", "HBO.Signature.br"),
    "hbo-family": ("br2", "HBO.Family.br"),
    "telecine-premium": ("br2", "Telecine.Premium.br"),
    "telecine-pipoca": ("br2", "Telecine.Pipoca.br"),
    "telecine-action": ("br2", "Telecine.Action.br"),
    "telecine-cult": ("br2", "Telecine.Cult.br"),
    "telecine-fun": ("br2", "Telecine.Fun.br"),
    "telecine-touch": ("br2", "Telecine.Touch.br"),
    "premiere": ("br2", "Premiere.Clubes.br"),
    "premiere-2": ("pw", "São Paulo/SP  Premiere 2"),
    "premiere-3": ("pw", "São Paulo/SP  PREMIERE HD 3 ³"),
    "premiere-4": ("pw", "São Paulo/SP  Premiere 4"),
    "premiere-5": ("br1", "São.Paulo/SP..Premiere.5.br"),
    "sportv": ("br2", "SporTV.br"),
    "sportv-2": ("br2", "SporTV.2.br"),
    "sportv-3": ("br2", "SporTV.3.br"),
    "abc-news": ("ba", "ABCNewsLive.us@SD"),
    "nbc-news": ("ba", "NBCNewsNOW.us@SD"),
    "cnn-originals": ("ba", "CNNOriginals.us@SD"),
    "rtve-24h": ("ba", "24Horas.es@SD"),
    "cbc-news": ("ba", "CBCNewsNetwork.ca@SD"),
    "kbs-world": ("ba", "KBSWorld.kr@SD"),
    "band": ("br2", "Band.br"),
    "redetv": ("br2", "Rede.TV.br"),
    "tvgazeta": ("br2", "TV.Gazeta.br"),
    "bandnews": ("br2", "Band.News.br"),
    "woohoo": ("br2", "Woohoo.br"),
    "discoverykids": ("br2", "Discovery.Kids.br"),
    "animalplanet": ("br2", "Animal.Planet.br"),
    "discoverychannel": ("br2", "Discovery.Channel.br"),
    "discoveryscience": ("br2", "Discovery.Science.br"),
    "discoveryturbo": ("br2", "Discovery.Turbo.br"),
    "discoveryworld": ("br2", "Discovery.World.br"),
    "arte1": ("br2", "Arte.1.br"),
    "bis": ("br2", "Bis.br"),
    "futura": ("br2", "Futura.br"),
    "gnt": ("br2", "GNT.br"),
    "lifetime": ("br2", "Lifetime.br"),
    "multishow": ("br2", "Multishow.br"),
    "tlc": ("br2", "TLC.br"),
    "amc": ("br2", "AMC.br"),
    "axn": ("br2", "AXN.br"),
    "canal-brasil": ("br2", "Canal.Brasil.br"),
    "cinemax": ("br2", "Cinemax.br"),
    "megapix": ("br2", "Megapix.br"),
    "space": ("br2", "SPACE.br"),
    "studiouniversal": ("br2", "Studio.Universal.br"),
    "tnt": ("br2", "TNT.br"),
    "tntseries": ("br2", "TNT.Séries.br"),
    "history": ("br2", "History.Channel.br"),
    "discoveryheh": ("br2", "Discovery.Home.&.Health.br"),
    "e": ("br2", "E!.Entertainment.Television.br"),
    "canaloff": ("br2", "OFF.HD.br"),
    "sonychannel": ("br2", "Sony.br"),
    "universaltv": ("br2", "Universal.Channel.br"),
    "warnertv": ("br2", "Warner.Channel.br"),
    "discoverytheater": ("br2", "Discovery.HD.Theater.br"),
    "hbo-pop": ("pw", "São Paulo/SP  Hbo Pop"),
    "hbo-xtreme": ("pw", "São Paulo/SP  HBO Xtreme"),
    "premiere-6": ("pw", "São Paulo/SP  Premiere 6"),
    "premiere-7": ("pw", "Belo Horizonte/MG  Premiere 7"),
    # playtv: no XMLTV source (placeholder only) - see fetch_tvmap_playtv()
    "cartoonito": ("pw", "São Paulo/SP  Cartoonito HD"),
    "gloobinho": ("br1", "São.Paulo/SP..Gloobinho.br"),
    "history2": ("br1", "São.Paulo/SP..History.2.HD.br"),
    "fashiontv": ("dearbr", "FashionTV.br"),  # br1 empty
    "discoveryid": ("br1", "São.Paulo/SP..ID.br"),
    "hgtv": ("pw", "São Paulo/SP  HGTV"),
    "sonymovies": ("br1", "Sony.Movies.Brazil.br"),
    "tntnovelas": ("br1", "São.Paulo/SP..Tnt.novelas.HD.br"),  # pw non-HD name gone
    "rit": ("pw", "São Paulo/SP  RIT TV"),
    "tv-pai-eterno": ("br1", "Belo.Horizonte/MG..TV.Pai.Eterno.br"),  # pw SP gone; pw BH wrong grid
    "fishtv": ("br1", "São.Paulo/SP..FISH.TV.br"),
    "curta": ("dearbr", "Curta.br"),  # pw name gone, br1 empty
    "agromais": ("pw", "São Paulo/SP  Agro Mais"),
    "modoviagem": ("pw", "São Paulo/SP  Modo viagem"),
    "saborearte": ("br1", "Sabor.&.Arte.br"),
    "ae": ("br1", "São.Paulo/SP..A.and.E.br"),
    # Japanese channels via epg.pw JP (display-names; times are JST-1h wall
    # clock labelled +0000, corrected by -8h in main)
    "tv-camara": ("br1", "São.Paulo/SP..TV.Câmara.br"),
    "tv-senado": ("br2", "TV.Senado.br"),
    "lbv": ("br2", "Rede.Boa.Vontade.br"),
    "terraviva": ("dearbr", "TerraViva.br"),  # br1 empty; dearbr agrees w/ TV Map
    "paramountplus": ("br2", "Paramount.Channel.br"),
    "canal-do-boi": ("br2", "Canal.do.Boi.br"),
    "canal-rural": ("br2", "Canal.Rural.br"),
    "tv-justica": ("br2", "TV.Justiça.br"),
    "france-24-es": ("br1", "FRANCE.24.HD.br"),
    "nhk": ("pwjp", "NHK東京 総合"),
    "ntv-japao": ("pwjp", "日本テレビ"),
    "tv-asahi": ("pwjp", "テレビ朝日"),
    "fuji-tv": ("pwjp", "フジテレビ"),
    "tbs-japao": ("pwjp", "TBS"),
    "tv-tokyo": ("pwjp", "テレビ東京"),
    "tokyo-mx": ("pwjp", "TOKYO MX"),
    "gstv-japao": ("pwjp", "ジュエリー☆GSTV"),
    "nhk-world-japan": ("pwjp", "NHKワールド JAPAN"),
    "qvc-japao": ("pwjp", "QVC"),
    "shop-channel-japao": ("pwjp", "ショップチャンネル"),
    # --- 2026-12-12: EPG for channels that had none (verified vs official
    # listings where noted; see epg-kodi-2026-12-11.md) ---
    "dumdum": ("br1", "São.Paulo/SP..ZooMoo.br"),
    "tvratimbum": ("pw", "São Paulo/SP  TV Rá Tim Bum"),
    "globoplaynovelas": ("br2", "Viva.br"),  # renamed Viva; grid confirmed
    "rede-gospel": ("br1", "São.Paulo/SP..Rede.Gospel.br"),
    "pokemon-tv": ("pluto", "687007a8ee4155e89a8f6d67"),  # Pluto BR 24h channel
    "avatar-aang": ("pluto", "6759eeb1bd523200083b4f29"),  # Pluto BR 24h channel
    # sportynet: Pluto grid is placeholder titles; real grid via TVMAP
    "mtv-biggest-pop": ("pluto", "6047fbdbbb776a0007e7f2ff"),
    "mtv-classic": ("pluto", "66a01dcb8561260008b0a41d"),
    "mtv-rocks": ("pluto", "66a01e07d2d50d0008100d6a"),
    "mtv-flow-latino": ("plutoar", "62b218fc511d4b00070ddc0c"),  # not on Pluto BR
    "porto-canal": ("pt1", "Porto.Canal.HD.pt"),
    "cnn-portugal": ("pt1", "CNN.Portugal.HD.pt"),
    "tvi": ("pt1", "TVI.HD.pt"),  # Gala 21:30 Lisboa = 18:30 BRT verified
    "tvi-internacional": ("pt1", "TVI.Internacional.pt"),
    "tn-argentina": ("dearar", "TN.ar"),
    "c5n": ("dearar", "C5N.ar"),
    "a24-argentina": ("dearar", "A24.ar"),
    "cronica-tv": ("dearar", "CronicaTV.ar"),
    "now-70s": ("uk1", "NOW.70s.uk"),
    "now-80s": ("uk1", "NOW.80s.uk"),
    "trace-latina": ("fr1", "Trace.Latina.fr"),  # Atlas is 1h ahead, do not use
    "trace-urban": ("samsunges", "ESBA3300043M0"),  # FAST feed (TCL signal)
    "trace-brasil": ("vivo", "Trace.Brasil.br.vivo"),  # TRACE_BRAZUCA FAST signal
    "vevo-latino": ("samsunges", "ESBC2100002LV"),  # Rakuten ES signal
    "vevo-pop": ("samsungfr", "FRBC2100001YY"),  # Rakuten FR signal
    "xite-hits": ("samsungus", "USBD3300004RH"),  # TCL US signal
    "qello-concerts": ("plutous", "696998915a0ae9e1b563f0c6"),  # Samsung US signal
    "new-k-pop": ("samsunggb", "GB17000088V"),  # id in the signal URL itself
    "rede-minas": ("dearbr", "RedeMinas.br"),
    "tve-rs": ("dearbr", "TVERS.br"),
    "amazon-sat": ("dearbr", "AmazonSat.br"),
    "tv-arapuan": ("dearbr", "TVArapuan.br"),
    "tv-a-critica": ("dearbr", "TVACritica.br"),
    "tv-meio-norte": ("dearbr", "RedeMeioNorte.br"),
    "aratu-on": ("dearbr", "TVAratu.br"),  # verified vs Claro grid
    "rba-tv": ("dearbr", "RBATV.br"),
    "rede-ngt": ("dearbr", "RedeNGT.br"),
    "rede-familia": ("dearbr", "RedeFamilia.br"),
    "rede-super": ("dearbr", "RedeSuper.br"),
    "tv-boas-novas": ("dearbr", "BoasNovas.br"),
    "cancao-nova": ("dearbr", "TVCancaoNova.br"),
    "canalgov": ("limaclaro", "Canal GOV HD"),  # verified vs Claro grid
    # --- 2026-12-13: multicanaishd.bayern new channels (espn-3 was already
    # mapped above). Verified 2026-12-13 ~01:00 BRT against official
    # listings: Globo Sat 00:30 Jungle Fight / 01:15 Supercine; Sport TV 1
    # Sun Casa Pia x Nacional 15:30 + FC Porto x Estrela 20:30 Lisboa;
    # Canal 11 Varzim x Paços 10:55 Lisboa; BTV Benfica x Braga Mon
    # 20:00 Lisboa. No public grid found (not invented) for: a-fazenda-1..5
    # (RecordPlus cameras), chaves-24h, premiere-1 (only Clubes + 2-7 in
    # every source), prime-video-1/2, disney-plus-1, max-1/2/3 (streaming
    # event channels; MAX.pt is a PT movie channel, not Max BR) and
    "ufc": ("pluto", "69a20556814d27f4ae630a92"),  # Canal UFC Pluto TV BR (substitui UFC Fight Pass 2026-12-27)
    "people-are-awesome": ("ba", "PeopleAreAwesome.us@SD"),  # FAST Jukin/Samsung BR 2026-12-27
    "dark-matter-tv": ("ba", "DarkMatterTV.us@SD"),  # FAST 2026-12-27
    "just-for-laughs-gags": ("ba", "JustforLaughsGags.us@SD"),  # FAST Samsung BR 2026-12-27
    # insight-tv: sem fonte de guia nos catálogos conferidos 2026-12-27
    "anime-x-hidive": ("ba", "AnimexHIDIVE.us@SD"),  # Animes site 2026-12-27
    "aniplus-asia": ("ba", "AniplusAsia.sg@SD"),
    "adn-tv-plus": ("ba", "ADNTVPlus.fr@SD"),  # WebTV anime 2026-12-27
    "mangas": ("ba", "Mangas.fr@SD"),
    "metv-toons": ("ba", "MeTVToons.us@SD"),  # Infantil família 2026-12-27
    # otaku-sign-tv / cartoon-cartoons: webTV sem fonte de guia 2026-12-27
    "retrocrush": ("ba", "RetroCrush.us@SD"),  # substitui animes site 2026-12-27
    # animax-asia: sem fonte de guia conferida 2026-12-27
    "death-note": ("pluto", "625464a945b6a200079257d1"),  # Animes 2026-12-27
    "inuyasha": ("pluto", "66b26681d2d50d00083abe8b"),
    "baby-shark-tv": ("pluto", "63da6bcd60bc8f0008a5d364"),  # Infantil 2026-12-27
    "os-padrinhos-magicos": ("pluto", "63221e41af69b500076f84e7"),
    "as-tartarugas-ninja": ("pluto", "63dd5c904e83e700088fb68a"),  # Infantil família 2026-12-27
    "cocorico": ("pluto", "62d969fd8451a30007f0fd94"),
    "dora-a-aventureira": ("pluto", "656e28dd57fe4a0008819c3d"),
    "hey-arnold": ("pluto", "66b4e477d512590008ca6849"),
    "moranguinho": ("pluto", "63eba189c111bc0008ff59c5"),
    "paw-patrol-patrulha-canina": ("pluto", "6495c7ad115d060008bf6df0"),
    "beyblade": ("pluto", "633dc392e0282400071b0d39"),  # Animes 2026-12-25
    "boruto": ("pluto", "656f389c3944b60008e5bdab"),
    "hunter-x-hunter": ("pluto", "65d9167818036500080e8780"),
    "naruto-shippuden": ("pluto", "64c92f965580090008084968"),
    "yu-gi-oh": ("pluto", "63988a50be012600070f5db3"),
    "naruto-24h": ("pluto", "5f6df5a173d7340007c559f7"),  # Pluto BR "Naruto"
    "todo-mundo-odeia-o-cris-24h": ("pluto", "6adb6eaf42f9ce5973b8945f"),
    "comedy-central": ("pluto", "5f357e91b18f0b00073583d2"),  # KE TV 2026-12-13
    # KE TV 2026-12-13 (found 2026-12-13, Léo asked about recent EPG)
    "sic-alta-definicao": ("pt1", "SIC.Alta.Definição.pt"),
    "sic-replay": ("pt1", "SIC.Replay.pt"),
    "tvi-reality": ("pt1", "TVI.Reality.HD.pt"),
    "v-mais-tvi": ("pt1", "V+TVI.pt"),
    "fuel-tv-brasil": ("limaclaro", "FUEL TV HD"),
    "fonte-tv": ("limaclaro", "FONTE TV"),
    "band-rs": ("vivo", "Band.RS.HD.br.vivo"),
    "tv-cidade-verde-cuiaba": ("vivo", "TV.Cidade.Verde.HD.br.vivo"),
    "dreamworks": ("vivo", "Dreamworks.br.vivo"),  # tvmap grid empty 2026-12-13
    "masterchef-brasil": ("pluto", "6077045b6031bd00078de127"),  # KE TV 2026-12-13
    "tastemade-brasil": ("pluto", "5fd1419a3b4f4b000773ba85"),  # KE TV 2026-12-13
    "runtime": ("pluto", "62c5d32e2c48f9000715b6e9"),  # KE TV 2026-12-13
    "sony-one-shark-tank-brasil": ("pluto", "6647c0b91050b60008390de4"),  # KE TV 2026-12-13
    "filmelier-tv": ("pluto", "633dcebd80386500074a2461"),  # KE TV 2026-12-13
    "adrenalina-pura-tv": ("pluto", "61b790b985706b00072cb797"),  # KE TV 2026-12-13
    "terror-trash": ("pluto", "66aa67493a4ad2000806d91b"),  # KE TV 2026-12-13
    "mr-bean": ("pluto", "69fca7dd2387729708faa32c"),  # KE TV 2026-12-13
    "nicktoons-brasil": ("pluto", "645951c0e94c38000802d2cb"),  # KE TV 2026-12-13
    "os-smurfs": ("pluto", "68b88ae1943f6fb1fb2ad749"),  # KE TV 2026-12-13
    "pluto-tv-anime": ("pluto", "5f12136385bccc00070142ed"),  # KE TV 2026-12-13
    "pluto-tv-retro": ("pluto", "5f1212ad1728050007a523b8"),  # KE TV 2026-12-13
    "bmc-news": ("pluto", "666c9c60a7efd40008f552f0"),  # KE TV 2026-12-13
    "bet-pluto-tv-br": ("pluto", "5ff768b6a4c8b80008498610"),  # 2026-12-18 Pluto BR, id no sinal
    "bob-esponja-calca-quadrada": ("pluto", "62545c0b002f4b0007688b61"),  # 2026-12-18 Pluto BR, id no sinal
    "cine-terror-br": ("pluto", "5f12111c9e6c2c00078ef3bb"),  # 2026-12-18 Pluto BR, id no sinal
    "comedy-central-south-park": ("pluto", "609ae66b359b270007869ff1"),  # 2026-12-18 Pluto BR, id no sinal
    "csi-miami-br": ("pluto", "63eb9c5351f5d000085e8d7e"),  # 2026-12-18 Pluto BR, id no sinal
    "failarmy-brazil": ("pluto", "5f5141c1605ddf000748eb1b"),  # 2026-12-18 Pluto BR, id no sinal
    "jornada-nas-estrelas-a-nova-geracao": ("pluto", "69162ad79505d0f3b1ebf07d"),  # 2026-12-18 Pluto BR, id no sinal
    "macgyver": ("pluto", "63eb9dc84e83e70008abea92"),  # 2026-12-18 Pluto BR, id no sinal
    "mtv-pluto-tv-br": ("pluto", "5f1212fb81e85c00077ae9ef"),  # 2026-12-18 Pluto BR, id no sinal
    "mtv-reality": ("pluto", "6851bdfc9ac48fde5e07f5ae"),  # 2026-12-18 Pluto BR, id no sinal
    "mtv-shore": ("pluto", "625463563b8ddc0007134aeb"),  # 2026-12-18 Pluto BR, id no sinal
    "naturetime-br": ("pluto", "681ba2ad93d3d19bcab47433"),  # 2026-12-18 Pluto BR, id no sinal
    "ncis": ("pluto", "63eb9fdda995710008991c54"),  # 2026-12-18 Pluto BR, id no sinal
    "nick-jr-club-united-states-br": ("pluto", "6824ce95f09106f4b18f4114"),  # 2026-12-18 Pluto BR, id no sinal
    "nickelodeon": ("br2", "Nickelodeon.br"),  # 2026-12-27 infantil familia site+Kodi
    "nickelodeon-classico": ("pluto", "6824ce10c5d53e1351ceb8d1"),  # 2026-12-18 Pluto BR, id no sinal
    "o-reino-infantil": ("pluto", "5f5c216df68f920007888315"),  # 2026-12-18 Pluto BR, id no sinal
    "oggy-e-as-baratas-tontas": ("pluto", "63221bafdc6e110007b50270"),  # 2026-12-18 Pluto BR, id no sinal
    "one-piece-br": ("pluto", "624b1c8d4321e200073ee421"),  # 2026-12-18 Pluto BR, id no sinal
    "pluto-tv-animais": ("pluto", "6474aa984cfc2c0008883a92"),  # 2026-12-18 Pluto BR, id no sinal
    "pluto-tv-anime-acao": ("pluto", "604b79c558393100078faeef"),  # 2026-12-18 Pluto BR, id no sinal
    "pluto-tv-bang-bang": ("pluto", "663b9dc7cb3ea10008f1a0ce"),  # 2026-12-18 Pluto BR, id no sinal
    "pluto-tv-canal-uol": ("pluto", "64b9370b409629000802d32b"),  # 2026-12-18 Pluto BR, id no sinal
    "pluto-tv-cine-familia": ("pluto", "5f171f032cd22e0007f17f3d"),  # 2026-12-18 Pluto BR, id no sinal
    "pluto-tv-cozinha": ("pluto", "5f1ef23020a5ac0007e5e8ea"),  # 2026-12-18 Pluto BR, id no sinal
    "pluto-tv-esportes": ("pluto", "5f32d2db0af67400077f29c4"),  # 2026-12-18 Pluto BR, id no sinal
    "pluto-tv-filmes-nacionais": ("pluto", "5f5a545d0dbf7f0007c09408"),  # 2026-12-18 Pluto BR, id no sinal
    "pluto-tv-historia-united-states": ("pluto", "5f1ef1a8cec6be00072a7ac9"),  # 2026-12-18 Pluto BR, id no sinal
    "pluto-tv-investigacao": ("pluto", "5f32cf37c9ff2b00082adbc8"),  # 2026-12-18 Pluto BR, id no sinal
    "pluto-tv-misterios": ("pluto", "5fac52f142044f00078e2a51"),  # 2026-12-18 Pluto BR, id no sinal
    "pluto-tv-natureza": ("pluto", "5f1213ba0ecebc00070e170f"),  # 2026-12-18 Pluto BR, id no sinal
    "pluto-tv-netmovies": ("pluto", "663b9de4f999220008230fa8"),  # 2026-12-18 Pluto BR, id no sinal
    "pluto-tv-novelas-br": ("pluto", "5f512365abe1f50007d3ff56"),  # 2026-12-18 Pluto BR, id no sinal
    "pluto-tv-series-drama": ("pluto", "65f060d84e01740008d7421f"),  # 2026-12-18 Pluto BR, id no sinal
    "pluto-tv-shows-por-stingray": ("pluto", "604b91e0692f770007d9f33f"),  # 2026-12-18 Pluto BR, id no sinal
    "pluto-tv-viagens": ("pluto", "5f32d432d612e50007e56133"),  # 2026-12-18 Pluto BR, id no sinal
    "smithsonian-channel-pluto-tv": ("pluto", "6298bd10d88ef000073f16b7"),  # 2026-12-18 Pluto BR, id no sinal
    "star-trek": ("pluto", "5f99ac4fded33000078f29ab"),  # 2026-12-18 Pluto BR, id no sinal
    "thats-80s": ("pluto", "69ef54f3c700cf0140272def"),  # 2026-12-18 Pluto BR, id no sinal
    "the-pet-collective-brazil": ("pluto", "5f515ebac01c0f00080e8439"),  # 2026-12-18 Pluto BR, id no sinal
    "tokusato": ("pluto", "5ff609de50ab210008025c1b"),  # 2026-12-18 Pluto BR, id no sinal
    "turma-da-monica": ("pluto", "5f997e44949bc70007a6941e"),  # 2026-12-18 Pluto BR, id no sinal
    # Pesquisa sábado 2026-12-26 (Léo aprovou todos; Naruto Brazil = mesmo
    # canal Pluto do naruto-24h, não duplicado). Sem fonte de guia:
    # cultura-fast, adb-tv, tv-petropolis, tv-mais-marica,
    # tv-cidade-cabo-verde, tv-marajoara, geekdot, tv-universal,
    # tvm-internacional, tv-life-america, babyfirst, tvnbn, canal-sete.
    # kuriakos-cine: canal existe no pt1 mas sem programas em 2026-12-26.
    "cindie-tv": ("dearbr", "CINDIETV.br"),
    "kuriakos-cine": ("pt1", "Kuriakos.Cine.pt"),
    "canal-fdr": ("dearbr", "CanalFDR.br"),
    "tve-bahia": ("dearbr", "TVEBahia.br"),
    "cine-sucessos": ("pluto", "5f120e94a5714d00074576a1"),
    "cine-drama": ("pluto", "5f1210d14ae1f80007bafb1d"),
    "cine-classicos": ("pluto", "5fa1612a669ba0000702017b"),
    "cine-comedia": ("pluto", "5f12101f0b12f00007844c7c"),
    "filmes-suspense": ("pluto", "5f171d3442a0500007362f22"),
    "filmes-acao": ("pluto", "5f120f41b7d403000783a6d6"),
    "filmes-aventura": ("pluto", "66c79a4262e5510008ff68a5"),
    "filmes-de-luta": ("pluto", "6806d62369aec5b19cd628c0"),
    "series-novelescas": ("pluto", "691627e4a29a6123e400b3e0"),
    "series-comedia": ("pluto", "655e5bc94261ca000810cb17"),
    "series-acao": ("pluto", "6474ab1da51cb80008bfb5f4"),
    "aliens": ("pluto", "6806d65e84f24b70109485fa"),
    "policial": ("pluto", "678fdf9e3de7c8cf948e8824"),
    "junior": ("pluto", "5f12141b146d760007934ea7"),
    "kids": ("pluto", "5f1214a637c6fd00079c652f"),
    "desenhos-classicos": ("pluto", "655e5c4d2c46f3000877a54b"),
    "ficcao-cientifica": ("pluto", "5fa15ad6367e170007cdd098"),
    "kfood": ("pluto", "633ee9ba83c08f00076b60a6"),
    "turbo": ("pluto", "6014761dfb91870008ea6463"),
    "icarly": ("pluto", "620ff46e0a576e0007dc2f89"),
    "kenan-e-kel": ("pluto", "5ffcc5130fd98c0007f2e216"),
    "arnold": ("pluto", "61f1d27a189ed10007b7393e"),
    "jornada-nas-estrelas-deep-space-nine": ("pluto", "69162af591700f4c4c135c95"),
    "jornada-nas-estrelas-voyager": ("pluto", "69162b1ef189e235142b17ab"),
    "detetives-medicos": ("pluto", "638df93ae2f2a3000737c168"),
    "o-encantador-de-caes": ("pluto", "61099df8cee03b00074b2ecf"),
    "mtv-catfish-br": ("pluto", "626c2a3502d84a0007cec817"),
    "nickelodeon-teen": ("pluto", "60f5fabf0721880007cd50e3"),
    "hbo-mundi": ("br1", "São.Paulo/SP..HBO.MUNDI.HD.br"),
    # Portuguese sports (epgshare PT1; times are Lisboa wall clock in UTC)
    "a-bola": ("pt1", "A.Bola.TV.HD.pt"),
    "benfica-tv": ("pt1", "BTV1.HD.pt"),  # BTV = Benfica TV
    "canal-11": ("pt1", "Canal.11.HD.pt"),
    # Eleven Sports PT was renamed DAZN in Jul/2024, same channel slots
    "eleven-1": ("pt1", "DAZN.1.pt"),
    "eleven-2": ("pt1", "DAZN.2.pt"),
    "eleven-3": ("pt1", "DAZN.3.pt"),
    "sport-tv-1": ("pt1", "SPORT.TV1.HD.pt"),
    "sport-tv-2": ("pt1", "SPORT.TV2.HD.pt"),
    "sport-tv-3": ("pt1", "SPORT.TV3.HD.pt"),
    "sport-tv-4": ("pt1", "SPORT.TV4.HD.pt"),
    "sport-tv-5": ("pt1", "SPORT.TV5.HD.pt"),
    "sport-tv-6": ("pt1", "Sport.TV.6.HD.pt"),
    "sport-tv-7": ("pt1", "Sport.TV.7.HD.pt"),
    # Regional open TV. Vivo (epg.monster) carries the real affiliate grids
    # (local news verified Mon: Bom Dia AM/CE/DF/ES/GO/MG/PB/PE/RS, JAM1,
    # CE1, DF1, JA1, MG1, JPB1, NE1, Jornal do Almoço); dearbr only where
    # Vivo has no SP/GO station. Careful: vivo "TV.Globo" is the Alagoas
    # affiliate, br2 "Globo.br"/"Band.br" are the RJ feeds, br2
    # "Record.TV.br"/"SBT.br" are the SP feeds (Balanço Geral SP).
    "globo-am": ("vivo", "Rede.Amazonica.br.vivo"),
    "globo-ce": ("vivo", "TV.Verdes.Mares.HD.br.vivo"),
    "globo-df": ("vivo", "Globo.Brasilia.HD.br.vivo"),
    "globo-es": ("vivo", "TV.Gazeta.Sul.HD.br.vivo"),  # ES state grid
    "globo-go": ("vivo", "TV.Anhanguera.Goiania.HD.br.vivo"),
    "globo-mg": ("vivo", "TV.Globo.Belo.Horizonte.HD.br.vivo"),
    "globo-pb": ("vivo", "TV.Cabo.Branco.HD.br.vivo"),
    "globo-pe": ("vivo", "TV.Globo.Recife.HD.br.vivo"),
    "globo-rs": ("vivo", "RBS.TV.br.vivo"),
    "globo-sp": ("dearbr", "TVGloboSaoPaulo.br"),
    "record-go": ("dearbr", "RecordTVGoias.br"),
    "record-mg": ("vivo", "Record.TV.Minas.BH.br.vivo"),
    "record-rj": ("vivo", "Record.Rio.HD.br.vivo"),
    "record-sp": ("br2", "Record.TV.br"),
    "sbt-rj": ("vivo", "SBT.Rio.HD.br.vivo"),
    "sbt-sp": ("br2", "SBT.br"),
    "band-rj": ("vivo", "Band.Rio.HD.br.vivo"),
    "band-sp": ("dearbr", "BandSaoPaulo.br"),
    # --- 2027-01-02: canais aprovados por Léo (Kodi; Pluto BR, id no sinal) ---
    "mtv-are-you-the-one": ("pluto", "5f6108d8cc331900075e98e4"),  # MTV Are You The One?
    "mtv-com-o-ex": ("pluto", "61a528267e1b8b0007357920"),  # MTV Com o Ex
    "mtv-dating": ("pluto", "6851bb3426beced4f2f67ee6"),  # MTV Dating
    "mtv-drag": ("pluto", "645111f1d8436e00081bb2bd"),  # MTV Drag
    "mtv-jovens-e-maes": ("pluto", "620fdc7d8a36fc000710e3ba"),  # MTV Jovens e Mães
    "numbers": ("pluto", "67f960c5441853fe50e7afc1"),  # Numbers
    "pluto-tv-cine-crime": ("pluto", "6479ff764f5ba5000878dfe2"),  # Pluto TV Cine Crime
    "pluto-tv-cine-inspiracao": ("pluto", "5fa991b1f09e020007e78626"),  # Pluto TV Cine Inspiração
    "pluto-tv-cine-romance": ("pluto", "5f171f988ab9780007fa95ea"),  # Pluto TV Cine Romance
    "pluto-tv-kids-club": ("pluto", "66c8cae7fed35b0008580ec0"),  # Pluto TV Kids Club
    "pluto-tv-negocio-fechado": ("pluto", "64ad7394798def00087b2bfe"),  # Pluto TV Negócio Fechado
    "pluto-tv-paisagens-por-stingray": ("pluto", "604a8dedbca75b0007b1c753"),  # Pluto TV Paisagens por Stingray
    "pluto-tv-series-criminais": ("pluto", "6474ab5cdc7a760008745008"),  # Pluto TV Séries Criminais
    "pluto-tv-series-sci-fi": ("pluto", "63d2ba2f60bc8f0008981a0e"),  # Pluto TV Séries Sci-Fi
    "pluto-tv-vida-real": ("pluto", "5f32d4d9ec194100070c7449"),  # Pluto TV Vida Real
    "pronto-socorro-historias-de-emergencia": ("pluto", "61bb72a7bf8c520007a8fd27"),  # Pronto-socorro: Histórias de Emergência
    "south-park-colecao-cartman": ("pluto", "65df71008b24c80008f04281"),  # South Park: Coleção Cartman
    "south-park-colecao-kenny": ("pluto", "65df704366eec8000898e32f"),  # South Park: Coleção Kenny
    "south-park-colecao-kyle": ("pluto", "65df713dec9fda0008b7a81d"),  # South Park: Coleção Kyle
    "south-park-colecao-stan": ("pluto", "65df70b0f7f0af0008c3b316"),  # South Park: Coleção Stan
    "tiktok-radio-brasil": ("pluto", "63dac32bda711800088a2ba3"),  # TikTok Radio Brasil
    # Sem fonte de guia conhecida em 2027-01-02 (conferidos dearbr/limaclaro):
    # canal-metropolitano-de-noticias, catve-fm, catve-master-tv, catve2, com-brasil,
    # conecta-mais-tv, conexao-tv, elemental-channel, eutv, fala-litoral, j3news-tv,
    # lamore-rock-show-webtv, rede-sbc, tele-6, tv-caravelas, tv-difusao, tv-mega-brejo,
    # tv-passo-fundo, tv-show-fortaleza, tv-terceiro-anjo, tvcom-maceio, tvlatinasat,
    # tv-grande-natal.
}


def fetch(url):
    last = None
    for _ in range(3):
        try:
            req = urllib.request.Request(url, headers=UA)
            with urllib.request.urlopen(req, timeout=60) as r:
                data = r.read()
            if url.endswith(".gz"):
                data = gzip.decompress(data)
            return data
        except Exception as e:  # transient CDN drops (mjh.nz, 2026-12-12)
            last = e
            time.sleep(2)
    raise last


# slug -> (TV Map path, offset hours). TV Map only exposes today/tomorrow
# (~2 days); guides are shorter and refresh on every run. sportynet times
# are UTC wall clock labelled -03:00 (verified vs official agenda
# 2026-12-12: Cesena VT 19:06 BRT, file 22:06), so -3h for that channel.
TVMAP = {
    "playtv": ("Play-TV", 0),
    "xsports": ("XSports", 0),
    "sbt-news": ("SBT-News", 0),
    "times-brasil": ("Times-Brasil", 0),
    "cnn-money": ("CNN-Money", 0),
    "tvnovotempo": ("TV-Novo-Tempo", 0),
    "tv-evangelizar": ("TV-Evangelizar", 0),
    "tv-seculo-21": ("Rede-Seculo-21", 0),
    "nsports": ("NSports", 0),
    "sportynet": ("SportyNet", -3),
    "ge-tv": ("GE", 0),
    "usa": ("USA", 0),
    "foodnetwork": ("Food-Network", 0),
}


def fetch_tvmap(path, offset_h=0):
    """One channel's grid from the TV Map public JSON API (today+tomorrow).

    Returns sorted [start, stop, title, desc] epoch rows.
    """
    rows = []
    for path in (path, path + "/Amanha"):
        req = urllib.request.Request(
            f"https://tvmap.com.br/api/{path}", headers=UA)
        with urllib.request.urlopen(req, timeout=60) as r:
            data = json.loads(r.read().decode("utf-8"))
        for ex in data.get("exhibitions", []):
            try:
                start = int(datetime.fromisoformat(ex["startDate"]).timestamp()) + offset_h * 3600
                stop = int(datetime.fromisoformat(ex["endDate"]).timestamp()) + offset_h * 3600
            except Exception:
                continue
            title = (ex.get("title") or "").strip()
            desc = (ex.get("upperDescription") or ex.get("lowerDescription")
                    or "").strip()
            if title and stop > start:
                rows.append([start, stop, title[:90], desc])
    rows.sort()
    seen, dedup = set(), []
    for row in rows:
        key = (row[0], row[2])
        if key not in seen:
            seen.add(key)
            dedup.append(row)
    return dedup


def fetch_tvmap_playtv():
    return fetch_tvmap(*TVMAP["playtv"])


def parse_time(s):
    s = s.strip()
    dt = datetime.strptime(s[:14], "%Y%m%d%H%M%S")
    tz = s[15:].strip() if len(s) > 14 else "+0000"
    sign = 1 if tz.startswith("+") else -1
    off = sign * (int(tz[1:3]) * 3600 + int(tz[3:5]) * 60)
    return int(dt.replace(tzinfo=timezone.utc).timestamp()) - off


JP_SLUGS = [s for s, (src, _c) in MAP.items() if src == "pwjp"]

# Western names for well-known Japanese programmes (prefix match)
JP_OVERRIDES = {
    "ポケットモンスター": "Pokémon",
    "ポケモンとどこいく": "Pokémon: Para Onde Vamos?!",
    "ニュース・気象情報": "Notícias e previsão do tempo",
    "めざましテレビ": "Mezamashi TV (matinal)",
    "あさイチ": "Asaichi (matinal)",
    "ZIP!": "ZIP! (matinal)",
}


def translate_jp_titles(out):
    """Translate Japanese programme titles to Portuguese (western names).

    One batched request for all uncached titles, with a persistent cache;
    on any failure the original Japanese title is kept.
    """
    cache_path = os.environ.get("JP_CACHE") or os.path.join(HERE, "jp_title_cache.json")
    try:
        cache = json.load(open(cache_path, encoding="utf-8"))
    except Exception:
        cache = {}
    titles = set()
    for slug in JP_SLUGS:
        for item in out.get(slug, []):
            titles.add(item[2])
    missing = [t for t in sorted(titles) if t not in cache]
    if missing:
        import urllib.parse

        done = 0
        for i in range(0, len(missing), 40):
            chunk = missing[i:i + 40]
            try:
                url = "https://translate.googleapis.com/translate_a/single?" + urllib.parse.urlencode(
                    {"client": "gtx", "sl": "ja", "tl": "pt", "dt": "t",
                     "q": "\n".join(chunk)}
                )
                req = urllib.request.Request(url, headers=UA)
                with urllib.request.urlopen(req, timeout=60) as r:
                    data = json.loads(r.read().decode("utf-8"))
                translated = "".join(seg[0] for seg in data[0] if seg and seg[0])
                lines = [ln.strip() for ln in translated.split("\n")]
                if len(lines) == len(chunk):
                    for orig, tr in zip(chunk, lines):
                        if tr:
                            cache[orig] = tr[:90]
                            done += 1
                else:
                    print(f"WARN pwjp translate: {len(lines)} lines for {len(chunk)} titles")
            except Exception as e:
                print(f"WARN pwjp translate failed: {e}")
                break
        if done:
            with open(cache_path, "w", encoding="utf-8") as f:
                json.dump(cache, f, ensure_ascii=False, sort_keys=True)
            print(f"pwjp: translated {done} titles to PT")
    for slug in JP_SLUGS:
        for item in out.get(slug, []):
            if item[2] in cache:
                item[2] = cache[item[2]]
            for jp, western in JP_OVERRIDES.items():
                if item[2].startswith(jp):
                    item[2] = western
                    break


def main():
    now = int(time.time())
    hours = float(os.environ.get("EPG_HOURS", "10"))
    lo, hi = now - 3600, now + int(hours * 3600)
    wanted = {}
    for slug, (src, cid) in MAP.items():
        wanted.setdefault(src, {}).setdefault(cid, []).append(slug)
    out = {}
    for src, url in SOURCES.items():
        if src not in wanted:
            continue
        try:
            data = fetch(url)
        except Exception as e:
            print(f"WARN fetch {src} failed: {e}")
            continue
        ids = dict(wanted.get(src, {}))
        if src in ("pw", "pwjp"):
            # channel ids are numeric; resolve display-names to ids
            text = data.decode("utf-8", "ignore")
            name_to_id = {}
            for cid, name in re.findall(
                r'<channel id="(\d+)">\s*<display-name[^>]*>([^<]+)</display-name>', text
            ):
                name_to_id[name.strip().replace("　", " ")] = cid
            ids = {}
            for name, slugs in wanted.get(src, {}).items():
                cid = name_to_id.get(name.strip().replace("　", " "))
                if cid:
                    ids[cid] = slugs
                else:
                    print(f"WARN {src}: display-name not found: {name!r}")
        count = 0
        for _event, el in ET.iterparse(io.BytesIO(data), events=("end",)):
            if el.tag != "programme":
                continue
            slugs = ids.get(el.get("channel"))
            if slugs:
                try:
                    start = parse_time(el.get("start"))
                    stop = parse_time(el.get("stop"))
                    if src == "pwjp":
                        # epg.pw JP times are JST-1h wall clock labelled +0000
                        # (verified 2026-12-11: ZIP! file 04:50 = real 05:50 JST;
                        # Pokémon file 17:55 = official 18:55 JST), so -8h
                        start -= 8 * 3600
                        stop -= 8 * 3600
                except Exception:
                    el.clear()
                    continue
                if stop > lo and start < hi:
                    title_el = el.find("title")
                    title = (title_el.text or "").strip() if title_el is not None else ""
                    if title:
                        for slug in slugs:
                            out.setdefault(slug, []).append([start, stop, title[:90]])
                        count += 1
            el.clear()
        print(f"{src}: {count} programmes kept")
    for slug in out:
        out[slug].sort()
        seen, dedup = set(), []
        for item in out[slug]:
            key = (item[0], item[2])
            if key not in seen:
                seen.add(key)
                dedup.append(item)
        out[slug] = dedup
    for slug, (path, off) in TVMAP.items():
        try:
            rows = [[s, e, t] for s, e, t, _d in fetch_tvmap(path, off)
                    if e > lo and s < hi]
            if rows:
                out[slug] = rows
            print(f"tvmap: {len(rows)} programmes kept ({slug})")
        except Exception as e:
            print(f"WARN tvmap {slug} failed: {e}")
    translate_jp_titles(out)
    min_channels = int(os.environ.get("EPG_MIN_CHANNELS", "0"))
    if len(out) < min_channels:
        print(f"ERROR: only {len(out)} channels with EPG (< {min_channels}); "
              "keeping the previous guide")
        sys.exit(1)
    payload = {"u": now, "c": out}
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    b64 = base64.b64encode(gzip.compress(raw, 9)).decode("ascii")
    out_dir = os.environ.get("EPG_OUT_DIR") or HERE
    with open(os.path.join(out_dir, "epg.json"), "wb") as f:
        f.write(raw)
    if os.environ.get("EPG_WRITE_B64", "1") == "1":
        with open(os.path.join(out_dir, "epg.b64.txt"), "w") as f:
            f.write(b64)
    missing = [s for s in list(MAP) + list(TVMAP) if s not in out]
    print(f"channels with EPG: {len(out)}/{len(set(MAP) | set(TVMAP))}; missing: {missing}")
    print(f"json bytes: {len(raw)}, base64 bytes: {len(b64)}")
    for slug in ("globo", "sbt", "jp-news", "hbo", "premiere"):
        for s, e, t in out.get(slug, []):
            if s <= now < e:
                print(f"NOW {slug}: {t} ({datetime.fromtimestamp(s).strftime('%H:%M')}-{datetime.fromtimestamp(e).strftime('%H:%M')})")
                break
        else:
            print(f"NOW {slug}: (sem programa atual)")


if __name__ == "__main__":
    main()
