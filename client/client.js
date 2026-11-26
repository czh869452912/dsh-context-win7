window.__ModuleLoader__.load({id: "dsh-context-win7", factory: function(require) {
var module = {exports: {}}; var exports = module.exports;
var React = require("react");
var CONTRACT = {
  "package": "dsh-context-win7",
  "face": "host",
  "schemas": [],
  "model": {
    "services": [],
    "events": [],
    "objects": []
  },
  "invocations": [
    {
      "id": "dsh-context-win7#contextWin7.snapshot",
      "service": "contextWin7",
      "namespace": "contextWin7",
      "method": "snapshot",
      "invocation": {
        "kind": "direct"
      },
      "parameters": [
        {
          "name": "session_id",
          "wire": "sessionId",
          "source": "json",
          "codec": {
            "mode": "strict",
            "typeSymbol": "dsh-context-win7#SessionId",
            "schema": {
              "type": "string"
            }
          }
        }
      ],
      "result": {
        "mode": "strict",
        "typeSymbol": "dsh-context-win7#JsonText",
        "schema": {
          "type": "string"
        }
      },
      "cancellation": {
        "parameter": "signal"
      }
    },
    {
      "id": "dsh-context-win7#contextWin7.fleet",
      "service": "contextWin7",
      "namespace": "contextWin7",
      "method": "fleet",
      "invocation": {
        "kind": "direct"
      },
      "parameters": [
        {
          "name": "session_id",
          "wire": "sessionId",
          "source": "json",
          "codec": {
            "mode": "strict",
            "typeSymbol": "dsh-context-win7#SessionId",
            "schema": {
              "type": "string"
            }
          }
        }
      ],
      "result": {
        "mode": "strict",
        "typeSymbol": "dsh-context-win7#JsonText",
        "schema": {
          "type": "string"
        }
      },
      "cancellation": {
        "parameter": "signal"
      }
    },
    {
      "id": "dsh-context-win7#contextWin7.overview",
      "service": "contextWin7",
      "namespace": "contextWin7",
      "method": "overview",
      "invocation": {
        "kind": "direct"
      },
      "parameters": [
        {
          "name": "days",
          "wire": "days",
          "source": "json",
          "codec": {
            "mode": "strict",
            "typeSymbol": "dsh-context-win7#Days",
            "schema": {
              "type": "number"
            }
          }
        }
      ],
      "result": {
        "mode": "strict",
        "typeSymbol": "dsh-context-win7#JsonText",
        "schema": {
          "type": "string"
        }
      },
      "cancellation": {
        "parameter": "signal"
      }
    }
  ]
};
const h = React.createElement;
const ID = CONTRACT.package;
const labels = {
  system: 'System prompt', injected: 'Injected context', user: 'User messages',
  assistant: 'Assistant messages', toolResults: 'Tool results', toolDefinitions: 'Tool definitions',
  uncachedInputTokens: 'Uncached input', cacheReadTokens: 'Cache reads',
  cacheWriteTokens: 'Cache writes', outputTokens: 'Output'
};
const layout = {padding: '16px 20px', overflow: 'auto', height: '100%', boxSizing: 'border-box'};
const contentStyle = {maxWidth: 1100, margin: '0 auto', overflowWrap: 'anywhere'};
const grid = {display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(120px, 1fr))', gap: 10};
const tile = {border: '1px solid currentColor', borderRadius: 8, padding: '8px 12px', minWidth: 0};
const section = {marginTop: 20};
const button = {font: 'inherit', padding: '4px 8px', cursor: 'pointer'};
const format = value => Number(value).toLocaleString();
const stamp = value => new Date(value).toLocaleString();

function useReport(remote, method, value, refresh) {
  const [state, setState] = React.useState({loading: true});
  React.useEffect(() => {
    const abort = new AbortController();
    if (value === undefined) return undefined;
    setState({loading: true});
    async function load() {
      try {
        const reply = await remote[method](value, abort.signal);
        if (!reply.ok) throw new Error(reply.error.message);
        if (!abort.signal.aborted) setState({data: JSON.parse(reply.value)});
      } catch (error) {
        if (!abort.signal.aborted) setState({error: String(error.message || error)});
      }
    }
    void load();
    return () => abort.abort();
  }, [remote, method, value, refresh]);
  return state;
}

function Frame({title, state, refresh, children}) {
  return h('div', {style: layout}, h('div', {style: contentStyle},
    h('header', {style: {display: 'flex', gap: 10, alignItems: 'center', justifyContent: 'space-between', flexWrap: 'wrap'}},
      h('h2', null, title),
      h('button', {type: 'button', style: button, onClick: refresh, disabled: state.loading}, 'Refresh')),
    state.loading ? h('p', {role: 'status'}, 'Loading context…') : null,
    state.error ? h('p', {role: 'alert'}, state.error) : null,
    state.data ? children(state.data) : null));
}

function Tiles({items}) {
  return h('div', {style: grid}, items.map(([name, value]) =>
    h('div', {key: name, style: tile}, h('strong', null, format(value)), h('div', null, name))));
}

function Bars({title, rows}) {
  const max = Math.max(1, ...rows.map(row => row[1]));
  return h('section', {style: section}, h('h3', null, title),
    rows.length ? h('ul', {style: {listStyle: 'none', padding: 0}}, rows.map(([name, value]) =>
      h('li', {key: name, style: {marginBottom: 6, display: 'grid', gap: 8,
        gridTemplateColumns: 'minmax(90px, 1fr) minmax(50px, 2fr) auto', alignItems: 'center'}},
        h('span', null, name), h('meter', {style: {width: '100%'}, min: 0, max, value, 'aria-label': name}),
        h('span', null, format(value))))) : h('p', null, 'No activity recorded.'));
}

function Rows({title, rows, render, empty = 'No events recorded.'}) {
  return h('section', {style: section}, h('h3', null, title),
    rows.length ? h('ul', {style: {margin: 0, padding: '0 0 0 20px'}},
      rows.map(row => h('li', {key: row.seq, style: {marginBottom: 8}}, render(row)))) : h('p', null, empty));
}

function Dashboard({sessionId, remote}) {
  const [revision, refresh] = React.useReducer(n => n + 1, 0);
  const state = useReport(remote, 'snapshot', sessionId, revision);
  if (!sessionId) return h('p', {style: layout}, 'Open a session to inspect its context.');
  return h(Frame, {title: 'Context', state, refresh}, data => h(React.Fragment, null,
    h('h3', null, data.title),
    h(Tiles, {items: [['Recorded tokens', Object.values(data.usage).reduce((a, b) => a + b, 0)],
      ['Turns', data.turns], ['Tool calls', data.tools], ['Events', data.events],
      ...(data.contextWindow ? [['Context window', data.contextWindow]] : [])]}),
    h(Bars, {title: 'Recorded token usage', rows: Object.entries(data.usage).map(([key, value]) => [labels[key] || key, value])}),
    h(Bars, {title: 'Estimated context composition', rows: Object.entries(data.composition).map(([key, value]) => [labels[key] || key, value])}),
    h(Rows, {title: 'Request timeline', rows: [...data.timeline].reverse(),
      render: row => stamp(row.time) + ' · ' + (row.model || 'Model request') + ' · ' + format(row.tokens) + ' tokens'}),
    h(Bars, {title: 'Tool calls by name', rows: data.toolCounts}),
    h(Bars, {title: 'Skills', rows: data.skillCounts}),
    h(Rows, {title: 'Command executions', rows: data.commands, render: row => stamp(row.time) + ' · ' + row.text}),
    h(Rows, {title: 'Recent events', rows: data.recent,
      render: row => h('details', null, h('summary', null, '#' + row.seq + ' · ' + row.type), h('p', null, row.text || stamp(row.time)))})));
}

function Fleet({sessionId, remote, navigate}) {
  const [revision, refresh] = React.useReducer(n => n + 1, 0);
  const state = useReport(remote, 'fleet', sessionId, revision);
  if (!sessionId) return h('p', {style: layout}, 'Open a session to inspect its Agent family.');
  const relations = {self: 'Current Agent', parent: 'Parent Agent', child: 'Child Agent'};
  return h(Frame, {title: 'Fleet', state, refresh}, data =>
    h('div', {style: grid}, data.map(row => h('div', {key: row.id, style: tile},
      h('strong', null, relations[row.relation]), h('p', null, row.id),
      h('p', null, row.live ? 'Loaded' : 'Stored'),
      row.relation !== 'self' ? h('button', {type: 'button', style: button, onClick: () => navigate(row)}, 'Open session') : null))));
}

function Overview({remote, navigate}) {
  const [days, setDays] = React.useState(7);
  const [search, setSearch] = React.useState('');
  const [revision, refresh] = React.useReducer(n => n + 1, 0);
  const state = useReport(remote, 'overview', days, revision);
  return h(React.Fragment, null,
    h(Frame, {title: 'Context Insights', state: {data: true}, refresh}, () => h(React.Fragment, null,
      h('label', null, 'UTC date range ', h('select', {value: days, onChange: event => setDays(Number(event.target.value))},
        [[1, 'Today'], [7, 'Last 7 days'], [30, 'Last 30 days']].map(([value, label]) =>
          h('option', {key: value, value}, label)))),
      state.loading ? h('p', {role: 'status'}, 'Reading session activity…') : null,
      state.error ? h('p', {role: 'alert'}, state.error) : null,
      state.data ? h(OverviewData, {data: state.data, navigate, search, setSearch}) : null)));
}

function OverviewData({data, navigate, search, setSearch}) {
  const query = search.trim().toLocaleLowerCase();
  const sessions = data.sessions.filter(row => (row.title + ' ' + row.id).toLocaleLowerCase().includes(query));
  return h('div', {style: section},
    h(Tiles, {items: [['Recorded tokens', data.total], ['Active sessions', data.sessions.length]]}),
    data.unavailable ? h('p', null, format(data.unavailable) + ' sessions could not be read.') : null,
    h(Bars, {title: 'Daily activity', rows: data.days.map(row =>
      [new Date(row.day * 86400000).toISOString().slice(0, 10), row.tokens])}),
    h(Bars, {title: 'Tool calls in active sessions', rows: data.tools}),
    h(Bars, {title: 'Skills in active sessions', rows: data.skills}),
    h('h3', null, 'Sessions'),
    h('label', null, 'Filter sessions ', h('input', {type: 'search', value: search, onChange: event => setSearch(event.target.value)})),
    sessions.length ? h('ul', null, sessions.map(row => h('li', {key: row.id, style: {marginBottom: 8}},
      h('button', {type: 'button', style: button, onClick: () => navigate(row)}, row.title),
      ' · ' + stamp(row.time) + ' · ' + format(row.tokens) + ' tokens'))) : h('p', null, 'No matching sessions.'));
}

function Dialog({store, remote}) {
  const sessionId = React.useSyncExternalStore(store.subscribe, store.get);
  const ref = React.useRef(null);
  React.useEffect(() => {
    const dialog = ref.current;
    if (sessionId && dialog && !dialog.open) dialog.showModal();
    if (!sessionId && dialog && dialog.open) dialog.close();
  }, [sessionId]);
  return h('dialog', {ref, 'aria-label': 'Context', onCancel: () => store.set(undefined),
    style: {width: 'min(900px, 92vw)', maxHeight: '85vh', borderRadius: 10, padding: 0}},
    sessionId ? h(React.Fragment, null,
      h('button', {type: 'button', style: {...button, margin: 12}, onClick: () => store.set(undefined)}, 'Close Context'),
      h(Dashboard, {key: sessionId, sessionId, remote})) : null);
}

exports.inject = ['slots', 'remote'];
exports.apply = async function apply(ctx) {
  const descriptors = JSON.parse(JSON.stringify(CONTRACT.invocations));
  for (const row of descriptors) {
    for (const item of [...row.parameters.map(parameter => parameter.codec), row.result]) {
      const type = item.schema.type;
      const parse = value => {
        if (typeof value !== type) throw new Error('Unexpected context remote value');
        return value;
      };
      item.schema = {parse};
      item.create = () => item.schema;
    }
  }
  const unmount = await ctx.remote.$mount({package: CONTRACT.package, descriptors});
  ctx.effect(() => unmount);
  const remote = ctx.get('remote.contextWin7');
  const seat = (options, render) => ctx.slots.inject(options.name, () => ctx.slots.register(options, render));
  const navigate = row => {
    const sessions = ctx.get('sessions');
    const target = row.parent ? sessions?.subagentAddress(row.id) ||
      {parentSessionId: row.parent, childSessionId: row.id, mode: 'unknown'} : row.id;
    ctx.get('uiWorkspace')?.openSession(target);
  };
  seat({name: 'main', key: ID}, () => h(Overview, {remote, navigate}));
  seat({name: 'sidebar.panellist', id: ID, order: 20, label: () => 'Context Insights'}, () => h('span', {'aria-hidden': true}, '▥'));
  seat({name: 'conversation.view', id: ID, order: 20, label: () => 'Context'},
    props => h(Dashboard, {key: props.sessionId, sessionId: props.sessionId, remote}));
  seat({name: 'conversation.view', id: 'context-win7-fleet', order: 30, label: () => 'Fleet'},
    props => h(Fleet, {key: props.sessionId, sessionId: props.sessionId, remote, navigate}));
  ctx.inject(['sidebarRightTabs'], child => {
    child.effect(() => child.get('sidebarRightTabs').register({
      id: ID, kind: ID, title: () => 'Context', guide: [{id: ID, order: 20, title: () => 'Context',
        description: () => 'Inspect the current session context', icon: () => h('span', null, '▥')}]
    }));
    child.slots.inject('sidebar.right.pane.tab', () => child.slots.register(
      {name: 'sidebar.right.pane.tab', key: ID},
      props => h(Dashboard, {key: props.sessionId, sessionId: props.sessionId, remote})));
  });

  let openSession;
  const listeners = new Set();
  const store = {
    get: () => openSession,
    set: value => { openSession = value; listeners.forEach(listener => listener()); },
    subscribe: listener => { listeners.add(listener); return () => listeners.delete(listener); }
  };
  seat({name: 'shell.overlay', id: ID}, () => h(Dialog, {store, remote}));
  ctx.inject(['inputTriggers'], child => {
    function open(session, guard) {
      const scope = child.get('sessions')?.scope(session.sessionId);
      scope?.bail(scope, 'slash/input-consume-token', {guard});
      store.set(session.sessionId);
      return 'handled';
    }
    child.effect(() => child.get('inputTriggers').registerSource({
      trigger: '/', name: ID, order: 1,
      candidates: async (_session, request) => request.position === 'leading' && 'context'.startsWith(request.query.trim().toLowerCase())
        ? [{name: 'context', label: '/context', description: 'Inspect the current session context'}] : [],
      onPick: pick => open(pick.session, {kind: 'span', span: pick.span}),
      matchEnter: async (session, line) => line === '/context'
        ? open(session, {kind: 'bare-token', token: '/context'}) : undefined
    }));
  });
};

return module.exports;
}});
