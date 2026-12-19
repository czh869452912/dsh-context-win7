"""Bridge the r3 list reader to the r3 cache without changing the on-disk format."""
import asyncio
import inspect
import logging

from dsh.core.abort import AbortController
from .timeline import Timeline


def seeded(header):
    return header.get("isSeeded") if isinstance(header, dict) else header.isSeeded


def install_cache_reader(ctx):
    cache = ctx.get("sessionProjectionCache")
    read = getattr(cache, "cachedSnapshot", None)
    title = getattr(cache, "cachedPredecessorTitle", None)
    # Older Harness builds expose (header, inherited_event_count, keys).
    # The rc.3 list reader already calls (header, keys). Only adapt that
    # specific shape. An unknown inherited cut cannot be assumed to be zero.
    if not callable(read) or not callable(title) or not hasattr(cache, "__dict__"):
        return
    if tuple(inspect.signature(read).parameters) != ("header", "inherited_event_count", "keys"):
        return
    methods = {}

    def replace(name, method):
        methods[name] = method, vars(cache).get(name)
        setattr(cache, name, method)

    def cached(header, *args, **kwargs):
        if not kwargs and (not args or len(args) == 1 and isinstance(args[0], (set, frozenset))):
            return None if seeded(header) else read(header, 0, *args)
        return read(header, *args, **kwargs)

    def predecessor(header, *args, **kwargs):
        if not args and not kwargs:
            return None if seeded(header) else title(header, 0)
        return title(header, *args, **kwargs)

    def dispose():
        for name, (method, previous) in methods.items():
            if vars(cache).get(name) is method:
                if previous is None:
                    delattr(cache, name)
                else:
                    setattr(cache, name, previous)

    ctx.disposable(dispose)
    replace("cachedSnapshot", cached)
    replace("cachedPredecessorTitle", predecessor)


async def warm_metadata(ctx, store, signal):
    """Bound startup work to small recent workspace sessions. Never rewrite logs."""
    cache = ctx.get("sessionProjectionCache")
    persistence = ctx.get("sessionPersistence")
    sessions = ctx.get("sessions")
    # Reuse the workspace registry; do not rescan the corpus during boot.
    workspaces = ctx.get("workspaceRegistry").list()
    ids = (sid for group in workspaces for sid in group.sessionIds)
    for _ in range(8):
        identity = next(ids, None)
        if identity is None:
            return
        await asyncio.sleep(0)
        signal.throwIfAborted()
        if sessions.get(identity) is not None:
            continue
        try:
            info = await persistence.stat(identity, dict(signal=signal))
            if not info or info.get("formatStatus") != "current" or info.get("sizeBytes", float("inf")) > 256 * 1024:
                continue
            header = info["header"]
            if seeded(header) or cache.cachedSnapshot(header, {"sessionListMetadata"}) is not None:
                continue
            source = await ctx.get("sessionQuery").observeSession(identity, dict(signal=signal, projectionMode="none"))
            try:
                if source.source != "prepared" or source.revision != info["revision"] or len(source.events) > 2000:
                    continue
                value = await Timeline.prepared(source, signal, store.bounds)
                current = await persistence.stat(identity, dict(signal=signal))
                signal.throwIfAborted()
                if (current and current["revision"] == source.revision and sessions.get(identity) is None
                        and persistence is ctx.get("sessionPersistence")):
                    if identity not in store.details and len(store.details) >= 8:
                        return
                    value.revision = source.revision
                    store.remember_prepared(source, value, persistence)
                    cache.coldSnapshot(source.header, source.inheritedEventCount, source.events)
            finally:
                source.dispose()
        except Exception:
            signal.throwIfAborted()
            logging.getLogger(__name__).debug("Session metadata unavailable", exc_info=True)


def mount_session_cache(ctx, store):
    install_cache_reader(ctx)
    controller = AbortController()
    task = None

    def start():
        nonlocal task
        task = asyncio.create_task(warm_metadata(ctx, store, controller.signal))

    ready = ctx.get("appReady")
    if ready is not None:
        ctx.disposable(ready.onReady(start))
    else:
        start()

    async def dispose():
        controller.abort()
        if task is None:
            return
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    ctx.disposable(dispose)
