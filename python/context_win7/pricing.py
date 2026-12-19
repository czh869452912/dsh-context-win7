"""Models.dev matching and billing buckets for the upstream Host contract."""
from collections import Counter, OrderedDict
from datetime import datetime, timedelta
import math
import re


ALIASES = dict(zip(
    "deepseek-official deepseek-account kimi-coding minimax-cn zai-coding-cn claude codex fireworks together vercel-ai-gateway kimi-code-plan-global kimi-code-plan-cn zai-coding-plan zhipuai-coding-plan xiaomi-token-plan-ams xiaomi-token-plan-cn xiaomi-token-plan-sgp minimax-coding-plan minimax-cn-coding-plan".split(),
    "deepseek deepseek moonshotai minimax zhipuai anthropic openai fireworks-ai togetherai vercel moonshotai moonshotai-cn zai zhipuai xiaomi xiaomi xiaomi minimax minimax-cn".split()))
FAMILIES = dict(zip(
    "codestral- pixtral- nemotron- deepseek- minimax- mimo- command- gemini- gemma- claude- llama- mistral- grok- kimi- glm- gpt- o1- o3- o4- qwen".split(),
    "mistral mistral nvidia deepseek minimax xiaomi cohere google google anthropic meta mistral xai moonshotai zhipuai openai openai openai openai alibaba".split()))
UNSAFE = {"__proto__", "prototype", "constructor"}
PLAN = re.compile(r"(?:^|-)(?:coding|code|token)-plan(?:-|$)", re.I)
PREFIXES = re.compile(r"^(?:accounts/fireworks/(?:models|routers)/|workers-ai/|@cf/|hf:|global\.|us\.|eu\.|apac\.)")
SUFFIX = re.compile(r"(?:@default|@\d{8}|-v\d+(?::\d+)?|:\d+|-\d{8}|-\d{6}|-latest)$")


def normalize(value):
    result = value.strip().lower()
    while PREFIXES.match(result):
        result = PREFIXES.sub("", result)
    while SUFFIX.search(result):
        result = SUFFIX.sub("", result)
    result = re.sub(r"v(\d+)p(\d+)", r"v\1-\2", result)
    return re.sub(r"[-._]+", "-", result).strip("-")


def tails(value):
    parts = [item for item in re.split("[-/]+", value) if item]
    return {"-".join(parts[i:]) for i in range(1, len(parts))}


def org(value):
    return value.partition("/")[0].lower() if "/" in value else ""


def number(value):
    return type(value) in (float, int) and 0 <= value <= 1e9


class PriceBook(dict):
    def __init__(self):
        super().__init__()
        self.results = OrderedDict()

    def resolve(self, provider, model):
        key = provider, model
        if key not in self.results:
            self.results[key] = lookup(self, provider, model)
        self.results.move_to_end(key)
        if len(self.results) > 4096:
            self.results.popitem(last=False)
        return self.results[key]


def price_book(payload):
    book = PriceBook()
    if not isinstance(payload, dict):
        return book
    for provider, metadata in payload.items():
        if provider in UNSAFE or PLAN.search(provider) or not isinstance(metadata, dict):
            continue
        models = metadata.get("models")
        if not isinstance(models, dict):
            continue
        branch = {}
        for model, record in models.items():
            cost = record.get("cost") if isinstance(record, dict) else None
            if model in UNSAFE or not isinstance(cost, dict):
                continue
            miss, out = cost.get("input"), cost.get("output")
            if not number(miss) or not number(out):
                continue
            hit, write = cost.get("cache_read"), cost.get("cache_write")
            rate = dict(miss=miss, out=out, hit=hit if number(hit) else miss,
                        write=write if number(write) else miss)
            canonical = record.get("canonical_model_id")
            branch[model] = (rate, canonical if isinstance(canonical, str) else "")
        if branch:
            book[provider] = branch
    return book


def pick(candidates, via, confidence):
    distinct = []
    for provider, (rate, canonical) in candidates:
        if any(pid == provider and all(math.isclose(rate[k], other[k], rel_tol=1e-9, abs_tol=1e-9)
                                      for k in rate) for pid, (other, _) in distinct):
            continue
        distinct.append((provider, (rate, canonical)))
    if not distinct:
        return None
    rate, canonical = distinct[0][1]
    if any(any(not math.isclose(rate[k], other[k], rel_tol=1e-9, abs_tol=1e-9) for k in rate)
           for _, (other, _) in distinct[1:]):
        return dict(reason="ambiguous", candidates=len(distinct))
    face = dict(rate=rate, via=via, confidence=confidence)
    if canonical:
        face["canonical"] = canonical
    return face


