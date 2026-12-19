// Exercise the compatibility entry in a separate browser-like realm.
const {strict: assert} = require('node:assert');
const {readFileSync} = require('node:fs');
const path = require('node:path');
const {runInNewContext} = require('node:vm');

async function verify() {
  const rows = [], requests = [], reads = [], disposed = [], system = {};
  function load(row) {
    assert.equal(this, loader);
    rows.push(row);
  }
  function create(options) {
    assert.equal(options, system);
    this.mode = 'live';
    this.load = load;
    return system;
  }
  const loader = {mode:'queue', create};
  let hide;
  const window = {__ModuleLoader__:loader, addEventListener(name, callback) {
    assert.equal(name, 'pagehide');
    hide = callback;
  }};
  const fetch = async (url, {method, body, signal}) => {
    assert.equal(url, '/api/dsh-context/attachment');
    assert.equal(method, 'POST');
    const request = JSON.parse(body);
    requests.push({request, signal});
    const value = request.attachmentId === 'valid' ? {mediaType:'image/webp'} : null;
    return {ok:true, json:async () => ({ok:true, value})};
  };
  const code = readFileSync(path.resolve(__dirname, '../python/context_win7/image_ref.js'), 'utf8');
  runInNewContext(code, {window, fetch, AbortController});
  assert.equal(loader.create(system), system);
  assert.equal(loader.create, create);
  const other = {id:'dsh-context-more'}, chunk = {id:'dsh-context', chunk:'client.detail.js'};
  loader.load(other);
  loader.load(chunk);
  assert.equal(rows[0], other);
  assert.equal(rows[1], chunk);

  const conversation = {imageUrl(session, ref) {
    assert.equal(this, conversation);
    reads.push({session, ref});
    return 'blob:verified';
  }};
  const ctx = {
    get(name) { return name === 'uiConversation' ? conversation : system; },
    extend(meta) { return Object.assign(Object.create(this), meta); },
    effect(setup) { disposed.push(setup()); },
  };
  const registration = {id:'dsh-context', factory(externals) {
    assert.equal(externals, system);
    return {apply(local, config) {
      assert.equal(config, system);
      assert.equal(local.get('connection'), system);
      return local.get('uiConversation');
    }};
  }};
  for (let pass = 0; pass < 2; pass++) {
    loader.load(registration);
    const scoped = rows.at(-1).factory(system).apply(ctx, system);
    assert.equal(ctx.get('uiConversation'), conversation);
    assert.notEqual(scoped, conversation);
    const ref = Object.freeze({attachmentId:'valid', width:9, height:7, bytes:302});
    assert.equal(await scoped.imageUrl('session', ref), 'blob:verified');
    const request = requests.at(-1);
    assert.deepEqual(request.request, {sessionId:'session', attachmentId:'valid', part:'imageRef'});
    assert.deepEqual({...reads.at(-1).ref}, {...ref, mediaType:'image/webp'});
    const full = {...ref, mediaType:'image/png'};
    assert.equal(await scoped.imageUrl('session', full), 'blob:verified');
    assert.equal(requests.at(-1), request);
    assert.equal(reads.at(-1).ref, full);
    await assert.rejects(scoped.imageUrl('session', {attachmentId:'other'}), /unavailable/);
    assert.equal(reads.at(-1).ref, full);
    disposed.pop()();
    assert.equal(request.signal.aborted, true);
  }
  hide({persisted:true});
  assert.notEqual(loader.load, load);
  hide({persisted:false});
  assert.equal(loader.load, load);
  console.log('PASS scoped image references, missing and full refs, re-registration and disposal');
}

verify().catch(error => {console.error(error); process.exitCode = 1;});
