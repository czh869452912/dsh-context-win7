// dsh-context 0.97 drops mediaType in imageRefOf(). rc.3 requires it even
// for thumbnails that have never been loaded by the virtualized transcript.
(() => {
  'use strict';
  const loader = window.__ModuleLoader__;
  if (loader?.mode !== 'queue') return;

  async function complete(sessionId, ref, signal) {
    if (!ref?.attachmentId || ref.mediaType !== undefined) return ref;
    const response = await fetch('/api/dsh-context/attachment', {
      method: 'POST', headers: {'content-type': 'application/json'}, signal,
      body: JSON.stringify({sessionId, attachmentId: ref.attachmentId, part: 'imageRef'}),
    });
    const reply = response.ok && await response.json();
    if (!reply?.ok || !reply.value?.mediaType) throw Error('Image reference unavailable');
    return {...ref, mediaType: reply.value.mediaType};
  }

  function withReferences(plugin) {
    return {...plugin, apply(ctx, ...args) {
      const controller = new AbortController();
      ctx.effect(() => () => controller.abort(), 'dsh-context: image references');
      // Scope the view to this plugin. uiConversation still owns the URL
      // cache and the normal Session service reads and validates the bytes.
      const scoped = ctx.extend({get(name, ...options) {
        const service = ctx.get(name, ...options);
        if (name !== 'uiConversation' || typeof service?.imageUrl !== 'function') return service;
        return Object.create(service, {imageUrl: {async value(sessionId, ref) {
          return service.imageUrl(sessionId, await complete(sessionId, ref, controller.signal));
        }}});
      }});
      return plugin.apply(scoped, ...args);
    }};
  }

  // create() installs the live registration sink before application modules
  // arrive. Match only this entry, including registration after HMR.
  const create = loader.create;
  loader.create = function (...args) {
    loader.create = create;
    const system = create.apply(this, args);
    const load = loader.load;
    function register(row) {
      if (row.id === 'dsh-context' && row.chunk === undefined) {
        const factory = row.factory;
        row = {...row, factory: require => withReferences(factory(require))};
      }
      return load.call(this, row);
    }
    loader.load = register;
    window.addEventListener('pagehide', event => {
      if (!event.persisted && loader.load === register) loader.load = load;
    });
    return system;
  };
})();