def lookup(book, provider, model):
    def branch_lookup(pid, target, bare=True):
        branch = book.get(pid, {})
        choices = dict.fromkeys([target, target.rsplit("/", 1)[-1]] if bare else [target])
        for target in choices:
            lower, simple = target.strip().lower(), normalize(target)
            for via, confidence, predicate in (
                ("direct", "high", lambda name: name.strip().lower() == lower),
                ("branch-suffix", "high", lambda name: lower in tails(name.strip().lower())),
                ("branch-normalized", "medium", lambda name: normalize(name) == simple),
                ("branch-normalized", "medium", lambda name: simple in tails(normalize(name))),
            ):
                found = pick(((pid, value) for name, value in branch.items() if predicate(name)), via, confidence)
                if found:
                    return found
        return None

    if not book:
        return dict(reason="book-unavailable")
    pid = provider if provider in book else ALIASES.get(provider, provider)
    if pid in book:
        result = branch_lookup(pid, model)
        if result:
            return dict(result, via="provider-alias") if pid != provider and "rate" in result else result
        if len({org(canonical) for _, canonical in book[pid].values() if org(canonical)}) <= 1:
            return dict(reason="model-unknown")
    organization = org(model)
    if organization:
        match = branch_lookup(organization, model.rsplit("/", 1)[-1], False)
        if match:
            return dict(match, via="org-branch", confidence="high") if "rate" in match else match
    catalog = []
    for transform in (lambda x: x.strip().lower(), normalize):
        for target in dict.fromkeys([model, model.rsplit("/", 1)[-1]]):
            catalog = [(pid, value) for pid, branch in book.items() for name, value in branch.items()
                       if transform(name) == transform(target)]
            if catalog:
                break
        if catalog:
            break
    labs = {org(canonical) for _, (_, canonical) in catalog if org(canonical)}
    bare = normalize(model.rsplit("/", 1)[-1])
    family = next((vendor for prefix, vendor in FAMILIES.items() if bare.startswith(prefix)), "")
    if labs:
        lab = next(iter(labs)) if len(labs) == 1 else organization if organization in labs else family if family in labs else ""
        if lab:
            match = branch_lookup(lab, model)
            if match and "rate" in match:
                return dict(match, via="canonical-maker", confidence="high")
            if match:
                return match
        if len(labs) > 1:
            return dict(reason="ambiguous", candidates=len(catalog))
    elif family:
        match = branch_lookup(family, model)
        if match:
            return dict(match, via="family", confidence="medium") if "rate" in match else match
    return pick(catalog, "index", "low") or dict(reason="no-entry")


def add_usage(ledger, provider, model, timestamp, usage, multiplier=1):
    if not provider or not model:
        return
    at = datetime.utcfromtimestamp(timestamp / 1000) + timedelta(hours=8)
    peak = ALIASES.get(provider, provider) != "deepseek" or (at.weekday() < 5 and (9 <= at.hour < 12 or 14 <= at.hour < 18))
    bucket = ledger.setdefault(provider, {}).setdefault(model, {}).setdefault("peak" if peak else "off", Counter())
    bucket.update({dest: multiplier * usage[src] for dest, src in (
        ("uncached", "input"), ("cacheRead", "cacheRead"), ("cacheWrite", "cacheWrite"), ("output", "output"))})
    if multiplier < 0 and not any(bucket.values()):
        periods = ledger[provider][model]
        del periods["peak" if peak else "off"]
        if not periods:
            del ledger[provider][model]
        if not ledger[provider]:
            del ledger[provider]


def cost_read(book, *ledgers):
    total, faces, misses = None, {}, {}
    if not book:
        return dict(usd=None, ready=False)
    for ledger in ledgers:
        for provider, models in ledger.items():
            for model, periods in models.items():
                identity = provider, model
                face = faces.get(identity) or misses.get(identity)
                if face is None:
                    resolution = book.resolve(provider, model) if isinstance(book, PriceBook) else lookup(book, provider, model)
                    face = dict(resolution, provider=provider, model=model)
                    (faces if "rate" in face else misses)[identity] = face
                rate = face.get("rate")
                if rate is None:
                    continue
                for period, tokens in periods.items():
                    value = sum(tokens[field]*rate[key] for field, key in (
                        ("uncached", "miss"), ("cacheRead", "hit"), ("cacheWrite", "write"), ("output", "out"))) / 1000000
                    if period == "peak" and ALIASES.get(provider, provider) == "deepseek":
                        value *= 2
                    total = (total or 0) + value
    result = dict(usd=total, ready=True)
    if faces:
        result["faces"] = list(faces.values())
    if misses:
        result["misses"] = list(misses.values())
    return result
