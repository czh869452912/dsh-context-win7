// Development only. Compare host_smoke's synthetic session with the pinned
// dsh-context TypeScript implementation and the Harness rc.3 message reader.
const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const {resolve, join} = require('node:path');
const args = process.argv.slice(2);
if (args.length !== 5) throw new Error('Expected <host> <upstream source> <smoke workspace> <esbuild dir> <zod dir>');
const [host, source, workspace, builder, zod] = args.map(arg => resolve(arg));
const read = (root, name) => JSON.parse(readFileSync(join(root, name), 'utf8'));
const upstream = read(source, 'package.json');
const local = read(resolve(__dirname, '..'), 'package.json');
assert.equal(upstream.name, 'dsh-context');
assert.equal(upstream.version, local.version.split('+')[0]);
const ref = join(host, 'reference');
const receipt = read(host, 'scripts/frontend-inputs.json');
assert.equal(receipt.target_upstream, local.dsh.webArtifacts.targetUpstream);
const {outputFiles} = require(builder).buildSync({
  write:false, bundle:true, platform:'node', target:'node22', format:'esm',
  alias:{
    zod:join(zod, 'index.js'),
    '@deepseek-ai/dsh-session':join(ref, 'packages/core/session/src/surface.ts'),
    '@deepseek-ai/dsh-brand':join(ref, 'packages/util/brand/src/index.ts'),
    '@deepseek-ai/schemastery':join(ref, 'vendor/schemastery/src/index.ts'),
    '@deepseek-ai/cosmokit':join(ref, 'vendor/cosmokit/src/index.ts'),
  },
  stdin:{
    resolveDir:join(source, 'src/host'), loader:'ts',
    contents:`
      import {applyTimeline} from './fold';
      import {buildTimelineDetail} from './foldWire';
      import {createTimelineState} from './foldState';
      import {createContextActivityDefinition} from './activity';
      import {DEFAULT_BOUNDS} from './config';
      export function fold(events) {
        const activity=createContextActivityDefinition();
        let state=createTimelineState(), days=activity.init();
        for (const event of events) {
          state=applyTimeline(state,event,DEFAULT_BOUNDS);
          days=activity.apply(days,event);
        }
        return {detail:buildTimelineDetail(state,DEFAULT_BOUNDS), activity:activity.wire.view(days)};
      }`,
  },
});

async function compare() {
  const {fold} = await import('data:text/javascript;base64,' + Buffer.from(outputFiles[0].contents).toString('base64'));
  const events = read(workspace, 'events.json');
  const expected = JSON.parse(JSON.stringify(fold(events)));
  const actual = {detail:read(workspace, 'detail-fresh.json'), activity:read(workspace, 'activity-fresh.json')};
  // buildTimelineDetail has no external catalogue. The integration harness
  // checks this read separately with an injected deterministic price table.
  delete actual.detail.head.costRead;
  assert.deepEqual(actual, expected);
  console.log('PASS upstream', upstream.version, 'timeline detail and activity', JSON.stringify({
    events:events.length, turns:actual.detail.head.counts.turns, rev:actual.detail.rev,
  }));
}
compare().catch(error => {console.error(error.message); process.exitCode = 1;});
