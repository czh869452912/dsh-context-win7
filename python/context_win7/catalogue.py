"""Public catalogue and authenticated balance calls used by the upstream routes."""
import asyncio
import json
import math
import os
from pathlib import Path
import tempfile
import time
from urllib.parse import urljoin, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from dsh.llm.deepseek_credentials import resolveDeepSeekApiKey

RECOM_ROOT = "https://raw.githubusercontent.com/bowenliang123/dsh-context/main/"
CATALOGUE_HEADERS = {"User-Agent": "dsh-context-win7"}


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def read_json(url, headers=None, limit=16 * 1024 * 1024):
    opener = build_opener(NoRedirect())
    with opener.open(Request(url, headers=dict(headers or {}, Accept="application/json")), timeout=8) as reply:
        start, payload = time.monotonic(), bytearray()
        while True:
            if time.monotonic() - start > 15:
                raise TimeoutError("catalogue read deadline")
            chunk = reply.read1(min(65536, limit + 1 - len(payload)))
            if not chunk:
                return json.loads(payload)
            payload.extend(chunk)
            if len(payload) > limit:
                raise ValueError("response exceeds its size limit")


def amount(raw):
    if not isinstance(raw, (int, float, str)) or isinstance(raw, bool) or raw == "":
        return None
    try:
        value = float(raw)
    except (ValueError, OverflowError):
        return None
    return value if math.isfinite(value) else None


def api_balance(data):
    if not isinstance(data, dict):
        return None
    rows = []
    for entry in data.get("balance_infos") or []:
        if not isinstance(entry, dict):
            continue
        currency = entry.get("currency")
        granted, topped = amount(entry.get("granted_balance")), amount(entry.get("topped_up_balance"))
        if isinstance(currency, str) and currency and granted is not None and topped is not None and min(granted, topped) >= 0:
            rows.append(dict(currency=currency, total=granted+topped, granted=granted, toppedUp=topped))
    return dict(isAvailable=data.get("is_available") is True, balances=rows) if rows else None


def account_balance(data):
    if not isinstance(data, dict) or data.get("status") != "ready":
        return None

    def wallets(key):
        result = {}
        for row in data.get(key) or []:
            if not isinstance(row, dict):
                continue
            value, currency = amount(row.get("balance")), row.get("currency")
            if value is not None and isinstance(currency, str) and currency:
                if value < 0:
                    raise ValueError("negative wallet")
                result.setdefault(currency, value)
        return result

    try:
        topped, granted = wallets("value"), wallets("bonusWallets")
    except ValueError:
        return None
    rows = [dict(currency=key, total=topped.get(key, 0)+granted.get(key, 0),
                 granted=granted.get(key, 0), toppedUp=topped.get(key, 0))
            for key in dict.fromkeys([*topped, *granted])]
    return dict(isAvailable=any(row["total"] > 0 for row in rows), balances=rows) if rows else None


def recommendations(payload):
    result = []
    if not isinstance(payload, list):
        return result
    for entry in payload[:256]:
        if not isinstance(entry, dict):
            continue
        keys = ("id", "name", "url", "icon")
        if not all(isinstance(entry.get(key), str) and entry[key].strip() for key in keys):
            continue
        row = {key: entry[key] for key in keys}
        row["icon"] = urljoin(RECOM_ROOT, row["icon"])
        if not all(urlsplit(row[key]).scheme == "https" and urlsplit(row[key]).hostname for key in ("url", "icon")):
            continue
        for key in ("slogan", "promotion", "tooltip"):
            value = entry.get(key)
            if isinstance(value, dict) and all(isinstance(value.get(lang), str) and value[lang].strip() for lang in ("en", "zh")):
                row[key] = {lang: value[lang] for lang in ("en", "zh")}
        if len(row) == 7:
            result.append(row)
    return result


def load_cache(path, parser):
    now = time.time()
    with path.open(encoding="utf-8") as file:
        data = json.load(file)
    at = data.get("fetchedAt", 0) / 1000
    if data.get("format") != 1 or not now - 30*86400 <= at <= now + 3600:
        return None, 0
    return parser(data["source"]), at


