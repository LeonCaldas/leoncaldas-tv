#!/usr/bin/env python3
"""Generate the Kodi XMLTV guide for the LeonCaldas TV playlist.

In GitHub Actions (repo LeonCaldas/leoncaldas-tv, every 6h) the workflow
sets EPG_PLAYLIST=<repo>/leoncaldas-tv.m3u, EPG_KODI_OUT=<repo>/epg.xml,
EPG_KODI_DAYS=4, EPG_DESC_MAX=100, EPG_KODI_COMPACT=1 and
EPG_KODI_MIN_CHANNELS as a guard against publishing a degraded guide.
Local defaults keep the old behaviour (epg-kodi.xml next to this script).

Channels/names/logos come from leoncaldas-tv-kodi.m3u; programme sources and
mappings come from epg_extract.MAP plus the Kodi-only extras below.
JP (epg.pw) times are JST-1h wall clock labelled +0000 -> corrected by -8h;
JP titles go through jp_title_cache.json (filled by .argos/translate_jp.py).
"""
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
sys.path.insert(0, HERE)
from epg_extract import (MAP, SOURCES, JP_OVERRIDES, TVMAP, parse_time,  # noqa: E402
                         fetch_tvmap, translate_jp_titles)

UA = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36"}

# Kodi-only overrides (verified 2026-12-11/12). Most mappings live in
# epg_extract.MAP/TVMAP since 2026-12-12 so site and Kodi share them.
# 2026-12-13 multicanaishd.bayern channels (naruto-24h, cris-24h, hbo-mundi,
# PT sports a-bola/benfica-tv/canal-11/eleven-1..3/sport-tv-1..7 and the
# regional globo/record/sbt/band feeds) are all in epg_extract.MAP, so the
# Kodi guide picks them up automatically once the slugs enter the playlist;
# no Kodi-only override was needed for them.
EXTRA = {
    # Broadcast Atlas dropped CNN Brasil; br1 carries it (verified 2026-12-12)
    "cnn-brasil": ("br1", "São.Paulo/SP..CNN.Brasil.br"),
}

LOCAL_SOURCES = {}

# Mappings whose source data is junk (placeholder text, not a real grid)
# playtv used to be here: epgshare/epg.pw only carry "Canal substituído
# por TV WA" for it. Since 2026-12-12 its grid comes from the TV Map
# public JSON API instead (fetch_tvmap_playtv, today + tomorrow only).
DROP = set()


def fetch(url):
    last = None
    for _ in range(3):
        try:
            req = urllib.request.Request(url, headers=UA)
            with urllib.request.urlopen(req, timeout=90) as r:
                data = r.read()
            if url.endswith(".gz"):
                data = gzip.decompress(data)
            return data
        except Exception as e:
            last = e
            time.sleep(2)
    raise last


def playlist_channels():
    path = os.environ.get("EPG_PLAYLIST") or os.path.join(HERE, "leoncaldas-tv-kodi.m3u")
    text = open(path, encoding="utf-8").read()
    chans = []
    for line in text.splitlines():
        if not line.startswith("#EXTINF"):
            continue
        tid = re.search(r'tvg-id="([^"]*)"', line)
        name = re.search(r'tvg-name="([^"]*)"', line)
        logo = re.search(r'tvg-logo="([^"]*)"', line)
        if tid:
            chans.append((tid.group(1), name.group(1) if name else tid.group(1),
                          logo.group(1) if logo else ""))
    return chans


