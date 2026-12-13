"""Find Nintendo eShop key art by title ID for Mac app packaging."""

import hashlib
import json
import os
import re
import subprocess
import tempfile
import time
from pathlib import Path
from urllib.parse import urlsplit


CATALOG_URL = 'https://raw.githubusercontent.com/blawar/titledb/master/US.en.json'
IMAGE_HOSTS = {'img-eshop.cdn.nintendo.net', 'atum-img-lp1.cdn.nintendo.net', 'assets.nintendo.com'}
CATALOG_MAX_AGE = 7 * 24 * 60 * 60
OTHER_PRODUCT = re.compile(r'\b(bundle|expansion pass|upgrade pack|switch online|switch 2 edition|demo)\b', re.IGNORECASE)


def download(url, limit):
    return subprocess.run(
        ['curl', '-q', '--globoff', '--silent', '--show-error', '--fail', '--max-time', '12',
         '--max-filesize', str(limit), url], capture_output=True, check=True, timeout=14,
    ).stdout


def image_url(url):
    if not isinstance(url, str):
        return False
    try:
        parsed = urlsplit(url)
    except ValueError:
        return False
    return parsed.scheme == 'https' and parsed.netloc in IMAGE_HOSTS and parsed.path.startswith('/')


def build_index(data):
    index = {}
    for product in data.values():
        if not isinstance(product, dict):
            continue
        title_id, name, url = (product.get(k) for k in ('id', 'name', 'bannerUrl'))
        if not isinstance(title_id, str) or not re.fullmatch(r'[0-9A-Fa-f]{16}', title_id):
            continue
        if product.get('isDemo') or not isinstance(name, str) or not image_url(url):
            continue
        index.setdefault(title_id.upper(), []).append((name, url))
    return index


def art_for_title(title_id, name, cache, *, exact=False):
    """Return the cached JPEG or None if TitleDB or Nintendo cannot supply usable artwork."""
    catalog = cache / 'titledb-us.json'
    try:
        try:
            index = json.loads(catalog.read_bytes())
            age = time.time() - catalog.stat().st_mtime
        except (OSError, ValueError):
            index, age = {}, CATALOG_MAX_AGE

        cache.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=cache) as tmp_dir:
            tmp = Path(tmp_dir)
            products = index.get(title_id)
            if not products and age >= CATALOG_MAX_AGE:
                index = build_index(json.loads(download(CATALOG_URL, 150 * 1024 * 1024)))
                reduced = tmp / catalog.name
                reduced.write_text(json.dumps(index, separators=(',', ':')), encoding='utf-8')
                os.replace(reduced, catalog)
                products = index.get(title_id)
            if not products:
                return None

            def normalized(text):
                return ''.join(c for c in text.casefold() if c.isalnum())

            expected = normalized(name)
            product, url = min(products, key=lambda p: (normalized(p[0]) != expected, bool(OTHER_PRODUCT.search(p[0]))))
            if (exact and normalized(product) != expected) or not image_url(url):
                return None
            key = hashlib.sha256(url.encode()).hexdigest()
            art = cache / f'{title_id}-{key}.jpg'
            if art.is_file() and art.stat().st_size:
                return art

            incoming = tmp / 'download'
            incoming.write_bytes(download(url, 16 * 1024 * 1024))
            converted = tmp / art.name
            subprocess.run(['sips', '-Z', '1920', '-s', 'format', 'jpeg', str(incoming), '--out', str(converted)],
                           capture_output=True, check=True, timeout=8)
            if not converted.is_file() or not converted.stat().st_size:
                return None
            os.replace(converted, art)
            return art
    except (OSError, ValueError, TypeError, AttributeError, subprocess.SubprocessError):
        return None