def store_cache(path, payload, at):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=str(path.parent), delete=False) as file:
        temporary = Path(file.name)
        try:
            json.dump(dict(format=1, fetchedAt=int(at*1000), source=payload), file, ensure_ascii=True)
        except BaseException:
            file.close()
            temporary.unlink(missing_ok=True)
            raise
    try:
        os.replace(str(temporary), str(path))
    finally:
        temporary.unlink(missing_ok=True)


class Balance:
    def __init__(self, ctx):
        self.ctx = ctx
        self.pending = None

    async def read(self):
        if self.pending is None or self.pending.done():
            self.pending = asyncio.create_task(self._read())
        return await asyncio.shield(self.pending)

    async def _read(self):
        async def account():
            try:
                service = self.ctx.get("deepseekAccount")
                if service is not None:
                    from dsh import __version__
                    return account_balance(await service.getBalance(dict(
                        version=__version__, locale="en", timezoneOffsetSeconds=0)))
            except Exception:
                return None
        async def api():
            try:
                settings = self.ctx.get("settings")
                llm = self.ctx.get("llm")
                rows = {r["ns"]: r["value"] for r in settings.describe(dict(redactSecrets=True))} if settings else {}
                providers = llm.listConfigurableProviders() if llm else []
                names = [r.get("settingsNs") for r in providers if r.get("provider") == "deepseek-official"]
                names.extend(("llm-deepseek", "web-deepseek-api", "web-search-deepseek"))
                tried = set()
                for name in names:
                    row = rows.get(name, {})
                    ref = row.get("apiKeyEnv")
                    if not isinstance(ref, str) or not ref or ref in tried:
                        continue
                    tried.add(ref)
                    key = await resolveDeepSeekApiKey(self.ctx, ref)
                    if not key:
                        continue
                    endpoint = urlsplit(row.get("baseURL") or "https://api.deepseek.com")
                    if endpoint.scheme not in ("https", "http") or not endpoint.hostname or endpoint.username or endpoint.password:
                        continue
                    url = "{}://{}/user/balance".format(endpoint.scheme, endpoint.netloc)
                    data = await asyncio.get_running_loop().run_in_executor(
                        None, read_json, url, {"Authorization": "Bearer " + key}, 65536)
                    return api_balance(data)
            except Exception:
                return None
        account_result, api_result = await asyncio.gather(account(), api())
        return dict(account=account_result, api=api_result)

    def close(self):
        if self.pending is not None and not self.pending.done():
            self.pending.cancel()


class Catalogue:
    def __init__(self, parser, url, secondary=None, fallback=None, path=None):
        self.parser, self.url, self.secondary = parser, url, secondary
        self.value, self.expires, self.task = fallback, 0, None
        self.degraded = True
        self.checked = 0
        self.path = Path(path) if path is not None else None
        if self.path is not None:
            try:
                cached, at = load_cache(self.path, parser)
                if cached:
                    self.value, self.checked = cached, int(at*1000)
                    self.expires = time.monotonic() + max(0, min(3600, at+3600-time.time()))
                    self.degraded = self.expires <= time.monotonic()
            except (OSError, ValueError, TypeError, KeyError, AttributeError):
                pass

    def ensure(self):
        if time.monotonic() >= self.expires and (self.task is None or self.task.done()):
            self.task = asyncio.create_task(self.refresh())
        return self.value

    async def refresh(self):
        loop = asyncio.get_running_loop()
        for url in (self.url, self.secondary):
            if url:
                try:
                    payload = await loop.run_in_executor(None, read_json, url, CATALOGUE_HEADERS)
                    value = self.parser(payload)
                    if value:
                        at = time.time()
                        self.checked = int(at*1000)
                        self.value, self.degraded = value, False
                        self.expires = time.monotonic() + 3600
                        if self.path is not None:
                            try:
                                await loop.run_in_executor(None, store_cache, self.path, payload, at)
                            except (OSError, ValueError):
                                pass
                        return
                except (OSError, ValueError, TypeError):
                    continue
        self.degraded = True
        self.checked = int(time.time()*1000)
        self.expires = time.monotonic() + 30

    def close(self):
        if self.task is not None and not self.task.done():
            self.task.cancel()