def main():
    now = int(time.time())
    lo = now - 12 * 3600  # keep a little of today already aired
    days = float(os.environ.get("EPG_KODI_DAYS", "0"))
    hi = now + int(days * 86400) if days else None
    desc_max = int(os.environ.get("EPG_DESC_MAX", "0"))
    chans = playlist_channels()
    mapping = dict(MAP)
    mapping.update(EXTRA)
    for slug in DROP:
        mapping.pop(slug, None)
    wanted = {}
    for slug, _name, _logo in chans:
        if slug in mapping:
            src, cid = mapping[slug]
            wanted.setdefault(src, {}).setdefault(cid, []).append(slug)
    programmes = {slug: [] for slug, _n, _l in chans}
    all_sources = dict(SOURCES)
    all_sources.update(LOCAL_SOURCES)
    for src, url in all_sources.items():
        if src not in wanted:
            continue
        try:
            data = fetch(url)
        except Exception as e:
            print(f"WARN fetch {src} failed: {e}")
            continue
        ids = dict(wanted[src])
        if src in ("pw", "pwjp"):
            text = data.decode("utf-8", "ignore")
            name_to_id = {}
            for cid, name in re.findall(
                r'<channel id="(\d+)">\s*<display-name[^>]*>([^<]+)</display-name>', text
            ):
                name_to_id[name.strip().replace("　", " ")] = cid
            ids = {}
            for name, slugs in wanted[src].items():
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
                        start -= 8 * 3600
                        stop -= 8 * 3600
                except Exception:
                    el.clear()
                    continue
                if stop > lo and (hi is None or start < hi):
                    title_el = el.find("title")
                    title = (title_el.text or "").strip() if title_el is not None else ""
                    desc_el = el.find("desc")
                    desc = (desc_el.text or "").strip() if desc_el is not None else ""
                    if desc_max:
                        desc = desc[:desc_max]
                    if title:
                        for slug in slugs:
                            programmes[slug].append([start, stop, title[:90], desc])
                        count += 1
            el.clear()
        print(f"{src}: {count} programmes kept")

    # TV Map API channels (no usable XMLTV source; ~2 days only)
    for slug, (path, off) in TVMAP.items():
        if slug not in programmes:
            continue
        try:
            rows = [r for r in fetch_tvmap(path, off)
                    if r[1] > lo and (hi is None or r[0] < hi)]
            programmes[slug].extend(
                [[a, b, t, d[:desc_max] if desc_max else d] for a, b, t, d in rows])
            print(f"tvmap: {len(rows)} programmes kept ({slug})")
        except Exception as e:
            print(f"WARN tvmap {slug} failed: {e}")

    # Japanese titles -> PT: translate new ones (persistent cache), then apply
    translate_jp_titles(programmes)
    try:
        cache_path = os.environ.get("JP_CACHE") or os.path.join(HERE, "jp_title_cache.json")
        cache = json.load(open(cache_path, encoding="utf-8"))
    except Exception:
        cache = {}
    jp_slugs = [s for s, (src, _c) in mapping.items() if src == "pwjp"]
    jp_left = set()
    for slug in jp_slugs:
        for item in programmes.get(slug, []):
            if item[2] in cache:
                item[2] = cache[item[2]]
            for jp, western in JP_OVERRIDES.items():
                if item[2].startswith(jp):
                    item[2] = western
                    break
            if re.search(r"[぀-ヿ一-鿿]", item[2]):
                jp_left.add(item[2])

    def fmt(ts):
        return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y%m%d%H%M%S +0000")

    tv = ET.Element("tv", {"generator-info-name": "LeonCaldas TV On-Line"})
    for slug, name, logo in chans:
        ch = ET.SubElement(tv, "channel", {"id": slug})
        dn = ET.SubElement(ch, "display-name", {"lang": "pt"})
        dn.text = name
        if logo:
            ET.SubElement(ch, "icon", {"src": logo})
    total = 0
    with_prog = []
    max_stop = {}
    for slug, _name, _logo in chans:
        items = sorted(programmes[slug])
        seen, dedup = set(), []
        for item in items:
            key = (item[0], item[2])
            if key not in seen and item[1] > item[0]:
                seen.add(key)
                dedup.append(item)
        if dedup:
            with_prog.append(slug)
            max_stop[slug] = max(i[1] for i in dedup)
        for start, stop, title, desc in dedup:
            p = ET.SubElement(tv, "programme",
                              {"start": fmt(start), "stop": fmt(stop), "channel": slug})
            t = ET.SubElement(p, "title", {"lang": "pt"})
            t.text = title
            if desc:
                d = ET.SubElement(p, "desc", {"lang": "pt"})
                d.text = desc
            total += 1
    min_channels = int(os.environ.get("EPG_KODI_MIN_CHANNELS", "0"))
    if len(with_prog) < min_channels:
        print(f"ERROR: only {len(with_prog)} channels with programmes "
              f"(< {min_channels}); keeping the previous guide")
        sys.exit(1)
    tree = ET.ElementTree(tv)
    if os.environ.get("EPG_KODI_COMPACT") != "1":
        ET.indent(tree, space="  ")
    out = os.environ.get("EPG_KODI_OUT") or os.path.join(HERE, "epg-kodi.xml")
    tree.write(out, encoding="utf-8", xml_declaration=True)
    print(f"channels: {len(chans)}; with programmes: {len(with_prog)}; programmes: {total}")
    print(f"without programmes: {[s for s, _n, _l in chans if s not in with_prog]}")
    if max_stop:
        ends = sorted(max_stop.values())
        def brt(ts):
            return datetime.fromtimestamp(ts - 3 * 3600, timezone.utc).strftime("%d/%m/%Y %H:%M")
        print(f"guide ends (BRT): earliest channel {brt(ends[0])}, median {brt(ends[len(ends)//2])}, latest {brt(ends[-1])}")
        # majority end date (BRT) = when the guide effectively expires
        from collections import Counter
        days = Counter(datetime.fromtimestamp(ts - 3 * 3600, timezone.utc).strftime("%Y-%m-%d")
                       for ts in max_stop.values())
        print("channels by last day (BRT):", dict(sorted(days.items())))
    print(f"JP titles still untranslated: {len(jp_left)}")
    for t in sorted(jp_left)[:10]:
        print("  JP-LEFT:", t)
    for slug in ("gloob", "gloobinho", "canal-do-boi", "tv-justica", "terraviva", "globo"):
        cur = [i for i in programmes.get(slug, []) if i[0] <= now < i[1]]
        nxt = [i for i in sorted(programmes.get(slug, [])) if i[0] > now]
        def hm(ts):
            return datetime.fromtimestamp(ts - 3 * 3600, timezone.utc).strftime("%d/%m %H:%M")
        print(f"{slug}: {len(programmes.get(slug, []))} programmes; "
              f"now={cur[0][2] + ' (' + hm(cur[0][0]) + '-' + hm(cur[0][1]) + ' BRT)' if cur else '-'}; "
              f"next={nxt[0][2] + ' (' + hm(nxt[0][0]) + ' BRT)' if nxt else '-'}")


if __name__ == "__main__":
    main()
