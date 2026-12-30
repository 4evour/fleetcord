import { test } from 'node:test'
import assert from 'node:assert/strict'
import { EventEmitter } from 'node:events'
import { appendFileSync, existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { dirname, join } from 'node:path'

import { apply, archiveHoursFromEnv, BRIEFING_VERSION, assistantMessageText, CLAIMED_NOTIFY_STATES, completionNoticeText, decideTurnEnd, DEFAULT_ARCHIVE_HOURS, DEFAULT_MODEL_BALANCER_PROVIDERS, drainRelayQueue, drainSpawnQueue, MAX_WAKE_ATTEMPTS, modelBalancerConfigFile, notifyKeyClaimed, parseFleetReports, readPendingSummary, readTurnEndStats, retryPendingWakes, turnEndDelivery, turnEndDiagnosticPaths, upsertFleetReports, waitForSessionCompletion } from '../lib/index.js'

/** Minimal fake of the host's route registration + effect disposal. */
function createHarness(options = {}) {
  const routes = new Map()
  const disposers = []
  const listeners = new Map()
  const ctx = {
    agents: options.agents,
    effect(callback) {
      const dispose = callback()
      if (typeof dispose === 'function') disposers.push(dispose)
    },
    // `inject(['agents'], cb)` only nests when the host composition has agents.
    inject(services, callback) {
      if (services.includes('agents') && options.agents !== undefined) callback(ctx)
    },
    // `withoutOn` models a host composition without the session event feed.
    ...(options.withoutOn ? {} : {
      on(event, listener) {
        const list = listeners.get(event) ?? []
        list.push(listener)
        listeners.set(event, list)
        return () => {
          const current = listeners.get(event) ?? []
          listeners.set(event, current.filter((candidate) => candidate !== listener))
        }
      },
    }),
    webServer: {
      register(route) {
        routes.set(route.path, route)
        return () => { routes.delete(route.path) }
      },
    },
  }
  apply(ctx)
  return {
    routes,
    route(path) {
      const found = routes.get(path)
      assert.ok(found !== undefined, 'route registered: ' + path)
      return found
    },
    emit(event, ...args) {
      for (const listener of listeners.get(event) ?? []) listener(...args)
    },
    dispose() {
      for (const dispose of disposers) dispose()
      disposers.length = 0
    },
  }
}

/** Drive one registered route with a fake req/res pair. */
async function callRoute(route, options = {}) {
  const emitter = new EventEmitter()
  const request = {
    method: options.method ?? 'GET',
    url: route.path,
    headers: options.headers ?? {},
    on: (event, listener) => { emitter.on(event, listener) },
  }
  let settle
  const responded = new Promise((resolve) => { settle = resolve })
  const response = {
    statusCode: 0,
    headers: {},
    writeHead(status, headers) {
      this.statusCode = status
      Object.assign(this.headers, headers ?? {})
    },
    end(payload) {
      settle({ status: this.statusCode, headers: { ...this.headers }, text: payload === undefined ? '' : String(payload) })
    },
  }
  const handled = Promise.resolve(route.handler(request, response)).catch(() => undefined)
  if (options.body !== undefined) emitter.emit('data', Buffer.from(options.body))
  emitter.emit('end')
  await handled
  const result = await responded
  let json
  try { json = JSON.parse(result.text) } catch { json = undefined }
  return { ...result, json }
}

async function withHome(t, run) {
  const home = mkdtempSync(join(tmpdir(), 'dsh-fleet-test-'))
  process.env.DSH_HOME = home
  t.after(() => { rmSync(home, { recursive: true, force: true }) })
  const harness = createHarness()
  t.after(() => { harness.dispose() })
  await run(harness, home)
}

async function withAgents(t, agents, run) {
  const home = mkdtempSync(join(tmpdir(), 'dsh-fleet-test-'))
  process.env.DSH_HOME = home
  t.after(() => { rmSync(home, { recursive: true, force: true }) })
  const harness = createHarness({ agents })
  t.after(() => { harness.dispose() })
  await run(harness, home)
}

test('every fleet route declares the host-enforced required auth policy', async (t) => {
  process.env.DSH_HOME = mkdtempSync(join(tmpdir(), 'dsh-fleet-test-'))
  t.after(() => { rmSync(process.env.DSH_HOME, { recursive: true, force: true }) })
  const harness = createHarness()
  t.after(() => { harness.dispose() })
  const routes = [...harness.routes.values()]
  assert.ok(routes.length >= 4)
  for (const route of routes) assert.equal(route.auth, 'required', route.path + ' requires host authentication')
})

test('state GET returns defaults plus the briefing version', async (t) => {
  await withHome(t, async (harness) => {
    const result = await callRoute(harness.route('/fleet/api/state'))
    assert.equal(result.status, 200)
    assert.equal(result.json.ok, true)
    assert.equal(result.json.state.commanderSessionId, null)
    assert.deepEqual(result.json.state.briefings, {})
    assert.equal(result.json.briefingVersion, BRIEFING_VERSION)
    assert.equal(typeof result.json.briefingVersion, 'string')
    assert.equal(result.json.briefingVersion.length, 16)
  })
})

test('state POST merges the commander pointer and persists it', async (t) => {
  await withHome(t, async (harness, home) => {
    const post = await callRoute(harness.route('/fleet/api/state'), {
      method: 'POST',
      body: JSON.stringify({ commanderSessionId: 'session-a' }),
    })
    assert.equal(post.status, 200)
    assert.equal(post.json.state.commanderSessionId, 'session-a')
    const get = await callRoute(harness.route('/fleet/api/state'))
    assert.equal(get.json.state.commanderSessionId, 'session-a')
    const onDisk = JSON.parse(readFileSync(join(home, 'dsh-fleet', 'state.json'), 'utf8'))
    assert.equal(onDisk.commanderSessionId, 'session-a')
  })
})

test('state POST round-trips fleetd report fields instead of dropping them', async (t) => {
  await withHome(t, async (harness) => {
    const task = {
      id: 'T20',
      title: 'T20 状态字段保留',
      workspace: 'D:/work/t20',
      workerSessionId: 'session-worker',
      status: 'running',
      round: 1,
      updatedAt: '2026-11-28T01:00:00.000Z',
      source: 'fleetd-report',
      reportedAt: '2026-11-28T01:02:03.000Z',
      note: '等待复核',
      evidence: ['log://t20/1', { kind: 'sha', value: 'abc123' }],
      acceptance: { passed: 2, failed: 1 },
      futureField: { nested: [1, 2, 3] },
    }
    const post = await callRoute(harness.route('/fleet/api/state'), {
      method: 'POST',
      body: JSON.stringify({ tasks: [task] }),
    })
    assert.equal(post.status, 200)
    const saved = post.json.state.tasks[0]
    assert.equal(saved.source, 'fleetd-report')
    assert.equal(saved.reportedAt, '2026-11-28T01:02:03.000Z')
    assert.equal(saved.note, '等待复核')
    assert.deepEqual(saved.evidence, ['log://t20/1', { kind: 'sha', value: 'abc123' }])
    assert.deepEqual(saved.futureField, { nested: [1, 2, 3] })
    assert.deepEqual(saved.acceptance, { passed: 2, failed: 1 })
    const get = await callRoute(harness.route('/fleet/api/state'))
    assert.equal(get.status, 200)
    const reloaded = get.json.state.tasks[0]
    assert.equal(reloaded.source, 'fleetd-report')
    assert.equal(reloaded.note, '等待复核')
    assert.deepEqual(reloaded.evidence, ['log://t20/1', { kind: 'sha', value: 'abc123' }])
    assert.deepEqual(reloaded.futureField, { nested: [1, 2, 3] })
  })
})

test('state POST keeps a worker bound with the other session id spelling', async (t) => {
  await withHome(t, async (harness, home) => {
    const bare = 'aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee'
    mkdirSync(join(home, 'sessions', 'ws-1', bare), { recursive: true })
    const post = await callRoute(harness.route('/fleet/api/state'), {
      method: 'POST',
      body: JSON.stringify({
        tasks: [{
          id: 't16',
          title: 'T16 任务',
          status: 'running',
          workerSessionId: 'session-' + bare,
          reporterSessionId: 'session-reporter',
        }],
      }),
    })
    assert.equal(post.status, 200)
    assert.equal(post.json.state.tasks[0].workerSessionId, 'session-' + bare, 'a bare directory matches its session- spelling')
  })
})

test('state POST clears a worker that binds the reporter under the other id spelling', async (t) => {
  await withHome(t, async (harness, home) => {
    const bare = 'bbbbbbbb-cccc-dddd-eeee-ffffffffffff'
    mkdirSync(join(home, 'sessions', 'ws-1', bare), { recursive: true })
    const post = await callRoute(harness.route('/fleet/api/state'), {
      method: 'POST',
      body: JSON.stringify({
        tasks: [{
          id: 't16',
          title: 'T16 任务',
          status: 'running',
          workerSessionId: 'session-' + bare,
          reporterSessionId: bare,
        }],
      }),
    })
    assert.equal(post.status, 200)
    assert.equal(post.json.state.tasks[0].workerSessionId, '', 'a self-binding must not survive in another spelling')
  })
})

test('state POST keeps bindings when the session scan is incomplete', async (t) => {
  await withHome(t, async (harness, home) => {
    writeFileSync(join(home, 'sessions'), 'not a directory')
    const post = await callRoute(harness.route('/fleet/api/state'), {
      method: 'POST',
      body: JSON.stringify({
        tasks: [{
          id: 't16',
          title: 'T16 任务',
          status: 'running',
          workerSessionId: 'session-worker',
          reporterSessionId: 'session-reporter',
        }],
      }),
    })
    assert.equal(post.status, 200)
    assert.equal(post.json.state.tasks[0].workerSessionId, 'session-worker', 'a failed scan must not clear stored bindings')
  })
})

test('state POST clears bindings when the session directories are readable but empty', async (t) => {
  await withHome(t, async (harness, home) => {
    mkdirSync(join(home, 'sessions', 'ws-1'), { recursive: true })
    const post = await callRoute(harness.route('/fleet/api/state'), {
      method: 'POST',
      body: JSON.stringify({
        tasks: [{
          id: 't16',
          title: 'T16 任务',
          status: 'running',
          workerSessionId: 'session-gone',
          reporterSessionId: 'session-reporter',
        }],
      }),
    })
    assert.equal(post.status, 200)
    assert.equal(post.json.state.tasks[0].workerSessionId, '', 'an empty scan means the worker Session is gone')
  })
})

test('state POST keeps a worker when the task carries no reporter', async (t) => {
  await withHome(t, async (harness, home) => {
    const bare = 'cccccccc-dddd-eeee-ffff-000000000000'
    mkdirSync(join(home, 'sessions', 'ws-1', bare), { recursive: true })
    const post = await callRoute(harness.route('/fleet/api/state'), {
      method: 'POST',
      body: JSON.stringify({
        tasks: [{ id: 't16', title: 'T16 任务', status: 'running', workerSessionId: 'session-' + bare }],
      }),
    })
    assert.equal(post.status, 200, 'a missing reporterSessionId must not fail the POST')
    assert.equal(post.json.state.tasks[0].workerSessionId, 'session-' + bare)
  })
})

test('state POST re-scans sessions instead of trusting an earlier scan', async (t) => {
  await withHome(t, async (harness, home) => {
    const seen = 'dddddddd-eeee-ffff-0000-111111111111'
    mkdirSync(join(home, 'sessions', 'ws-1', seen), { recursive: true })
    // A first POST with a known Session makes the old 5s cache non-empty.
    const prime = await callRoute(harness.route('/fleet/api/state'), {
      method: 'POST',
      body: JSON.stringify({
        tasks: [{
          id: 't15',
          title: 'T15 任务',
          status: 'running',
          workerSessionId: 'session-' + seen,
          reporterSessionId: 'session-reporter',
        }],
      }),
    })
    assert.equal(prime.json.state.tasks[0].workerSessionId, 'session-' + seen)
    const fresh = 'eeeeeeee-ffff-0000-1111-222222222222'
    mkdirSync(join(home, 'sessions', 'ws-1', fresh), { recursive: true })
    const post = await callRoute(harness.route('/fleet/api/state'), {
      method: 'POST',
      body: JSON.stringify({
        tasks: [{
          id: 't16',
          title: 'T16 任务',
          status: 'running',
          workerSessionId: 'session-' + fresh,
          reporterSessionId: 'session-reporter',
        }],
      }),
    })
    assert.equal(post.status, 200)
    assert.equal(post.json.state.tasks[0].workerSessionId, 'session-' + fresh, 'a Session created after the last scan must be recognized')
  })
})

test('state POST rejects invalid JSON with 400 and no parser internals', async (t) => {
  await withHome(t, async (harness) => {
    const result = await callRoute(harness.route('/fleet/api/state'), { method: 'POST', body: '{not json' })
    assert.equal(result.status, 400)
    assert.equal(result.json.error, 'invalid JSON body')
    assert.doesNotMatch(result.text, /Unexpected token|JSON\.parse/)
  })
})

test('state POST rejects a non-object body with 400', async (t) => {
  await withHome(t, async (harness) => {
    const result = await callRoute(harness.route('/fleet/api/state'), { method: 'POST', body: '[]' })
    assert.equal(result.status, 400)
    assert.equal(result.json.error, 'JSON body must be an object')
  })
})

test('state POST rejects an oversized body with 413', async (t) => {
  await withHome(t, async (harness) => {
    const result = await callRoute(harness.route('/fleet/api/state'), {
      method: 'POST',
      body: 'x'.repeat(512 * 1024 + 1),
    })
    assert.equal(result.status, 413)
    assert.equal(result.json.error, 'request body too large')
  })
})

test('a state POST during an async injection keeps both the commander and the record', async (t) => {
  const agents = {
    get: () => ({
      agent: {
        inject: async () => { await new Promise((resolve) => setTimeout(resolve, 40)) },
      },
    }),
  }
  await withAgents(t, agents, async (harness) => {
    const slow = callRoute(harness.route('/fleet/api/briefing'), {
      method: 'POST',
      body: JSON.stringify({ sessionId: 'session-a' }),
    })
    await new Promise((resolve) => setTimeout(resolve, 5))
    const statePost = await callRoute(harness.route('/fleet/api/state'), {
      method: 'POST',
      body: JSON.stringify({ commanderSessionId: 'session-commander' }),
    })
    assert.equal(statePost.status, 200)
    const briefing = await slow
    assert.equal(briefing.status, 200)

    const state = await callRoute(harness.route('/fleet/api/state'))
    assert.equal(state.json.state.commanderSessionId, 'session-commander', 'state POST must survive the async inject write')
    assert.equal(state.json.state.briefings['session-a'].version, BRIEFING_VERSION, 'injection record must survive the state POST')
  })
})

test('concurrent briefings for two sessions both persist their records', async (t) => {
  const agents = {
    get: () => ({
      agent: {
        inject: async () => { await new Promise((resolve) => setTimeout(resolve, 30)) },
      },
    }),
  }
  await withAgents(t, agents, async (harness) => {
    const post = (sessionId) => callRoute(harness.route('/fleet/api/briefing'), {
      method: 'POST',
      body: JSON.stringify({ sessionId }),
    })
    const [first, second] = await Promise.all([post('session-a'), post('session-b')])
    assert.equal(first.status, 200)
    assert.equal(second.status, 200)
    const state = await callRoute(harness.route('/fleet/api/state'))
    assert.equal(state.json.state.briefings['session-a'].version, BRIEFING_VERSION)
    assert.equal(state.json.state.briefings['session-b'].version, BRIEFING_VERSION)
  })
})

test('a second concurrent request for the same session is rejected, not double-injected', async (t) => {
  let calls = 0
  const agents = {
    get: () => ({
      agent: {
        inject: async () => { calls += 1; await new Promise((resolve) => setTimeout(resolve, 50)) },
      },
    }),
  }
  await withAgents(t, agents, async (harness) => {
    const post = () => callRoute(harness.route('/fleet/api/briefing'), {
      method: 'POST',
      body: JSON.stringify({ sessionId: 'session-a' }),
    })
    const [first, second] = await Promise.all([post(), post()])
    assert.deepEqual([first.status, second.status].sort(), [200, 409])
    assert.equal(calls, 1, 'same-session concurrent injection must be serialized')
    const state = await callRoute(harness.route('/fleet/api/state'))
    assert.equal(state.json.state.briefings['session-a'].version, BRIEFING_VERSION)
  })
})

test('state route answers 405 for other methods', async (t) => {
  await withHome(t, async (harness) => {
    const result = await callRoute(harness.route('/fleet/api/state'), { method: 'PUT' })
    assert.equal(result.status, 405)
  })
})

test('briefing requires a sessionId', async (t) => {
  await withAgents(t, { get: () => undefined }, async (harness) => {
    const result = await callRoute(harness.route('/fleet/api/briefing'), { method: 'POST', body: '{}' })
    assert.equal(result.status, 400)
    assert.equal(result.json.error, 'sessionId is required')
  })
})

test('briefing rejects invalid JSON with 400, not 500', async (t) => {
  await withAgents(t, { get: () => undefined }, async (harness) => {
    const result = await callRoute(harness.route('/fleet/api/briefing'), { method: 'POST', body: '{oops' })
    assert.equal(result.status, 400)
    assert.equal(result.json.error, 'invalid JSON body')
  })
})

test('briefing returns 409 when no live agent exists for the session', async (t) => {
  await withAgents(t, { get: () => undefined }, async (harness) => {
    const result = await callRoute(harness.route('/fleet/api/briefing'), {
      method: 'POST',
      body: JSON.stringify({ sessionId: 'missing' }),
    })
    assert.equal(result.status, 409)
    assert.match(result.json.error, /no live agent/)
  })
})

test('briefing injects the doc text once and records the version', async (t) => {
  const calls = []
  const agents = {
    get: () => ({ agent: { inject: (input) => { calls.push(input) } } }),
  }
  await withAgents(t, agents, async (harness, home) => {
    const first = await callRoute(harness.route('/fleet/api/briefing'), {
      method: 'POST',
      body: JSON.stringify({ sessionId: 'session-a' }),
    })
    assert.equal(first.status, 200)
    assert.equal(first.json.injected, true)
    assert.equal(first.json.version, BRIEFING_VERSION)
    assert.equal(calls.length, 1)
    const text = calls[0].content[0].text
    // The single-source doc must reach the model: dispatch is fleetd-first now,
    // so the injected text must name fleetd and must not keep Agent Teams as the
    // default dispatch channel.
    assert.match(text, /fleetd/)
    assert.match(text, /派发一律用 fleetd/)
    assert.match(text, /不编造/)
    assert.doesNotMatch(text, /当前派发仍以此为准/)
    assert.doesNotMatch(text, /优先用 subagent \/ Agent Teams/)
    assert.equal(calls[0].source.kind, 'user', 'injected context must use a known user source kind')
    // The inbox replays this payload as a `user/message` event; history validation
    // rejects the session when the message lacks `role: "user"`.
    assert.equal(calls[0].role, 'user', 'injected context must carry the user role its event requires')
    assert.equal(typeof calls[0].id, 'string')
    assert.notEqual(calls[0].id, '')

    const second = await callRoute(harness.route('/fleet/api/briefing'), {
      method: 'POST',
      body: JSON.stringify({ sessionId: 'session-a' }),
    })
    assert.equal(second.status, 200)
    assert.equal(second.json.injected, false)
    assert.equal(second.json.alreadyInjected, true)
    assert.equal(calls.length, 1, 'a recorded session must not be injected twice')

    const onDisk = JSON.parse(readFileSync(join(home, 'dsh-fleet', 'state.json'), 'utf8'))
    assert.equal(onDisk.briefings['session-a'].version, BRIEFING_VERSION)
    assert.equal(typeof onDisk.briefings['session-a'].injectedAt, 'string')
  })
})

test('briefing force:true re-injects the same version (explicit recovery path)', async (t) => {
  const calls = []
  const agents = { get: () => ({ agent: { inject: (input) => { calls.push(input) } } }) }
  await withAgents(t, agents, async (harness) => {
    const post = (body) => callRoute(harness.route('/fleet/api/briefing'), { method: 'POST', body: JSON.stringify(body) })
    const first = await post({ sessionId: 'session-a' })
    assert.equal(first.status, 200)
    assert.equal(first.json.injected, true, 'first injection for a session goes through')
    const duplicate = await post({ sessionId: 'session-a' })
    assert.equal(duplicate.status, 200)
    assert.equal(duplicate.json.injected, false, 'automatic duplicate stays deduplicated')
    const forced = await post({ sessionId: 'session-a', force: true })
    assert.equal(forced.status, 200)
    assert.equal(forced.json.injected, true, 'explicit force re-injects the same version')
    assert.equal(calls.length, 2, 'two real injections: initial + forced')
    assert.notEqual(calls[0].id, calls[1].id)
  })
})

test('a changed briefing version re-injects without force', async (t) => {
  const calls = []
  const agents = { get: () => ({ agent: { inject: (input) => { calls.push(input) } } }) }
  await withAgents(t, agents, async (harness, home) => {
    // The session already received the previous protocol version; the doc has
    // changed since (8aa528d61e8dc229 -> the current BRIEFING_VERSION).
    mkdirSync(join(home, 'dsh-fleet'), { recursive: true })
    writeFileSync(join(home, 'dsh-fleet', 'state.json'), JSON.stringify({
      version: 2,
      commanderSessionId: null,
      briefings: { 'session-a': { version: '8aa528d61e8dc229', injectedAt: '2026-11-29T07:02:59.228Z' } },
      tasks: [],
      hiddenSessions: [],
      updatedAt: '2026-11-29T07:02:59.228Z',
    }))
    const result = await callRoute(harness.route('/fleet/api/briefing'), {
      method: 'POST',
      body: JSON.stringify({ sessionId: 'session-a' }),
    })
    assert.equal(result.status, 200)
    assert.equal(result.json.injected, true, 'a stale version must re-inject, not deduplicate')
    assert.equal(result.json.version, BRIEFING_VERSION)
    assert.equal(calls.length, 1)
    assert.match(calls[0].content[0].text, /派发一律用 fleetd/)
    const onDisk = JSON.parse(readFileSync(join(home, 'dsh-fleet', 'state.json'), 'utf8'))
    assert.equal(onDisk.briefings['session-a'].version, BRIEFING_VERSION)
  })
})

test('briefing ids stay unique across sessions', async (t) => {
  const ids = []
  const agents = { get: () => ({ agent: { inject: (input) => { ids.push(input.id) } } }) }
  await withAgents(t, agents, async (harness) => {
    for (const sessionId of ['session-a', 'session-b']) {
      const result = await callRoute(harness.route('/fleet/api/briefing'), {
        method: 'POST',
        body: JSON.stringify({ sessionId }),
      })
      assert.equal(result.status, 200)
    }
    assert.equal(ids.length, 2)
    assert.notEqual(ids[0], ids[1])
  })
})

test('briefing maps an inject-time conflict to 409', async (t) => {
  const agents = { get: () => ({ agent: { inject: () => { throw new Error('already pending') } } }) }
  await withAgents(t, agents, async (harness) => {
    const result = await callRoute(harness.route('/fleet/api/briefing'), {
      method: 'POST',
      body: JSON.stringify({ sessionId: 'session-a' }),
    })
    assert.equal(result.status, 409)
    assert.match(result.json.error, /already pending/)
  })
})

test('briefing awaits an async inject: rejected means no success record', async (t) => {
  const calls = []
  let fail = false
  const agents = {
    get: () => ({
      agent: {
        inject: async (input) => {
          calls.push(input)
          if (fail) throw new Error('queue rejected')
        },
      },
    }),
  }
  await withAgents(t, agents, async (harness, home) => {
    const post = (force = false) => callRoute(harness.route('/fleet/api/briefing'), {
      method: 'POST',
      body: JSON.stringify(force ? { sessionId: 'session-a', force: true } : { sessionId: 'session-a' }),
    })
    const ok = await post()
    assert.equal(ok.status, 200)
    assert.equal(ok.json.injected, true)
    const firstRecord = JSON.parse(readFileSync(join(home, 'dsh-fleet', 'state.json'), 'utf8'))
    assert.equal(typeof firstRecord.briefings['session-a'].injectedAt, 'string')

    // A failed async inject must not be recorded; the next automatic call retries.
    fail = true
    const failed = await post(true)
    assert.equal(failed.status, 409)
    assert.match(failed.json.error, /queue rejected/)
    const afterFailure = JSON.parse(readFileSync(join(home, 'dsh-fleet', 'state.json'), 'utf8'))
    assert.equal(afterFailure.briefings['session-a'].injectedAt, firstRecord.briefings['session-a'].injectedAt)
    fail = false
    const retried = await post(true)
    assert.equal(retried.status, 200)
    assert.equal(retried.json.injected, true)
    assert.equal(calls.length, 3)
  })
})

test('state POST never drops recorded briefings', async (t) => {
  const agents = { get: () => ({ agent: { inject: () => {} } }) }
  await withAgents(t, agents, async (harness) => {
    await callRoute(harness.route('/fleet/api/briefing'), {
      method: 'POST',
      body: JSON.stringify({ sessionId: 'session-a' }),
    })
    await callRoute(harness.route('/fleet/api/state'), {
      method: 'POST',
      body: JSON.stringify({
        commanderSessionId: 'session-b',
        tasks: [{ id: 'T01', title: '任务一', workspace: '', workerSessionId: '', status: 'running', round: 1, updatedAt: '2026-01-01T00:00:00.000Z' }],
      }),
    })
    const state = await callRoute(harness.route('/fleet/api/state'))
    assert.equal(state.json.state.commanderSessionId, 'session-b')
    assert.equal(state.json.state.tasks.length, 1)
    assert.equal(state.json.state.briefings['session-a'].version, BRIEFING_VERSION)
  })
})

const SAMPLE_REPORT = [
  '**汇报 · T01 修复登录回调 401** · `未通过 · 已自动返工` · 14:35:12',
  '- **结论**：回调仍 401，根因定位到 cookie path 配置。',
  '- **验收**：✅ 复现脚本可稳定触发；❌ 回调成功后仍跳 /login；❌ 缺少回归用例',
  '- **证据**：src/auth/callback.ts +12 −4 · pnpm test 退出码 1 · 第 2 轮',
  '- **下一步**：已把 2 条问题发回 worker（第 3 轮），预计 3 分钟；超时自动换人。',
  '- **会话**：session-worker-1',
].join('\n')

test('parseFleetReports extracts the fixed five-field report plus the worker field', () => {
  const reports = parseFleetReports(SAMPLE_REPORT)
  assert.equal(reports.length, 1)
  const report = reports[0]
  assert.equal(report.taskId, 'T01')
  assert.equal(report.title, '修复登录回调 401')
  assert.equal(report.status, 'rework')
  assert.equal(report.round, 2)
  assert.equal(report.workerSessionId, 'session-worker-1')
  assert.deepEqual(report.acceptance, { passed: 1, failed: 2 })
  assert.match(report.conclusion, /cookie path/)
  assert.match(report.nextStep, /发回 worker/)
  assert.deepEqual(parseFleetReports('普通文本，没有汇报块'), [])
})

test('parseFleetReports tolerates numbered/marker prefixes and failure symbols', () => {
  const text = [
    '**汇报 · T05 修复配置** · `未通过` · 10:00:00',
    '1. **结论**：配置未生效。',
    '2. **验收**：✅ 可复现；✗ 配置仍失败；× 缺少回归',
    '3. **证据**：src/config.ts · 第 4 轮',
  ].join('\n')
  const [report] = parseFleetReports(text)
  assert.equal(report.status, 'rework')
  assert.equal(report.round, 4)
  assert.deepEqual(report.acceptance, { passed: 1, failed: 2 })
})

test('parseFleetReports skips incomplete blocks instead of inventing success', () => {
  const truncated = [
    '**汇报 · T06 半截** · `未通过` · 10:00:00',
    '- **结论**：正在处理。',
  ].join('\n')
  assert.deepEqual(parseFleetReports(truncated), [])
  // A complete block after a truncated one still parses.
  const mixed = truncated + '\n\n' + SAMPLE_REPORT
  assert.equal(parseFleetReports(mixed).length, 1)
})

test('parseFleetReports accepts the prose format (numeric verdict, emoji-free)', () => {
  const text = [
    '**汇报 · T06 3982 证书接口 MR** · `进行中` · 11:39:25',
    '- **验收**：4 项通过，1 项未过',
    '- **证据**：job 789860 第 4 轮',
    '- **下一步**：盯终态',
    '- **会话**：session-00000000-0000-0000-0000-000000000000',
  ].join('\n')
  const [report] = parseFleetReports(text)
  assert.equal(report.taskId, 'T06')
  assert.equal(report.title, '3982 证书接口 MR')
  assert.equal(report.status, 'verifying')
  assert.deepEqual(report.acceptance, { passed: 4, failed: 1 })
  assert.equal(report.round, 4)
  assert.equal(report.workerSessionId, 'session-00000000-0000-0000-0000-000000000000')
})

test('parseFleetReports maps 待拍板/失败/返工/未知状态 honestly', () => {
  const block = (statusText) => [
    `**汇报 · T07 收尾** · \`${statusText}\` · 10:00:00`,
    '- **验收**：✅ 构建通过',
  ].join('\n')
  assert.equal(parseFleetReports(block('待拍板'))[0].status, 'needs_decision')
  assert.equal(parseFleetReports(block('需要你决定'))[0].status, 'needs_decision')
  assert.equal(parseFleetReports(block('需要决策'))[0].status, 'needs_decision')
  assert.equal(parseFleetReports(block('失败'))[0].status, 'failed')
  assert.equal(parseFleetReports(block('无法通过'))[0].status, 'failed')
  assert.equal(parseFleetReports(block('未能通过'))[0].status, 'failed')
  assert.equal(parseFleetReports(block('未通过'))[0].status, 'rework')
  assert.equal(parseFleetReports(block('返工中'))[0].status, 'rework')
  assert.equal(parseFleetReports(block('已自动返工'))[0].status, 'rework')
  assert.equal(parseFleetReports(block('已通过'))[0].status, 'passed')
  assert.equal(parseFleetReports(block('已通过 · 无需返工'))[0].status, 'passed')
  assert.equal(parseFleetReports(block('已通过 · 不需要返工'))[0].status, 'passed')
  assert.equal(parseFleetReports(block('已通过 · 无需再次返工'))[0].status, 'passed')
  assert.equal(parseFleetReports(block('已通过 · 不必返工'))[0].status, 'passed')
  assert.equal(parseFleetReports(block('已通过 · 无需按照新的验收规范重新返工'))[0].status, 'passed')
  assert.equal(parseFleetReports(block('已通过 · 无需在合并之前再做一次完整返工'))[0].status, 'passed')
  assert.equal(parseFleetReports(block('无需决策，已通过'))[0].status, 'passed')
  assert.equal(parseFleetReports(block('无需拍板，已完成'))[0].status, 'passed')
  // A contrast word inside one clause must not swallow the second, positive clause.
  assert.equal(parseFleetReports(block('无需返工但需要你决策'))[0].status, 'needs_decision')
  assert.equal(parseFleetReports(block('无需返工需要你决策'))[0].status, 'needs_decision')
  assert.equal(parseFleetReports(block('无需决策需要返工'))[0].status, 'rework')
  assert.equal(parseFleetReports(block('无需决策但需要返工'))[0].status, 'rework')
  assert.equal(parseFleetReports(block('进行中'))[0].status, 'running')
  // v0.2 status vocabulary: 已完成 and 已暂停 must map, not fall back to 执行中.
  assert.equal(parseFleetReports(block('已完成'))[0].status, 'passed')
  assert.equal(parseFleetReports(block('已暂停'))[0].status, 'paused')
})

test('v0.2 numeric verdicts decide passed only for a passed header', () => {
  const block = (statusText) => [
    `**汇报 · T09 收尾** · \`${statusText}\` · 10:00:00`,
    '- **验收**：4 项通过，0 项未过',
    '- **下一步**：无。',
  ].join('\n')
  assert.equal(parseFleetReports(block('已完成'))[0].status, 'passed')
  assert.equal(parseFleetReports(block('已通过'))[0].status, 'passed')
  // A running header must stay running even with an all-pass verdict line.
  assert.equal(parseFleetReports(block('进行中'))[0].status, 'running')
  assert.equal(parseFleetReports(block('待拍板'))[0].status, 'needs_decision')
})

test('v1 state migrates old reporter-as-worker shape but keeps the split shape', async (t) => {
  await withHome(t, async (harness, home) => {
    mkdirSync(join(home, 'dsh-fleet'), { recursive: true })
    writeFileSync(join(home, 'dsh-fleet', 'state.json'), JSON.stringify({
      version: 1,
      commanderSessionId: 'session-commander',
      briefings: {},
      tasks: [
        {
          id: 'T01', title: '旧任务', workspace: 'D:/w', workerSessionId: 'session-commander',
          status: 'rework', round: 2, updatedAt: '2026-01-01T00:00:00.000Z',
          acceptance: { passed: 1, failed: 1 },
        },
        {
          // Shape written by 3625d3b: reporter and a real worker were already split.
          id: 'T02', title: '已拆分', workspace: 'D:/w', workerSessionId: 'session-worker-2',
          reporterSessionId: 'session-commander', status: 'running', round: 1,
          updatedAt: '2026-01-01T00:00:00.000Z',
        },
      ],
      updatedAt: '2026-01-01T00:00:00.000Z',
    }), 'utf8')

    const state = await callRoute(harness.route('/fleet/api/state'))
    assert.equal(state.json.state.version, 2)
    const oldShape = state.json.state.tasks.find((task) => task.id === 'T01')
    const splitShape = state.json.state.tasks.find((task) => task.id === 'T02')
    assert.equal(oldShape.workerSessionId, '', 'the old reporter guess must not stay as worker')
    assert.equal(oldShape.reporterSessionId, 'session-commander')
    assert.deepEqual(oldShape.acceptance, { passed: 1, failed: 1 })
    assert.equal(splitShape.workerSessionId, 'session-worker-2', 'split-shape v1 bindings must survive')
    assert.equal(splitShape.reporterSessionId, 'session-commander')
  })
})

test('parseFleetReports handles multiple blocks and status mapping', () => {
  const text = [
    '**汇报 · T02 补测试** · `已通过 · 无需返工` · 10:00:00',
    '- **结论**：完成。',
    '- **验收**：✅ 全绿',
    '',
    '**汇报 · T03 上线** · `需要你拍板` · 10:05:00',
    '- **结论**：等待授权。',
    '- **验收**：✅ 构建通过',
  ].join('\n')
  const reports = parseFleetReports(text)
  assert.equal(reports.length, 2)
  assert.equal(reports[0].status, 'passed')
  assert.equal(reports[1].status, 'needs_decision')
  const failed = parseFleetReports([
    '**汇报 · T04 迁移** · `失败` · 10:10:00',
    '- **结论**：无法连接。',
    '- **验收**：❌ 连接超时',
  ].join('\n'))
  assert.equal(failed[0].status, 'failed')
  // Evidence without a round must not steal the next-step round.
  const noRound = parseFleetReports([
    '**汇报 · T08 修文档** · `未通过` · 10:15:00',
    '- **验收**：✅ 一版',
    '- **证据**：docs/a.md +1 −1',
    '- **下一步**：下一轮（第 3 轮）继续。',
  ].join('\n'))
  assert.equal(noRound[0].round, undefined)
})

test('assistantMessageText only reads assistant/message text blocks', () => {
  const event = {
    type: 'assistant/message',
    data: { message: { content: [{ type: 'text', text: SAMPLE_REPORT }, { type: 'tool-call', toolName: 'x' }] } },
  }
  assert.match(assistantMessageText(event) ?? '', /T01/)
  assert.equal(assistantMessageText({ type: 'user/message', data: {} }), undefined)
  assert.equal(assistantMessageText({ type: 'assistant/message', data: { message: { content: [] } } }), undefined)
})

test('upsertFleetReports keeps the authoritative worker binding and uses the report round', () => {
  const existing = [{
    id: 'T01', title: '旧标题', workspace: 'D:/w', workerSessionId: 'session-old',
    reporterSessionId: 'session-commander', status: 'running', round: 3, updatedAt: '2026-01-01T00:00:00.000Z',
  }]
  const report = {
    taskId: 'T01', title: '新标题', status: 'passed', round: 2,
    conclusion: '', nextStep: '', acceptance: { passed: 2, failed: 0 },
  }
  const [task] = upsertFleetReports(existing, [report], 'session-commander', '2026-02-02T00:00:00.000Z')
  assert.equal(task.title, '新标题')
  assert.equal(task.status, 'passed')
  assert.equal(task.workspace, 'D:/w')
  assert.equal(task.workerSessionId, 'session-old', 'a report without 会话 must not rebind the worker')
  assert.equal(task.reporterSessionId, 'session-commander')
  assert.equal(task.round, 2)
  assert.deepEqual(task.acceptance, { passed: 2, failed: 0 })

  // Explicit 会话 field binds the worker; the emitter is only the reporter.
  const [bound] = upsertFleetReports([], [{
    taskId: 'T09', title: '派发', status: 'running', round: 1,
    workerSessionId: 'session-worker-9', conclusion: '', nextStep: '',
    acceptance: { passed: 0, failed: 0 },
  }], 'session-commander', '2026-02-02T00:00:00.000Z')
  assert.equal(bound.workerSessionId, 'session-worker-9')
  assert.equal(bound.reporterSessionId, 'session-commander')
})

test('host no longer parses reports from the session feed (the sidecar owns it)', async (t) => {
  await withHome(t, async (harness) => {
    // Parsing moved to tools/fleetd.py parse-reports so rule changes need a
    // sidecar restart, not a DSH restart. The host must stay a pure reader here.
    harness.emit('session/event', { id: 'session-commander' }, {
      type: 'assistant/message',
      data: { message: { content: [{ type: 'text', text: SAMPLE_REPORT }] } },
    })
    await new Promise((resolve) => setTimeout(resolve, 0))
    const state = await callRoute(harness.route('/fleet/api/state'))
    assert.equal(state.json.state.tasks.length, 0, 'the host must not upsert reports; fleetd does')
  })
})

test('out-of-order reports do not roll a task round back (per session)', () => {
  const report = (round, status = 'rework') => ({
    taskId: 'T01', title: '任务', status, round,
    conclusion: '', nextStep: '', acceptance: { passed: 0, failed: 1 },
  })
  let tasks = upsertFleetReports([], [report(2)], 'session-a', '2026-01-01T00:00:00.000Z', 10)
  assert.equal(tasks[0].round, 2)
  tasks = upsertFleetReports(tasks, [report(1)], 'session-a', '2026-01-01T00:00:01.000Z', 5)
  assert.equal(tasks[0].round, 2, 'a stale event from the same reporter must not roll back')
  // A different reporter's seq is not comparable: its report must still apply.
  tasks = upsertFleetReports(tasks, [report(3, 'passed')], 'session-b', '2026-01-01T00:00:02.000Z', 4)
  assert.equal(tasks[0].round, 3)
  assert.equal(tasks[0].status, 'passed')
  assert.equal(tasks[0].reporterSessionId, 'session-b')
  tasks = upsertFleetReports(tasks, [report(4)], 'session-a', '2026-01-01T00:00:03.000Z', 11)
  assert.equal(tasks[0].round, 4)
})

function relayPaths(dir) {
  return {
    queue: join(dir, 'relay-queue.jsonl'),
    log: join(dir, 'relay-log.jsonl'),
    dead: join(dir, 'relay-dead.jsonl'),
  }
}

function readJsonl(path) {
  if (!existsSync(path)) return []
  const text = readFileSync(path, 'utf8').trim()
  return text === '' ? [] : text.split('\n').map((line) => JSON.parse(line))
}

test('file relay keeps undelivered lines, drops delivered ones and dead-letters junk', async (t) => {
  const dir = mkdtempSync(join(tmpdir(), 'dsh-fleet-relay-'))
  t.after(() => { rmSync(dir, { recursive: true, force: true }) })
  const paths = relayPaths(dir)
  writeFileSync(paths.queue, [
    JSON.stringify({ sessionId: 'session-a', text: '  继续第 4 个 blocking  ' }),
    '{not json',
    JSON.stringify({ sessionId: 'session-missing', text: '在吗' }),
  ].join('\n') + '\n', 'utf8')
  const calls = []
  const agents = {
    get: (id) => (id === 'session-a'
      ? { agent: { inject: (input) => { calls.push(input) } } }
      : undefined),
  }
  const delivered = await drainRelayQueue(agents, paths)
  assert.equal(delivered, 1)
  assert.equal(calls.length, 1)
  assert.equal(calls[0].content[0].text, '继续第 4 个 blocking')
  assert.equal(calls[0].role, 'user', 'injected line must carry the user role')
  assert.equal(calls[0].source.kind, 'user')
  // Only the delivered line leaves; the offline target's line stays with a retry count.
  const queued = readJsonl(paths.queue)
  assert.equal(queued.length, 1)
  assert.equal(queued[0].sessionId, 'session-missing')
  assert.equal(queued[0].retry, 1)
  assert.equal(typeof queued[0].lastAttemptAt, 'string')
  assert.equal(existsSync(join(dir, 'relay-queue.processing.jsonl')), false, 'the processed batch is cleaned up')
  const dead = readJsonl(paths.dead)
  assert.equal(dead.length, 1)
  assert.match(dead[0].reason, /invalid json/)
  const log = readJsonl(paths.log)
  assert.equal(log.length, 2)
  assert.equal(log[0].outcome, 'delivered')
  assert.match(log[1].outcome, /no live agent/)
  assert.equal(log[1].retry, 1)
})

test('file relay retries increment, skip before the interval, and end in dead-letter', async (t) => {
  const dir = mkdtempSync(join(tmpdir(), 'dsh-fleet-relay-'))
  t.after(() => { rmSync(dir, { recursive: true, force: true }) })
  const paths = relayPaths(dir)
  const agents = { get: () => undefined }
  const old = new Date(Date.now() - 60_000).toISOString()
  writeFileSync(paths.queue, JSON.stringify({
    sessionId: 'session-missing', text: '重试我', retry: 5, firstAttemptAt: old, lastAttemptAt: old,
  }) + '\n', 'utf8')
  assert.equal(await drainRelayQueue(agents, paths), 0)
  assert.equal(readJsonl(paths.queue)[0].retry, 6, 'a due retry increments the counter')
  // A second drain inside the retry interval must not burn another attempt.
  assert.equal(await drainRelayQueue(agents, paths), 0)
  assert.equal(readJsonl(paths.queue)[0].retry, 6)
  // At the cap the line moves to dead-letter instead of retrying forever.
  writeFileSync(paths.queue, JSON.stringify({
    sessionId: 'session-missing', text: '到顶了', retry: 179, firstAttemptAt: old, lastAttemptAt: old,
  }) + '\n', 'utf8')
  assert.equal(await drainRelayQueue(agents, paths), 0)
  assert.equal(readJsonl(paths.queue).length, 0)
  const dead = readJsonl(paths.dead)
  assert.equal(dead[dead.length - 1].reason, 'retry limit reached')
  assert.equal(dead[dead.length - 1].retry, 180)
  assert.match(readJsonl(paths.log).at(-1).outcome, /dead-letter/)
  // A stale firstAttemptAt past the deadline dead-letters even below the cap.
  writeFileSync(paths.queue, JSON.stringify({
    sessionId: 'session-missing', text: '过期了', retry: 1,
    firstAttemptAt: new Date(Date.now() - 31 * 60_000).toISOString(), lastAttemptAt: old,
  }) + '\n', 'utf8')
  assert.equal(await drainRelayQueue(agents, paths), 0)
  assert.equal(readJsonl(paths.dead).at(-1).reason, 'retry deadline exceeded')
})

test('a line appended while the batch is being delivered is not lost', async (t) => {
  const dir = mkdtempSync(join(tmpdir(), 'dsh-fleet-relay-'))
  t.after(() => { rmSync(dir, { recursive: true, force: true }) })
  const paths = relayPaths(dir)
  writeFileSync(paths.queue, JSON.stringify({ sessionId: 'session-a', text: '第一条' }) + '\n', 'utf8')
  const delivered = []
  const agents = {
    get: (id) => (id === 'session-a'
      ? {
          agent: {
            followup: (input) => {
              delivered.push(input)
              // Simulates fleetd.py appending while the batch is being drained.
              appendFileSync(paths.queue, JSON.stringify({ sessionId: 'session-b', text: '第二条' }) + '\n', 'utf8')
            },
          },
        }
      : undefined),
  }
  assert.equal(await drainRelayQueue(agents, paths), 1)
  const queued = readJsonl(paths.queue)
  assert.equal(queued.length, 1)
  assert.equal(queued[0].sessionId, 'session-b', 'the concurrent append survives the drain')
  // The next tick delivers it normally.
  const agentsB = { get: (id) => (id === 'session-b' ? { agent: { followup: (input) => delivered.push(input) } } : undefined) }
  assert.equal(await drainRelayQueue(agentsB, paths), 1)
  assert.equal(delivered[1].content[0].text, '第二条')
  assert.equal(readJsonl(paths.queue).length, 0)
})

test('a queued line is delivered as soon as its session comes online', async (t) => {
  const dir = mkdtempSync(join(tmpdir(), 'dsh-fleet-relay-'))
  t.after(() => { rmSync(dir, { recursive: true, force: true }) })
  const paths = relayPaths(dir)
  writeFileSync(paths.queue, JSON.stringify({ sessionId: 'session-a', text: '上线后送到' }) + '\n', 'utf8')
  // Offline: the line stays queued with retry=1.
  assert.equal(await drainRelayQueue({ get: () => undefined }, paths), 0)
  assert.equal(readJsonl(paths.queue)[0].retry, 1)
  // The session opens immediately after: the retry interval must not hold it back.
  const calls = []
  const agents = { get: () => ({ agent: { followup: (input) => { calls.push(input) } } }) }
  assert.equal(await drainRelayQueue(agents, paths), 1)
  assert.equal(calls[0].content[0].text, '上线后送到')
  assert.equal(readJsonl(paths.queue).length, 0)
})

test('a live but throwing inject keeps the retry interval instead of burning the budget', async (t) => {
  const dir = mkdtempSync(join(tmpdir(), 'dsh-fleet-relay-'))
  t.after(() => { rmSync(dir, { recursive: true, force: true }) })
  const paths = relayPaths(dir)
  writeFileSync(paths.queue, JSON.stringify({ sessionId: 'session-a', text: '忙时别丢' }) + '\n', 'utf8')
  const agents = { get: () => ({ agent: { followup: () => { throw new Error('already pending') } } }) }
  const realNow = Date.now
  let clock = realNow()
  const startedAt = clock
  Date.now = () => clock
  try {
    assert.equal(await drainRelayQueue(agents, paths), 0)
    assert.equal(readJsonl(paths.queue)[0].retry, 1)
    assert.equal(readJsonl(paths.queue)[0].lastErrorKind, 'inject')
    // A poll tick inside the 10s interval must not burn an attempt.
    clock += 1500
    assert.equal(await drainRelayQueue(agents, paths), 0)
    assert.equal(readJsonl(paths.queue)[0].retry, 1)
    // The next due tick retries exactly once.
    clock += 10_000
    assert.equal(await drainRelayQueue(agents, paths), 0)
    assert.equal(readJsonl(paths.queue)[0].retry, 2)
    // The 180-attempt budget is spent on 10s-spaced retries (~30 min), not on
    // 1.5s poll ticks (~4.5 min). Drive the clock until dead-letter.
    let guard = 0
    while (!existsSync(paths.dead) && guard < 400) {
      guard += 1
      clock += 10_000
      await drainRelayQueue(agents, paths)
    }
    const dead = readJsonl(paths.dead)
    assert.equal(dead.length, 1)
    assert.equal(dead[0].reason, 'retry limit reached')
    assert.equal(dead[0].retry, 180)
    assert.ok(clock - startedAt >= 1_700_000, 'dead-letter after ~30 minutes of retries, not 180 poll ticks')
  } finally {
    Date.now = realNow
  }
})

test('a processing batch left by a crash is delivered instead of being stranded', async (t) => {
  const dir = mkdtempSync(join(tmpdir(), 'dsh-fleet-relay-'))
  t.after(() => { rmSync(dir, { recursive: true, force: true }) })
  const paths = relayPaths(dir)
  writeFileSync(join(dir, 'relay-queue.processing.jsonl'), JSON.stringify({ sessionId: 'session-a', text: '遗留' }) + '\n', 'utf8')
  writeFileSync(paths.queue, JSON.stringify({ sessionId: 'session-a', text: '新写入' }) + '\n', 'utf8')
  const calls = []
  const agents = { get: () => ({ agent: { followup: (input) => { calls.push(input.content[0].text) } } }) }
  assert.equal(await drainRelayQueue(agents, paths), 2)
  assert.deepEqual(calls.sort(), ['新写入', '遗留'])
  assert.equal(existsSync(join(dir, 'relay-queue.processing.jsonl')), false)
  assert.equal(readJsonl(paths.queue).length, 0)
})

test('file relay steers notifications instead of queuing them in next-turn', async (t) => {
  const dir = mkdtempSync(join(tmpdir(), 'dsh-fleet-relay-'))
  t.after(() => { rmSync(dir, { recursive: true, force: true }) })
  const paths = relayPaths(dir)
  writeFileSync(paths.queue, JSON.stringify({
    id: 'fleet-report-t01-r1', sessionId: 'session-a', text: '【Fleet 完成唤醒】T01 第 1 轮回报',
  }) + '\n', 'utf8')
  const calls = []
  const agent = {
    steer: (input) => { calls.push(['steer', input]) },
    followup: (input) => { calls.push(['followup', input]) },
    inject: (input) => { calls.push(['inject', input]) },
  }
  const delivered = await drainRelayQueue({ get: () => ({ agent }) }, paths)
  assert.equal(delivered, 1)
  assert.deepEqual(calls.map(([name]) => name), ['steer'], 'steer (next-step + wake) must win over followup (next-turn)')
  assert.equal(calls[0][1].role, 'user')
  assert.equal(calls[0][1].source.kind, 'user')
  assert.equal(calls[0][1].content[0].text, '【Fleet 完成唤醒】T01 第 1 轮回报')
  assert.equal(readJsonl(paths.queue).length, 0)
  assert.equal(readJsonl(paths.log)[0].outcome, 'delivered')
})

test('file relay falls back to followup when steer is unavailable', async (t) => {
  const dir = mkdtempSync(join(tmpdir(), 'dsh-fleet-relay-'))
  t.after(() => { rmSync(dir, { recursive: true, force: true }) })
  const paths = relayPaths(dir)
  writeFileSync(paths.queue, JSON.stringify({ sessionId: 'session-a', text: '继续' }) + '\n', 'utf8')
  const calls = []
  const agents = {
    get: () => ({
      agent: {
        followup: (input) => { calls.push(['followup', input]) },
        inject: (input) => { calls.push(['inject', input]) },
      },
    }),
  }
  const delivered = await drainRelayQueue(agents, paths)
  assert.equal(delivered, 1)
  assert.deepEqual(calls.map(([name]) => name), ['followup'], 'followup (next-turn + wake) is the fallback without steer')
  assert.equal(calls[0][1].role, 'user')
  assert.equal(calls[0][1].content[0].text, '继续')
})

test('file relay accepts a steer-only agent', async (t) => {
  const dir = mkdtempSync(join(tmpdir(), 'dsh-fleet-relay-'))
  t.after(() => { rmSync(dir, { recursive: true, force: true }) })
  const paths = relayPaths(dir)
  writeFileSync(paths.queue, JSON.stringify({ sessionId: 'session-a', text: '仅 steer' }) + '\n', 'utf8')
  const calls = []
  const agents = { get: () => ({ agent: { steer: (input) => { calls.push(input) } } }) }
  assert.equal(await drainRelayQueue(agents, paths), 1)
  assert.equal(calls.length, 1)
  assert.equal(calls[0].content[0].text, '仅 steer')
})

test('parseFleetReports binds a subagent session id (bare UUID)', () => {
  const text = [
    '**汇报 · T12 子 agent 全量重扫** · `进行中` · 14:50:00',
    '- **验收**：1 项通过，2 项未过',
    '- **下一步**：等它回执',
    '- **会话**：b56c5f75-d91b-41fc-87ca-8d703b5df15e',
  ].join('\n')
  const [report] = parseFleetReports(text)
  assert.equal(report.workerSessionId, 'b56c5f75-d91b-41fc-87ca-8d703b5df15e')
})

test('briefing route answers 405 outside POST', async (t) => {
  await withAgents(t, { get: () => undefined }, async (harness) => {
    const result = await callRoute(harness.route('/fleet/api/briefing'), { method: 'GET' })
    assert.equal(result.status, 405)
  })
})

test('state POST persists sidebar removals and drops junk/duplicates', async (t) => {
  await withHome(t, async (harness, home) => {
    const post = await callRoute(harness.route('/fleet/api/state'), {
      method: 'POST',
      body: JSON.stringify({ hiddenSessions: ['session-a', 'session-a', '', 42, 'session-b'] }),
    })
    assert.equal(post.status, 200)
    assert.deepEqual(post.json.state.hiddenSessions, ['session-a', 'session-b'])
    const get = await callRoute(harness.route('/fleet/api/state'))
    assert.deepEqual(get.json.state.hiddenSessions, ['session-a', 'session-b'])
    const onDisk = JSON.parse(readFileSync(join(home, 'dsh-fleet', 'state.json'), 'utf8'))
    assert.deepEqual(onDisk.hiddenSessions, ['session-a', 'session-b'])
  })
})

test('removing a session never erases tasks, briefings or the commander', async (t) => {
  await withAgents(t, { get: () => ({ agent: { inject: () => {} } }) }, async (harness) => {
    await callRoute(harness.route('/fleet/api/briefing'), {
      method: 'POST',
      body: JSON.stringify({ sessionId: 'session-a' }),
    })
    await callRoute(harness.route('/fleet/api/state'), {
      method: 'POST',
      body: JSON.stringify({ commanderSessionId: 'session-a', hiddenSessions: ['session-b'] }),
    })
    // A later commander change must keep the hidden list (partial merge, not replace).
    await callRoute(harness.route('/fleet/api/state'), {
      method: 'POST',
      body: JSON.stringify({ commanderSessionId: 'session-c' }),
    })
    const state = await callRoute(harness.route('/fleet/api/state'))
    assert.deepEqual(state.json.state.hiddenSessions, ['session-b'])
    assert.equal(state.json.state.commanderSessionId, 'session-c')
    assert.equal(state.json.state.briefings['session-a'].version, BRIEFING_VERSION)
    // 「恢复全部」 is an explicit empty array, not an omission.
    await callRoute(harness.route('/fleet/api/state'), {
      method: 'POST',
      body: JSON.stringify({ hiddenSessions: [] }),
    })
    const restored = await callRoute(harness.route('/fleet/api/state'))
    assert.deepEqual(restored.json.state.hiddenSessions, [])
  })
})

test('relay route answers 405 outside POST', async (t) => {
  await withAgents(t, { get: () => undefined }, async (harness) => {
    const result = await callRoute(harness.route('/fleet/api/relay'), { method: 'GET' })
    assert.equal(result.status, 405)
  })
})

test('relay validates sessionId, text and length', async (t) => {
  await withAgents(t, { get: () => undefined }, async (harness) => {
    const post = (body) => callRoute(harness.route('/fleet/api/relay'), { method: 'POST', body: JSON.stringify(body) })
    assert.equal((await post({})).status, 400)
    assert.equal((await post({ sessionId: 'session-a' })).status, 400)
    assert.equal((await post({ sessionId: 'session-a', text: '   ' })).status, 400)
    const tooLong = await post({ sessionId: 'session-a', text: 'x'.repeat(8001) })
    assert.equal(tooLong.status, 400)
    assert.match(tooLong.json.error, /too long/)
  })
})

test('relay returns 409 when the target session has no live agent', async (t) => {
  await withAgents(t, { get: () => undefined }, async (harness) => {
    const result = await callRoute(harness.route('/fleet/api/relay'), {
      method: 'POST',
      body: JSON.stringify({ sessionId: 'missing', text: '请继续' }),
    })
    assert.equal(result.status, 409)
    assert.match(result.json.error, /no live agent/)
  })
})

test('relay injects the operator text verbatim as a user message', async (t) => {
  const calls = []
  const agents = { get: () => ({ agent: { inject: (input) => { calls.push(input) } } }) }
  await withAgents(t, agents, async (harness) => {
    const result = await callRoute(harness.route('/fleet/api/relay'), {
      method: 'POST',
      body: JSON.stringify({ sessionId: 'session-a', text: '  请把真实 dev 地址发我  ' }),
    })
    assert.equal(result.status, 200)
    assert.equal(result.json.delivered, true)
    assert.match(result.json.messageId, /^fleet-relay-/)
    assert.equal(calls.length, 1)
    assert.equal(calls[0].content[0].text, '请把真实 dev 地址发我', 'outer whitespace is trimmed, wording is not rewritten')
    assert.equal(calls[0].source.kind, 'user')
    assert.equal(calls[0].role, 'user', 'the relayed message must carry the user role its event requires')
    assert.equal(typeof calls[0].id, 'string')
    assert.notEqual(calls[0].id, '')
  })
})

test('relay route prefers steer so a busy target gets the text on its next step', async (t) => {
  const calls = []
  const agent = {
    steer: (input) => { calls.push(['steer', input]) },
    followup: (input) => { calls.push(['followup', input]) },
    inject: (input) => { calls.push(['inject', input]) },
  }
  await withAgents(t, { get: () => ({ agent }) }, async (harness) => {
    const result = await callRoute(harness.route('/fleet/api/relay'), {
      method: 'POST',
      body: JSON.stringify({ sessionId: 'session-a', text: '请立即切到 dev 分支' }),
    })
    assert.equal(result.status, 200)
    assert.equal(result.json.delivered, true)
    assert.deepEqual(calls.map(([name]) => name), ['steer'], 'steer (next-step + wake) must win over followup (next-turn)')
    assert.equal(calls[0][1].role, 'user')
    assert.equal(calls[0][1].content[0].text, '请立即切到 dev 分支')
  })
})

test('relay route accepts a steer-only live agent', async (t) => {
  const calls = []
  const agents = { get: () => ({ agent: { steer: (input) => { calls.push(input) } } }) }
  await withAgents(t, agents, async (harness) => {
    const result = await callRoute(harness.route('/fleet/api/relay'), {
      method: 'POST',
      body: JSON.stringify({ sessionId: 'session-a', text: '请继续' }),
    })
    assert.equal(result.status, 200)
    assert.equal(result.json.delivered, true)
    assert.equal(calls.length, 1)
    assert.equal(calls[0].content[0].text, '请继续')
  })
})

test('a concurrent relay to the same session is rejected, not interleaved', async (t) => {
  let release
  const gate = new Promise((resolve) => { release = resolve })
  const calls = []
  const agents = { get: () => ({ agent: { inject: (input) => { calls.push(input); return gate } } }) }
  await withAgents(t, agents, async (harness) => {
    const post = () => callRoute(harness.route('/fleet/api/relay'), {
      method: 'POST',
      body: JSON.stringify({ sessionId: 'session-a', text: '第一条' }),
    })
    const slow = post()
    const second = await post()
    assert.equal(second.status, 409)
    assert.match(second.json.error, /already in progress/)
    release()
    const first = await slow
    assert.equal(first.status, 200)
    assert.equal(calls.length, 1)
  })
})

test('relay maps an inject-time failure to 409 and reports the host message', async (t) => {
  const agents = { get: () => ({ agent: { inject: () => { throw new Error('no live agent: session is closing') } } }) }
  await withAgents(t, agents, async (harness) => {
    const result = await callRoute(harness.route('/fleet/api/relay'), {
      method: 'POST',
      body: JSON.stringify({ sessionId: 'session-a', text: '请继续' }),
    })
    assert.equal(result.status, 409)
    assert.match(result.json.error, /session is closing/)
  })
})

// ---------------------------------------------------------------------------
// New-Session bridge (spawn queue)
// ---------------------------------------------------------------------------

function spawnPaths(dir) {
  return {
    queue: join(dir, 'spawn-queue.jsonl'),
    result: join(dir, 'spawn-result.jsonl'),
    dead: join(dir, 'spawn-dead.jsonl'),
  }
}

function fakeSpawnController(overrides = {}) {
  const calls = []
  const controller = {
    async create(request) {
      calls.push(['create', request])
      return { sessionId: request.sessionId }
    },
    async resolveAgent(sessionId) {
      calls.push(['resolveAgent', sessionId])
      return { agent: { id: sessionId } }
    },
    async rename(request) {
      calls.push(['rename', request])
      return { title: request.title, seq: 1 }
    },
    async prompt(request) {
      calls.push(['prompt', request])
      return { accepted: true }
    },
    ...overrides,
  }
  return { controller, calls }
}

function spawnRequest(overrides = {}) {
  return {
    id: 'spawn-1',
    alias: 't16',
    title: 'T16 新子对话',
    prompt: '开始干活',
    sessionId: 'session-11111111-1111-1111-1111-111111111111',
    createdAt: '2026-11-27T07:00:00.000Z',
    ...overrides,
  }
}

test('spawn queue creates, names and prompts a new Session in order', async (t) => {
  const dir = mkdtempSync(join(tmpdir(), 'dsh-fleet-spawn-'))
  t.after(() => { rmSync(dir, { recursive: true, force: true }) })
  const paths = spawnPaths(dir)
  const request = spawnRequest({ cwd: dir })
  writeFileSync(paths.queue, JSON.stringify(request) + '\n', 'utf8')
  const calls = []
  const controller = {
    async resolveAgent(sessionId) {
      calls.push(['resolveAgent', sessionId])
      return { error: { code: 'session/not-found' } }
    },
    async create(createRequest) {
      calls.push(['create', createRequest])
      return { sessionId: createRequest.sessionId }
    },
    async rename(renameRequest) { calls.push(['rename', renameRequest]) },
    async prompt(promptRequest) { calls.push(['prompt', promptRequest]) },
  }
  assert.equal(await drainSpawnQueue(controller, paths), 1)
  assert.deepEqual(calls.map((call) => call[0]), ['resolveAgent', 'create', 'rename', 'prompt'])
  assert.equal(calls[0][1], request.sessionId, 'the named Session is observed before create')
  assert.equal(calls[1][1].sessionId, request.sessionId)
  assert.equal(calls[1][1].cwd, dir)
  assert.equal(calls[2][1].title, request.title)
  assert.equal(calls[3][1].content[0].text, request.prompt)
  assert.equal(calls[3][1].requestId, 'fleet-spawn-session-11111111-1111-1111-1111-111111111111-initial', 'prompt idempotency key derives from the reserved session')
  const results = readJsonl(paths.result)
  assert.equal(results.length, 1)
  assert.equal(results[0].ok, true)
  assert.equal(results[0].sessionId, request.sessionId)
  assert.equal(results[0].title, request.title)
  assert.equal(results[0].requestedAt, request.createdAt)
  assert.equal(existsSync(paths.queue), false)
  assert.equal(existsSync(join(dir, 'spawn-queue.processing.jsonl')), false)
})

test('spawn queue reports a create failure with a stable code', async (t) => {
  const dir = mkdtempSync(join(tmpdir(), 'dsh-fleet-spawn-'))
  t.after(() => { rmSync(dir, { recursive: true, force: true }) })
  const paths = spawnPaths(dir)
  writeFileSync(paths.queue, JSON.stringify(spawnRequest()) + '\n', 'utf8')
  const controller = {
    async create() { throw new Error('session/conflict: named Session is in another directory') },
    async resolveAgent() {},
    async rename() {},
    async prompt() {},
  }
  assert.equal(await drainSpawnQueue(controller, paths), 0)
  const results = readJsonl(paths.result)
  assert.equal(results.length, 1)
  assert.equal(results[0].ok, false)
  assert.equal(results[0].code, 'spawn/create-failed')
  assert.match(results[0].message, /session\/conflict/)
  assert.equal(results[0].sessionId, undefined)
  assert.equal(existsSync(paths.queue), false)
})

test('spawn receipt keeps the real prompt failure code (session/agent-busy)', async (t) => {
  const dir = mkdtempSync(join(tmpdir(), 'dsh-fleet-spawn-'))
  t.after(() => { rmSync(dir, { recursive: true, force: true }) })
  const paths = spawnPaths(dir)
  writeFileSync(paths.queue, JSON.stringify(spawnRequest()) + '\n', 'utf8')
  const calls = []
  const controller = {
    async resolveAgent() { return { error: { code: 'session/not-found' } } },
    async create(createRequest) { calls.push(['create', createRequest]); return { sessionId: 'session-prompt-1' } },
    async rename(renameRequest) { calls.push(['rename', renameRequest]); return { title: renameRequest.title, seq: 1 } },
    async prompt() {
      calls.push(['prompt'])
      throw Object.assign(new Error('session/agent-busy: the agent is still running'), { code: 'session/agent-busy' })
    },
  }
  assert.equal(await drainSpawnQueue(controller, paths), 0)
  assert.deepEqual(calls.map((call) => call[0]), ['create', 'rename', 'prompt'])
  const results = readJsonl(paths.result)
  assert.equal(results[0].ok, false)
  assert.equal(results[0].code, 'session/agent-busy', 'the host contract code is not flattened to spawn/prompt-failed')
  assert.equal(results[0].sessionId, 'session-prompt-1', 'the created Session is still reported')
  assert.match(results[0].message, /session\/agent-busy/)
})

test('a failed rename is recorded but does not block the prompt', async (t) => {
  const dir = mkdtempSync(join(tmpdir(), 'dsh-fleet-spawn-'))
  t.after(() => { rmSync(dir, { recursive: true, force: true }) })
  const paths = spawnPaths(dir)
  writeFileSync(paths.queue, JSON.stringify(spawnRequest()) + '\n', 'utf8')
  const calls = []
  const controller = {
    async resolveAgent() { return { error: { code: 'session/not-found' } } },
    async create() { return { sessionId: 'session-rename-1' } },
    async rename() { throw Object.assign(new Error('session/not-found: title service has no such session'), { code: 'session/not-found' }) },
    async prompt(promptRequest) { calls.push(promptRequest); return { accepted: true } },
  }
  assert.equal(await drainSpawnQueue(controller, paths), 1, 'the prompt still runs')
  assert.equal(calls.length, 1)
  const results = readJsonl(paths.result)
  assert.equal(results[0].ok, true)
  assert.equal(results[0].sessionId, 'session-rename-1')
  assert.equal(results[0].renameError.code, 'session/not-found')
  assert.match(results[0].renameError.message, /title service/)
})

test('a create result carrying agentPreset is reported', async (t) => {
  const dir = mkdtempSync(join(tmpdir(), 'dsh-fleet-spawn-'))
  t.after(() => { rmSync(dir, { recursive: true, force: true }) })
  const paths = spawnPaths(dir)
  writeFileSync(paths.queue, JSON.stringify(spawnRequest()) + '\n', 'utf8')
  const controller = {
    async resolveAgent() { return { error: { code: 'session/not-found' } } },
    async create() { return { sessionId: 'session-preset-1', agentPreset: 'fleet-worker' } },
    async rename() { return { title: 'T16 新子对话', seq: 1 } },
    async prompt() { return { accepted: true } },
  }
  assert.equal(await drainSpawnQueue(controller, paths), 1)
  const results = readJsonl(paths.result)
  assert.equal(results[0].agentPreset, 'fleet-worker')
})


test('spawn queue rejects a missing cwd before touching the host', async (t) => {
  const dir = mkdtempSync(join(tmpdir(), 'dsh-fleet-spawn-'))
  t.after(() => { rmSync(dir, { recursive: true, force: true }) })
  const paths = spawnPaths(dir)
  writeFileSync(paths.queue, JSON.stringify(spawnRequest({ cwd: join(dir, 'does-not-exist') })) + '\n', 'utf8')
  const { controller, calls } = fakeSpawnController()
  assert.equal(await drainSpawnQueue(controller, paths), 0)
  assert.equal(calls.length, 0, 'no Session is created for a bad directory')
  const results = readJsonl(paths.result)
  assert.equal(results[0].code, 'spawn/cwd-not-found')
  assert.equal(existsSync(paths.queue), false)
})

test('spawn queue bounds a hanging host call with spawn/timeout', async (t) => {
  const dir = mkdtempSync(join(tmpdir(), 'dsh-fleet-spawn-'))
  t.after(() => { rmSync(dir, { recursive: true, force: true }) })
  const paths = spawnPaths(dir)
  writeFileSync(paths.queue, JSON.stringify(spawnRequest()) + '\n', 'utf8')
  const controller = {
    create: () => new Promise(() => {}),
    async resolveAgent() {},
    async rename() {},
    async prompt() {},
  }
  assert.equal(await drainSpawnQueue(controller, paths, { stepTimeoutMs: 20 }), 0)
  const results = readJsonl(paths.result)
  assert.equal(results[0].code, 'spawn/timeout')
  assert.match(results[0].message, /create timed out/)
})

test('spawn queue reports an unsupported host instead of hanging', async (t) => {
  const dir = mkdtempSync(join(tmpdir(), 'dsh-fleet-spawn-'))
  t.after(() => { rmSync(dir, { recursive: true, force: true }) })
  const paths = spawnPaths(dir)
  writeFileSync(paths.queue, JSON.stringify(spawnRequest()) + '\n', 'utf8')
  assert.equal(await drainSpawnQueue({}, paths), 0)
  const results = readJsonl(paths.result)
  assert.equal(results[0].code, 'spawn/unsupported-host')
})

test('spawn queue dead-letters junk and rejects invalid fields without blocking valid lines', async (t) => {
  const dir = mkdtempSync(join(tmpdir(), 'dsh-fleet-spawn-'))
  t.after(() => { rmSync(dir, { recursive: true, force: true }) })
  const paths = spawnPaths(dir)
  writeFileSync(paths.queue, [
    '{not json',
    JSON.stringify({ alias: 'no-id', prompt: 'x' }),
    JSON.stringify(spawnRequest({ id: 'spawn-empty-prompt', prompt: '   ' })),
    JSON.stringify(spawnRequest({ id: 'spawn-ok', sessionId: 'session-22222222-2222-2222-2222-222222222222' })),
  ].join('\n') + '\n', 'utf8')
  const { controller } = fakeSpawnController()
  assert.equal(await drainSpawnQueue(controller, paths), 1, 'only the valid line creates a Session')
  const results = readJsonl(paths.result)
  assert.equal(results.length, 2)
  assert.equal(results[0].id, 'spawn-empty-prompt')
  assert.equal(results[0].code, 'spawn/invalid-request')
  assert.equal(results[1].id, 'spawn-ok')
  assert.equal(results[1].ok, true)
  const dead = readJsonl(paths.dead)
  assert.equal(dead.length, 2)
  assert.match(dead[0].reason, /invalid json/)
  assert.equal(dead[1].reason, 'missing id')
  assert.equal(existsSync(paths.queue), false)
})

test('a spawn request past its deadline is rejected when the named Session does not exist', async (t) => {
  const dir = mkdtempSync(join(tmpdir(), 'dsh-fleet-spawn-'))
  t.after(() => { rmSync(dir, { recursive: true, force: true }) })
  const paths = spawnPaths(dir)
  const late = spawnRequest({ id: 'spawn-late', expiresAt: new Date(Date.now() - 1000).toISOString() })
  writeFileSync(paths.queue, JSON.stringify(late) + '\n', 'utf8')
  const calls = []
  const controller = {
    async resolveAgent(sessionId) { calls.push(['resolveAgent', sessionId]); return { error: { code: 'session/not-found' } } },
    async create(createRequest) { calls.push(['create', createRequest]); return { sessionId: createRequest.sessionId } },
    async rename(renameRequest) { calls.push(['rename', renameRequest]) },
    async prompt(promptRequest) { calls.push(['prompt', promptRequest]) },
  }
  assert.equal(await drainSpawnQueue(controller, paths), 0)
  assert.deepEqual(calls.map((call) => call[0]), ['resolveAgent'], 'an expired request never creates a Session')
  const results = readJsonl(paths.result)
  assert.equal(results.length, 1)
  assert.equal(results[0].code, 'spawn/expired')
  assert.equal(results[0].ok, false)
  assert.equal(existsSync(paths.queue), false)
})

test('a crash replay of a delivered spawn observes the named Session instead of creating one', async (t) => {
  const dir = mkdtempSync(join(tmpdir(), 'dsh-fleet-spawn-'))
  t.after(() => { rmSync(dir, { recursive: true, force: true }) })
  const paths = spawnPaths(dir)
  const request = spawnRequest()
  const expired = { ...request, expiresAt: new Date(Date.now() - 1000).toISOString() }
  writeFileSync(paths.queue, JSON.stringify(expired) + '\n', 'utf8')
  const calls = []
  const controller = {
    async resolveAgent(sessionId) { calls.push(['resolveAgent', sessionId]); return { agent: { id: sessionId } } },
    async create(createRequest) { calls.push(['create', createRequest]); return { sessionId: createRequest.sessionId } },
    async rename(renameRequest) { calls.push(['rename', renameRequest]) },
    async prompt(promptRequest) { calls.push(['prompt', promptRequest]) },
  }
  assert.equal(await drainSpawnQueue(controller, paths), 1)
  assert.deepEqual(calls.map((call) => call[0]), ['resolveAgent', 'rename', 'prompt'],
    'the replay reuses the named Session and its stable prompt id instead of creating a second one')
  assert.equal(calls[2][1].requestId, 'fleet-spawn-session-11111111-1111-1111-1111-111111111111-initial')
  const results = readJsonl(paths.result)
  assert.equal(results[0].ok, true)
  assert.equal(results[0].sessionId, request.sessionId)
})

test('a spawn batch left by a crash is recovered instead of being stranded', async (t) => {
  const dir = mkdtempSync(join(tmpdir(), 'dsh-fleet-spawn-'))
  t.after(() => { rmSync(dir, { recursive: true, force: true }) })
  const paths = spawnPaths(dir)
  writeFileSync(join(dir, 'spawn-queue.processing.jsonl'), JSON.stringify(spawnRequest({ id: 'spawn-left' })) + '\n', 'utf8')
  const { controller } = fakeSpawnController()
  assert.equal(await drainSpawnQueue(controller, paths), 1)
  const results = readJsonl(paths.result)
  assert.equal(results[0].id, 'spawn-left')
  assert.equal(results[0].ok, true)
  assert.equal(existsSync(join(dir, 'spawn-queue.processing.jsonl')), false)
})

test('a create that returns a fresh Session id delivers to it and reports that id', async (t) => {
  const dir = mkdtempSync(join(tmpdir(), 'dsh-fleet-spawn-'))
  t.after(() => { rmSync(dir, { recursive: true, force: true }) })
  const paths = spawnPaths(dir)
  const request = spawnRequest()
  writeFileSync(paths.queue, JSON.stringify(request) + '\n', 'utf8')
  const calls = []
  const controller = {
    async resolveAgent(sessionId) { calls.push(['resolveAgent', sessionId]); return { error: { code: 'session/not-found' } } },
    async create(createRequest) { calls.push(['create', createRequest]); return { sessionId: 'session-new-1' } },
    async rename(renameRequest) { calls.push(['rename', renameRequest]) },
    async prompt(promptRequest) { calls.push(['prompt', promptRequest]) },
  }
  assert.equal(await drainSpawnQueue(controller, paths), 1)
  assert.deepEqual(calls.map((call) => call[0]), ['resolveAgent', 'create', 'rename', 'prompt'])
  assert.equal(calls[2][1].sessionId, 'session-new-1', 'rename targets the Session create returned')
  assert.equal(calls[3][1].sessionId, 'session-new-1', 'the prompt goes to the Session create returned')
  const results = readJsonl(paths.result)
  assert.equal(results[0].ok, true)
  assert.equal(results[0].sessionId, 'session-new-1')
  const attempts = readJsonl(join(dir, 'spawn-attempts.jsonl'))
  assert.equal(attempts[0].requestId, request.id)
  assert.equal(attempts[0].requestedId, request.sessionId)
  assert.equal(attempts[0].actualId, 'session-new-1', 'the minted id is persisted before prompt')
})

test('a crash replay recovers the recorded actual Session instead of creating another', async (t) => {
  const dir = mkdtempSync(join(tmpdir(), 'dsh-fleet-spawn-'))
  t.after(() => { rmSync(dir, { recursive: true, force: true }) })
  const paths = spawnPaths(dir)
  const request = spawnRequest()
  writeFileSync(join(dir, 'spawn-attempts.jsonl'), JSON.stringify({
    requestId: request.id,
    requestedId: request.sessionId,
    actualId: 'session-actual-1',
    at: new Date().toISOString(),
  }) + '\n', 'utf8')
  // Crash window: create/prompt succeeded and the attempt was persisted, but the
  // result line never landed; the batch is recovered from processing.
  writeFileSync(join(dir, 'spawn-queue.processing.jsonl'), JSON.stringify(request) + '\n', 'utf8')
  const calls = []
  const controller = {
    async resolveAgent(sessionId) { calls.push(['resolveAgent', sessionId]); return { agent: { id: sessionId } } },
    async create() { calls.push(['create']); throw new Error('must not create again') },
    async rename(renameRequest) { calls.push(['rename', renameRequest]) },
    async prompt(promptRequest) { calls.push(['prompt', promptRequest]) },
  }
  assert.equal(await drainSpawnQueue(controller, paths), 1)
  assert.deepEqual(calls.map((call) => call[0]), ['resolveAgent', 'rename', 'prompt'])
  assert.equal(calls[0][1], 'session-actual-1', 'the recorded actual id is resolved first')
  assert.equal(calls[2][1].requestId, 'fleet-spawn-session-11111111-1111-1111-1111-111111111111-initial',
    'the retry keeps the original prompt dedupe key')
  const results = readJsonl(paths.result)
  assert.equal(results[0].ok, true)
  assert.equal(results[0].sessionId, 'session-actual-1')
})

test('a retry with the same session id reuses the prompt idempotency key', async (t) => {
  const dir = mkdtempSync(join(tmpdir(), 'dsh-fleet-spawn-'))
  t.after(() => { rmSync(dir, { recursive: true, force: true }) })
  const paths = spawnPaths(dir)
  const calls = []
  const controller = {
    async resolveAgent(sessionId) { return { agent: { id: sessionId } } },
    async create(createRequest) { return { sessionId: createRequest.sessionId } },
    async rename() {},
    async prompt(promptRequest) { calls.push(promptRequest) },
  }
  writeFileSync(paths.queue, JSON.stringify(spawnRequest({ id: 'spawn-retry-a' })) + '\n', 'utf8')
  await drainSpawnQueue(controller, paths)
  writeFileSync(paths.queue, JSON.stringify(spawnRequest({ id: 'spawn-retry-b' })) + '\n', 'utf8')
  await drainSpawnQueue(controller, paths)
  assert.equal(calls.length, 2)
  assert.equal(calls[0].requestId, calls[1].requestId, 'a retry must keep the same prompt dedupe key')
  assert.equal(calls[1].requestId, 'fleet-spawn-session-11111111-1111-1111-1111-111111111111-initial')
})

test('a replay into a Session rooted elsewhere is rejected', async (t) => {
  const dir = mkdtempSync(join(tmpdir(), 'dsh-fleet-spawn-'))
  t.after(() => { rmSync(dir, { recursive: true, force: true }) })
  const paths = spawnPaths(dir)
  const request = spawnRequest({ cwd: dir })
  writeFileSync(paths.queue, JSON.stringify(request) + '\n', 'utf8')
  const calls = []
  const controller = {
    async resolveAgent(sessionId) {
      calls.push(['resolveAgent', sessionId])
      return { agent: { id: sessionId, session: { header: { cwd: join(dir, 'another-workspace') } } } }
    },
    async create(createRequest) { calls.push(['create', createRequest]); return { sessionId: createRequest.sessionId } },
    async rename() { calls.push(['rename']) },
    async prompt() { calls.push(['prompt']) },
  }
  assert.equal(await drainSpawnQueue(controller, paths), 0)
  assert.deepEqual(calls.map((call) => call[0]), ['resolveAgent'], 'no prompt is delivered to another workspace')
  const results = readJsonl(paths.result)
  assert.equal(results[0].code, 'spawn/cwd-conflict')
})

test('a resolve failure that is not not-found is reported instead of creating a Session', async (t) => {
  const dir = mkdtempSync(join(tmpdir(), 'dsh-fleet-spawn-'))
  t.after(() => { rmSync(dir, { recursive: true, force: true }) })
  const paths = spawnPaths(dir)
  writeFileSync(paths.queue, JSON.stringify(spawnRequest()) + '\n', 'utf8')
  const calls = []
  const controller = {
    async resolveAgent(sessionId) {
      calls.push(['resolveAgent', sessionId])
      return { error: { code: 'session/locked', message: 'owned by another profile' } }
    },
    async create(createRequest) { calls.push(['create', createRequest]); return { sessionId: createRequest.sessionId } },
    async rename() { calls.push(['rename']) },
    async prompt() { calls.push(['prompt']) },
  }
  assert.equal(await drainSpawnQueue(controller, paths), 0)
  assert.deepEqual(calls.map((call) => call[0]), ['resolveAgent'], 'no Session is created for a non-not-found error')
  const results = readJsonl(paths.result)
  assert.equal(results[0].code, 'spawn/resolve-failed')
  assert.match(results[0].message, /session\/locked/)
})

test('a recorded Session that is locked is reported instead of replaced by a fresh create', async (t) => {
  const dir = mkdtempSync(join(tmpdir(), 'dsh-fleet-spawn-'))
  t.after(() => { rmSync(dir, { recursive: true, force: true }) })
  const paths = spawnPaths(dir)
  const request = spawnRequest()
  writeFileSync(join(dir, 'spawn-attempts.jsonl'), JSON.stringify({
    requestId: request.id, requestedId: request.sessionId, actualId: 'session-actual-1',
  }) + '\n', 'utf8')
  writeFileSync(join(dir, 'spawn-queue.processing.jsonl'), JSON.stringify(request) + '\n', 'utf8')
  const calls = []
  const controller = {
    async resolveAgent(sessionId) {
      calls.push(['resolveAgent', sessionId])
      return { error: { code: 'session/locked', message: 'owned by another profile' } }
    },
    async create() { calls.push(['create']); throw new Error('must not create') },
    async rename() { calls.push(['rename']) },
    async prompt() { calls.push(['prompt']) },
  }
  assert.equal(await drainSpawnQueue(controller, paths), 0)
  assert.deepEqual(calls.map((call) => call[0]), ['resolveAgent'], 'a locked recorded Session must not be recreated')
  const results = readJsonl(paths.result)
  assert.equal(results[0].code, 'spawn/resolve-failed')
  assert.match(results[0].message, /session\/locked/)
})

test('a retry with a new request id recovers the recorded actual Session', async (t) => {
  const dir = mkdtempSync(join(tmpdir(), 'dsh-fleet-spawn-'))
  t.after(() => { rmSync(dir, { recursive: true, force: true }) })
  const paths = spawnPaths(dir)
  const request = spawnRequest({ id: 'spawn-retry', sessionId: 'session-11111111-1111-1111-1111-111111111111' })
  // The timed-out first attempt minted another id; the printed retry keeps the
  // reserved sessionId but necessarily mints a new request id.
  writeFileSync(join(dir, 'spawn-attempts.jsonl'), JSON.stringify({
    requestId: 'spawn-first', requestedId: request.sessionId, actualId: 'session-actual-1',
  }) + '\n', 'utf8')
  writeFileSync(paths.queue, JSON.stringify(request) + '\n', 'utf8')
  const calls = []
  const controller = {
    async resolveAgent(sessionId) { calls.push(['resolveAgent', sessionId]); return { agent: { id: sessionId } } },
    async create() { calls.push(['create']); throw new Error('must not create') },
    async rename(renameRequest) { calls.push(['rename', renameRequest]) },
    async prompt(promptRequest) { calls.push(['prompt', promptRequest]) },
  }
  assert.equal(await drainSpawnQueue(controller, paths), 1)
  assert.deepEqual(calls.map((call) => call[0]), ['resolveAgent', 'rename', 'prompt'])
  assert.equal(calls[0][1], 'session-actual-1', 'the ledger is looked up by requestedId')
  const results = readJsonl(paths.result)
  assert.equal(results[0].ok, true)
  assert.equal(results[0].sessionId, 'session-actual-1')
})

test('a create that returns a top-level sessionId is adopted and recorded', async (t) => {
  const dir = mkdtempSync(join(tmpdir(), 'dsh-fleet-spawn-'))
  t.after(() => { rmSync(dir, { recursive: true, force: true }) })
  const paths = spawnPaths(dir)
  const request = spawnRequest()
  writeFileSync(paths.queue, JSON.stringify(request) + '\n', 'utf8')
  const calls = []
  const controller = {
    async resolveAgent(sessionId) {
      calls.push(['resolveAgent', sessionId])
      return { error: { code: 'session/not-found' } }
    },
    async create(createRequest) { calls.push(['create', createRequest]); return { sessionId: 'session-top-1' } },
    async rename(renameRequest) { calls.push(['rename', renameRequest]) },
    async prompt(promptRequest) { calls.push(['prompt', promptRequest]) },
  }
  assert.equal(await drainSpawnQueue(controller, paths), 1)
  assert.equal(calls[2][1].sessionId, 'session-top-1')
  assert.equal(calls[3][1].sessionId, 'session-top-1')
  const results = readJsonl(paths.result)
  assert.equal(results[0].ok, true)
  assert.equal(results[0].sessionId, 'session-top-1')
  const attempts = readJsonl(join(dir, 'spawn-attempts.jsonl'))
  assert.equal(attempts[0].actualId, 'session-top-1')
})

test('a legacy agent-shaped create result is recorded as unparsed, never guessed', async (t) => {
  const dir = mkdtempSync(join(tmpdir(), 'dsh-fleet-spawn-'))
  t.after(() => { rmSync(dir, { recursive: true, force: true }) })
  const paths = spawnPaths(dir)
  const request = spawnRequest()
  writeFileSync(paths.queue, JSON.stringify(request) + '\n', 'utf8')
  const calls = []
  const controller = {
    async resolveAgent(sessionId) {
      calls.push(['resolveAgent', sessionId])
      return { error: { code: 'session/not-found' } }
    },
    async create(createRequest) {
      calls.push(['create', createRequest])
      // Real create returns {sessionId}; the old {agent:{id}} / {agent:{session:{id}}}
      // shapes must not be interpreted anymore.
      return { agent: { session: { id: 'session-nested-1' } } }
    },
    async rename(renameRequest) { calls.push(['rename', renameRequest]); return { title: renameRequest.title, seq: 1 } },
    async prompt(promptRequest) { calls.push(['prompt', promptRequest]); return { accepted: true } },
  }
  assert.equal(await drainSpawnQueue(controller, paths), 0)
  assert.deepEqual(calls.map((call) => call[0]), ['resolveAgent', 'create'], 'no rename/prompt without a Session id')
  const results = readJsonl(paths.result)
  assert.equal(results[0].code, 'spawn/create-unparsed')
  const attempts = readJsonl(join(dir, 'spawn-attempts.jsonl'))
  assert.equal(attempts[0].actualId, '')
  assert.match(attempts[0].shape, /agent/, 'the ledger records the unexpected key names')
})

test('a create without a parsable Session id records its shape and is never re-created', async (t) => {
  const dir = mkdtempSync(join(tmpdir(), 'dsh-fleet-spawn-'))
  t.after(() => { rmSync(dir, { recursive: true, force: true }) })
  const paths = spawnPaths(dir)
  const request = spawnRequest()
  writeFileSync(paths.queue, JSON.stringify(request) + '\n', 'utf8')
  const controller = {
    async resolveAgent() { return { error: { code: 'session/not-found' } } },
    async create() { return { unexpected: true } },
    async rename() {},
    async prompt() {},
  }
  assert.equal(await drainSpawnQueue(controller, paths), 0)
  const attempts = readJsonl(join(dir, 'spawn-attempts.jsonl'))
  assert.equal(attempts[0].actualId, '')
  assert.match(attempts[0].shape, /unexpected/, 'the ledger stores key names only')
  assert.equal(readJsonl(paths.result)[0].code, 'spawn/create-unparsed')
  // Crash window: the failure result never landed; the recovered batch must not create again.
  rmSync(paths.result)
  writeFileSync(join(dir, 'spawn-queue.processing.jsonl'), JSON.stringify(request) + '\n', 'utf8')
  const calls = []
  const replay = {
    async resolveAgent() { calls.push(['resolveAgent']); return { error: { code: 'session/not-found' } } },
    async create() { calls.push(['create']); throw new Error('must not create again') },
    async rename() { calls.push(['rename']) },
    async prompt() { calls.push(['prompt']) },
  }
  assert.equal(await drainSpawnQueue(replay, paths), 0)
  assert.deepEqual(calls, [], 'an unparsed attempt short-circuits before resolve/create')
  assert.equal(readJsonl(paths.result)[0].code, 'spawn/create-unparsed')
})

test('a spawn line whose result is already durable is not replayed', async (t) => {
  const dir = mkdtempSync(join(tmpdir(), 'dsh-fleet-spawn-'))
  t.after(() => { rmSync(dir, { recursive: true, force: true }) })
  const paths = spawnPaths(dir)
  const request = spawnRequest({ id: 'spawn-done' })
  writeFileSync(paths.result, JSON.stringify({ id: 'spawn-done', ok: true, sessionId: request.sessionId }) + '\n', 'utf8')
  writeFileSync(paths.queue, JSON.stringify(request) + '\n', 'utf8')
  const { controller, calls } = fakeSpawnController()
  assert.equal(await drainSpawnQueue(controller, paths), 0)
  assert.equal(calls.length, 0, 'a durably answered request never touches the host')
  assert.equal(readJsonl(paths.result).length, 1, 'no duplicate result line')
})

// ---------------------------------------------------------------------------
// Completion wake (N4): wait() instead of a 5 s poll
// ---------------------------------------------------------------------------

test('completion wake advances the wait cursor across timeout rounds', async () => {
  const calls = []
  let round = 0
  const controller = {
    async wait(request) {
      calls.push(request)
      round += 1
      return round === 1
        ? { reason: 'timeout', state: { cursor: 4 } }
        : { reason: 'idle', state: { cursor: 9 }, output: 'done' }
    },
  }
  const result = await waitForSessionCompletion(controller, 'session-child', { timeoutMs: 5, maxRounds: 3 })
  assert.equal(result.reason, 'idle')
  assert.equal(result.rounds, 2)
  assert.equal(calls.length, 2)
  assert.equal(calls[0].afterSeq, undefined, 'the first wait starts from the current tail')
  assert.equal(calls[1].afterSeq, 4, 'a timed-out wait resumes after the observed cursor')
  assert.deepEqual(result.output, 'done')
})

test('completion wake returns input-required without re-arming', async () => {
  let calls = 0
  const controller = {
    async wait() { calls += 1; return { reason: 'input-required', state: { cursor: 2 } } },
  }
  const result = await waitForSessionCompletion(controller, 'session-child', { maxRounds: 5 })
  assert.equal(result.reason, 'input-required')
  assert.equal(result.rounds, 1)
  assert.equal(calls, 1)
})

test('completion wake stops after a timeout that has no cursor', async () => {
  let calls = 0
  const controller = { async wait() { calls += 1; return { reason: 'timeout', state: {} } } }
  const result = await waitForSessionCompletion(controller, 'session-child', { maxRounds: 5 })
  assert.equal(result.reason, 'timeout')
  assert.equal(result.rounds, 1, 'no cursor means re-arming would re-read the same tail')
  assert.equal(calls, 1)
})

test('completion wake maps a thrown session/wait-timeout to timeout', async () => {
  const controller = {
    async wait() { throw Object.assign(new Error('No Session state arrived before the wait deadline'), { code: 'session/wait-timeout' }) },
  }
  const result = await waitForSessionCompletion(controller, 'session-child', { maxRounds: 3 })
  assert.equal(result.reason, 'timeout')
  assert.equal(result.rounds, 1)
})

test('completion wake reports a host without wait()', async () => {
  await assert.rejects(
    () => waitForSessionCompletion({}, 'session-child'),
    (error) => error.code === 'spawn/unsupported-host',
  )
})

test('completion notice names the child session and the reason', () => {
  assert.match(completionNoticeText('session-child', 'idle'), /session-child 已完成本轮/)
  assert.match(completionNoticeText('session-child', 'input-required'), /等待输入/)
})

// ---------------------------------------------------------------------------
// Report -> commander hand-off: turn-end hook, taskId+round idempotency,
// dead-letter degradation
// ---------------------------------------------------------------------------

/** Seed state.json directly: the host's readState is a pure reader. */
function seedFleetState(home, { commander = 'session-commander', tasks = [] } = {}) {
  mkdirSync(join(home, 'dsh-fleet'), { recursive: true })
  writeFileSync(join(home, 'dsh-fleet', 'state.json'), JSON.stringify({
    version: 2,
    commanderSessionId: commander,
    briefings: {},
    tasks,
    hiddenSessions: [],
    updatedAt: '2026-01-01T00:00:00.000Z',
  }, null, 2), 'utf8')
}

function fleetTask(overrides = {}) {
  return {
    id: 'T01', title: '任务', workspace: 'D:/w', workerSessionId: 'session-worker',
    status: 'running', round: 1, updatedAt: '2026-01-01T00:00:00.000Z', ...overrides,
  }
}

function notifyFiles(home) {
  const dir = join(home, 'dsh-fleet')
  return {
    queue: join(dir, 'relay-queue.jsonl'),
    dead: join(dir, 'relay-dead.jsonl'),
    sidecar: join(dir, 'report-notify.jsonl'),
    wake: join(dir, 'relay-wake.jsonl'),
  }
}

test('a bound worker turn end queues exactly one wake for the commander', async (t) => {
  await withHome(t, async (harness, home) => {
    seedFleetState(home, { tasks: [fleetTask()] })
    harness.emit('session/event', { id: 'session-worker' }, { type: 'turn/end' })
    const files = notifyFiles(home)
    let queue = readJsonl(files.queue)
    assert.equal(queue.length, 1, 'the turn end must wake the commander once')
    assert.equal(queue[0].sessionId, 'session-commander')
    assert.equal(queue[0].id, 'fleet-wake-t01-r1', 'stable id is the consumer-side dedupe key')
    assert.equal(queue[0].source, 'fleet-turn-end')
    assert.match(queue[0].text, /session-worker 已结束本轮（T01 第1轮）/)
    assert.equal(readJsonl(files.wake).at(-1).state, 'sent')
    // Same taskId+round: a replay of the event must not wake again.
    harness.emit('session/event', { id: 'session-worker' }, { type: 'turn/end' })
    harness.emit('session/event', { id: 'session-worker' }, { type: 'turn/end' })
    assert.equal(readJsonl(files.queue).length, 1, 'same taskId+round is delivered once')
    // A new round is a new delivery.
    seedFleetState(home, { tasks: [fleetTask({ round: 2 })] })
    harness.emit('session/event', { id: 'session-worker' }, { type: 'turn/end' })
    queue = readJsonl(files.queue)
    assert.equal(queue.length, 2)
    assert.equal(queue[1].id, 'fleet-wake-t01-r2')
  })
})

test('a report already delivered suppresses the host turn-end wake', async (t) => {
  await withHome(t, async (harness, home) => {
    seedFleetState(home, { tasks: [fleetTask()] })
    const files = notifyFiles(home)
    mkdirSync(join(home, 'dsh-fleet'), { recursive: true })
    // What tools/fleetd.py writes after `fleetd report` queued the wake.
    writeFileSync(files.sidecar, JSON.stringify({
      key: 'T01:1', state: 'sent', via: 'report', at: '2026-01-01T00:00:01.000Z',
      messageId: 'fleet-report-t01-r1',
    }) + '\n', 'utf8')
    harness.emit('session/event', { id: 'session-worker' }, { type: 'turn/end' })
    assert.equal(readJsonl(files.queue).length, 0,
      'the commander already got the report for this round; no second wake')
    assert.equal(existsSync(files.wake), false, 'nothing is written when the key is claimed')
  })
})

test('a skipped self-report no longer suppresses the host turn-end wake', async (t) => {
  await withHome(t, async (harness, home) => {
    seedFleetState(home, { tasks: [fleetTask()] })
    const files = notifyFiles(home)
    mkdirSync(join(home, 'dsh-fleet'), { recursive: true })
    // tools/fleetd.py records this for every `report` without --reporter (the
    // default reporter is the commander), and for a commander-written card.
    // `skipped` documents a silent trigger; it is NOT a delivery, so it must
    // not suppress the worker's turn-end wake (fleetd.notify_terminal_entry
    // already uses sent/dead/ignored only).
    writeFileSync(files.sidecar, JSON.stringify({
      key: 'T01:1', state: 'skipped', reason: 'self', via: 'report', at: '2026-01-01T00:00:01.000Z',
    }) + '\n', 'utf8')
    // Regression guard for the exact old behaviour: only terminal states claim.
    assert.deepEqual([...CLAIMED_NOTIFY_STATES], ['sent', 'dead', 'ignored'])
    assert.equal(notifyKeyClaimed('T01:1', {
      queue: files.queue, dead: files.dead, sidecarLedger: files.sidecar, wakeLedger: files.wake,
    }), false, 'a skipped line is not a claim')
    harness.emit('session/event', { id: 'session-worker' }, { type: 'turn/end' })
    const queue = readJsonl(files.queue)
    assert.equal(queue.length, 1,
      'the worker finished a round nobody delivered; a skipped ledger line must not hide it')
    assert.equal(queue[0].source, 'fleet-turn-end')
    assert.equal(readJsonl(files.wake).at(-1).state, 'sent')
  })
})

test('turn-end diagnostics log every decision, including the silent skips', async (t) => {
  await withHome(t, async (harness, home) => {
    seedFleetState(home, {
      tasks: [
        fleetTask(),
        fleetTask({ id: 'T02', status: 'passed', workerSessionId: 'session-done' }),
        fleetTask({ id: 'T03', status: 'running', workerSessionId: 'session-commander' }),
      ],
    })
    const diag = turnEndDiagnosticPaths()
    harness.emit('session/event', { id: 'session-worker' }, { type: 'turn/end' })
    harness.emit('session/event', { id: 'session-done' }, { type: 'turn/end' })
    harness.emit('session/event', { id: 'session-unbound' }, { type: 'turn/end' })
    harness.emit('session/event', { id: 'session-commander' }, { type: 'turn/end' })
    // Non turn/end events are not observations at all.
    harness.emit('session/event', { id: 'session-worker' }, { type: 'assistant/message', data: {} })
    const lines = readJsonl(diag.log)
    assert.equal(lines.length, 4, 'one line per observed turn/end')
    assert.deepEqual(lines.map((line) => line.reason),
      ['queued', 'card-terminal', 'no-binding', 'no-binding'])
    const stats = readTurnEndStats(diag)
    assert.equal(stats.hook, 'registered')
    assert.equal(stats.observed, 4)
    assert.equal(stats.sent, 1)
    assert.equal(stats.skipped, 3)
    assert.deepEqual(stats.reasons, { queued: 1, 'card-terminal': 1, 'no-binding': 2 })
    assert.equal(stats.last.sessionId, 'session-commander')
    // A replay of the same round is recorded as duplicate, not as a send.
    harness.emit('session/event', { id: 'session-worker' }, { type: 'turn/end' })
    const after = readTurnEndStats(diag)
    assert.equal(after.duplicate, 1)
    assert.equal(after.reasons['key-claimed'], 1)
    assert.equal(after.last.outcome, 'duplicate')
  })
})

test('the turn-end diagnostics are readable through the read-only route', async (t) => {
  await withHome(t, async (harness, home) => {
    seedFleetState(home, { tasks: [fleetTask()] })
    harness.emit('session/event', { id: 'session-worker' }, { type: 'turn/end' })
    const result = await callRoute(harness.route('/fleet/api/turn-end'), { method: 'GET' })
    assert.equal(result.status, 200)
    assert.equal(result.json.ok, true)
    assert.equal(result.json.stats.observed, 1)
    assert.equal(result.json.stats.sent, 1)
    assert.equal(result.json.recent.length, 1)
    assert.equal(result.json.recent[0].taskId, 'T01')
    assert.equal(result.json.log, join(home, 'dsh-fleet', 'turn-end.log'))
    const rejected = await callRoute(harness.route('/fleet/api/turn-end'), { method: 'POST' })
    assert.equal(rejected.status, 405, 'diagnostics are read-only')
  })
})

test('decideTurnEnd reports no-commander instead of dropping the observation', (t) => {
  const home = mkdtempSync(join(tmpdir(), 'dsh-fleet-test-'))
  process.env.DSH_HOME = home
  t.after(() => { rmSync(home, { recursive: true, force: true }) })
  const decision = decideTurnEnd(
    { tasks: [fleetTask()], commanderSessionId: null },
    'session-worker',
    undefined,
    { at: new Date('2026-01-01T00:00:00.000Z') },
  )
  assert.equal(decision.outcome, 'skipped')
  assert.equal(decision.reason, 'no-commander')
  assert.equal(decision.taskId, 'T01')
  assert.equal(decision.at, '2026-01-01T00:00:00.000Z')
})

test('a composition without a session feed records hook=unavailable instead of silence', async (t) => {
  const home = mkdtempSync(join(tmpdir(), 'dsh-fleet-test-'))
  process.env.DSH_HOME = home
  t.after(() => { rmSync(home, { recursive: true, force: true }) })
  const harness = createHarness({ withoutOn: true })
  t.after(() => { harness.dispose() })
  const stats = readTurnEndStats(turnEndDiagnosticPaths())
  assert.equal(stats.hook, 'unavailable')
  assert.equal(stats.observed, 0)
  assert.equal(existsSync(join(home, 'dsh-fleet', 'turn-end.log')), false)
})

test('the relay drops a replayed wake whose stable id was already delivered', async (t) => {
  const dir = mkdtempSync(join(tmpdir(), 'dsh-fleet-relay-'))
  t.after(() => { rmSync(dir, { recursive: true, force: true }) })
  const paths = relayPaths(dir)
  const calls = []
  const agents = { get: () => ({ agent: { followup: (input) => { calls.push(input) } } }) }
  const line = JSON.stringify({
    id: 'fleet-report-t01-r1', sessionId: 'session-commander', text: '【Fleet 汇报】T01 …',
  }) + '\n'
  writeFileSync(paths.queue, line, 'utf8')
  assert.equal(await drainRelayQueue(agents, paths), 1)
  // Crash recovery folds a processing batch back / a producer retries: same id.
  appendFileSync(paths.queue, line, 'utf8')
  assert.equal(await drainRelayQueue(agents, paths), 0)
  assert.equal(calls.length, 1, 'the session must receive the report exactly once')
  assert.equal(readJsonl(paths.log).at(-1).outcome, 'duplicate: already delivered')
})

test('an unwritable queue retries the wake, then dead-letters it without losing the card', async (t) => {
  await withHome(t, async (harness, home) => {
    seedFleetState(home, { tasks: [fleetTask({ id: 'T05' })] })
    const files = notifyFiles(home)
    // A directory at the queue path makes every append fail (host/disk down).
    mkdirSync(files.queue)
    harness.emit('session/event', { id: 'session-worker' }, { type: 'turn/end' })
    let wake = readJsonl(files.wake)
    assert.equal(wake.at(-1).state, 'pending', 'a failed wake stays pending for a retry')
    assert.match(String(wake.at(-1).reason), /relay queue write failed/)
    for (let attempt = 0; attempt < MAX_WAKE_ATTEMPTS + 1; attempt += 1) retryPendingWakes()
    wake = readJsonl(files.wake)
    assert.equal(wake.at(-1).state, 'dead', 'retries stop at the cap instead of looping')
    const dead = readJsonl(files.dead)
    assert.equal(dead.at(-1).key, 'T05:1')
    assert.match(String(dead.at(-1).reason), /relay queue write failed/)
    assert.equal(readState(home).tasks.length, 1, 'the task card itself is never lost')
    // The queue recovers: a dead key is not revived (it was already given up on).
    rmSync(files.queue, { recursive: true, force: true })
    assert.equal(retryPendingWakes(), 0)
    assert.equal(existsSync(files.queue), false)
  })
})

test('turn end for the commander itself or an unbound session wakes nobody', async (t) => {
  await withHome(t, async (harness, home) => {
    seedFleetState(home, { tasks: [fleetTask()] })
    harness.emit('session/event', { id: 'session-commander' }, { type: 'turn/end' })
    harness.emit('session/event', { id: 'session-unbound' }, { type: 'turn/end' })
    harness.emit('session/event', { id: 'session-worker' }, { type: 'assistant/message', data: {} })
    assert.equal(readJsonl(notifyFiles(home).queue).length, 0)
  })
})

// ---------------------------------------------------------------------------
// R1/R3 (proactive reporting): suppressed turn-ends are summarized, and the
// relay resumes an idle/closed session instead of dead-lettering its wake-up.
// ---------------------------------------------------------------------------

test('R1: a suppressed turn-end is recorded in the pending summary and queryable', async (t) => {
  await withHome(t, async (harness, home) => {
    seedFleetState(home, { tasks: [fleetTask({ status: 'passed' })] })
    harness.emit('session/event', { id: 'session-worker' }, { type: 'turn/end' })
    const file = join(home, 'dsh-fleet', 'pending-summary.jsonl')
    const lines = readJsonl(file)
    assert.equal(lines.length, 1, 'every suppression leaves a durable line')
    assert.equal(lines[0].state, 'open')
    assert.equal(lines[0].delivery, 'suppressed')
    assert.equal(lines[0].reason, 'card-terminal')
    assert.equal(lines[0].taskId, 'T01')
    const summary = readPendingSummary(file)
    assert.equal(summary.length, 1)
    assert.equal(summary[0].kind, 'turn-end')
    const route = await callRoute(harness.route('/fleet/api/pending'))
    assert.equal(route.status, 200)
    assert.equal(route.json.count, 1)
    assert.equal(route.json.items[0].taskId, 'T01')
    assert.equal(route.json.file, file)
    assert.equal((await callRoute(harness.route('/fleet/api/pending'), { method: 'POST' })).status, 405)
    // The state GET carries the same summary so the command center can pin it
    // without a second request.
    const state = await callRoute(harness.route('/fleet/api/state'))
    assert.equal(state.json.pending.length, 1)
  })
})

test('R1: a delivered turn-end resolves the pending item and delivery is classified', async (t) => {
  await withHome(t, async (harness, home) => {
    seedFleetState(home, { tasks: [fleetTask({ status: 'passed' })] })
    harness.emit('session/event', { id: 'session-worker' }, { type: 'turn/end' })
    const file = join(home, 'dsh-fleet', 'pending-summary.jsonl')
    assert.equal(readPendingSummary(file).length, 1)
    // A new round with a normal card sends and closes its own item.
    seedFleetState(home, { tasks: [fleetTask({ round: 2 })] })
    harness.emit('session/event', { id: 'session-worker' }, { type: 'turn/end' })
    assert.equal(readPendingSummary(file).length, 1, 'round 1 stays open, round 2 is sent')
    assert.equal(readPendingSummary(file)[0].round, 1)
    const log = readJsonl(join(home, 'dsh-fleet', 'turn-end.log'))
    assert.deepEqual(log.map((line) => line.delivery), ['suppressed', 'sent'])
    assert.equal(turnEndDelivery({ outcome: 'skipped', reason: 'no-commander' }), 'suppressed')
    assert.equal(turnEndDelivery({ outcome: 'pending', reason: 'queue-failed' }), 'failed')
    assert.equal(turnEndDelivery({ outcome: 'sent', reason: 'queued' }), 'sent')
  })
})

test('R3: the relay resumes an idle session and logs the wake source', async (t) => {
  const dir = mkdtempSync(join(tmpdir(), 'dsh-fleet-resume-'))
  const home = join(dir, 'home')
  process.env.DSH_HOME = home
  t.after(() => {
    rmSync(dir, { recursive: true, force: true })
    delete process.env.DSH_HOME
  })
  const paths = relayPaths(dir)
  writeFileSync(paths.queue, JSON.stringify({
    id: 'fleet-report-t01-r1', sessionId: 'session-idle', text: '【Fleet 汇报】T01 …',
  }) + '\n', 'utf8')
  const calls = []
  const resumes = []
  const agents = {
    get: () => undefined,
    resume: async (options) => {
      resumes.push(options.resumeSessionId)
      return { agent: { followup: (input) => { calls.push(input) } } }
    },
  }
  assert.equal(await drainRelayQueue(agents, paths), 1)
  assert.deepEqual(resumes, ['session-idle'], 'the persisted session is resumed, not dead-lettered')
  assert.equal(calls.length, 1)
  assert.equal(calls[0].content[0].text, '【Fleet 汇报】T01 …')
  const log = readJsonl(paths.log).at(-1)
  assert.equal(log.outcome, 'delivered')
  assert.equal(log.wake, 'resumed')
  assert.equal(existsSync(paths.dead), false)
})

test('R3: an unresumable target falls back to the pending summary with a log reason', async (t) => {
  const dir = mkdtempSync(join(tmpdir(), 'dsh-fleet-resume-fail-'))
  const home = join(dir, 'home')
  process.env.DSH_HOME = home
  t.after(() => {
    rmSync(dir, { recursive: true, force: true })
    delete process.env.DSH_HOME
  })
  const paths = relayPaths(dir)
  writeFileSync(paths.queue, JSON.stringify({
    id: 'fleet-wake-t09-r1', sessionId: 'session-closed', text: '【Fleet 完成唤醒】…',
  }) + '\n', 'utf8')
  const agents = {
    get: () => undefined,
    resume: async () => { throw new Error('session persistence unavailable') },
  }
  assert.equal(await drainRelayQueue(agents, paths), 0)
  const pending = readPendingSummary(join(home, 'dsh-fleet', 'pending-summary.jsonl'))
  assert.equal(pending.length, 1)
  assert.equal(pending[0].kind, 'relay')
  assert.match(pending[0].reason, /resume failed/)
  const log = readJsonl(paths.log).at(-1)
  assert.equal(log.wake, 'none')
  assert.equal(log.fallback, 'pending-summary')
  assert.match(log.outcome, /no live agent/)
  assert.equal(readJsonl(paths.queue).length, 1, 'the queue still retries the delivery')
})

test('R5: a reminder is dropped at delivery when the card is already final', async (t) => {
  await withHome(t, async (harness, home) => {
    seedFleetState(home, { tasks: [fleetTask({ id: 'T07', status: 'passed', round: 1 })] })
    const dir = join(home, 'dsh-fleet')
    const paths = relayPaths(dir)
    writeFileSync(join(dir, 'pending-summary.jsonl'), JSON.stringify({
      key: 'unreported:T07:1', kind: 'unreported', taskId: 'T07', round: 1,
      state: 'open', reason: 'verifying 已 20 分钟', at: '2026-01-01T00:00:00.000Z',
    }) + '\n', 'utf8')
    writeFileSync(join(dir, 'reminder-alerts.jsonl'), JSON.stringify({
      key: 'REMINDER:T07:1', taskId: 'T07', round: 1, state: 'sent',
      via: 'reminder', at: '2026-01-01T00:00:00.000Z',
    }) + '\n', 'utf8')
    writeFileSync(paths.queue, JSON.stringify({
      id: 'fleet-reminder-reminder-t07-1',
      sessionId: 'session-commander',
      text: '【Fleet 提醒】T07 第1轮 状态=verifying 已 20 分钟未汇报；请立即汇报。',
      source: 'fleet-reminder',
      taskId: 'T07', round: 1, kind: 'unreported',
      ledger: 'reminder', ledgerKey: 'REMINDER:T07:1',
    }) + '\n', 'utf8')
    const calls = []
    const agents = { get: () => ({ agent: { followup: (input) => { calls.push(input) } } }) }
    assert.equal(await drainRelayQueue(agents, paths), 0, 'a final card must not be woken')
    assert.equal(calls.length, 0)
    const log = readJsonl(paths.log).at(-1)
    assert.equal(log.dropped, true)
    assert.match(log.outcome, /dropped: task passed/)
    assert.equal(readPendingSummary(join(dir, 'pending-summary.jsonl')).length, 0,
      'the pinned item is resolved')
    const reminder = readJsonl(join(dir, 'reminder-alerts.jsonl')).at(-1)
    assert.equal(reminder.state, 'resolved')
    assert.match(String(reminder.reason), /task passed/)
    assert.equal(readJsonl(paths.queue).length, 0, 'the stale line is consumed, not retried')
  })
})

test('R5: a reminder for a non-final card is still delivered', async (t) => {
  await withHome(t, async (harness, home) => {
    seedFleetState(home, { tasks: [fleetTask({ id: 'T08', status: 'verifying', round: 1 })] })
    const dir = join(home, 'dsh-fleet')
    const paths = relayPaths(dir)
    writeFileSync(paths.queue, JSON.stringify({
      id: 'fleet-reminder-reminder-t08-1',
      sessionId: 'session-commander',
      text: '【Fleet 提醒】T08 第1轮 状态=verifying 已 20 分钟未汇报；请立即汇报。',
      source: 'fleet-reminder', taskId: 'T08', round: 1, kind: 'unreported',
      ledger: 'reminder', ledgerKey: 'REMINDER:T08:1',
    }) + '\n', 'utf8')
    const calls = []
    const agents = { get: () => ({ agent: { followup: (input) => { calls.push(input) } } }) }
    assert.equal(await drainRelayQueue(agents, paths), 1)
    assert.equal(calls.length, 1)
    assert.equal(readJsonl(paths.log).at(-1).outcome, 'delivered')
  })
})

function readState(home) {
  return JSON.parse(readFileSync(join(home, 'dsh-fleet', 'state.json'), 'utf8'))
}

// ---------------------------------------------------------------------------
// N8: archive visibility — durable flag, host sweep, old-state compatibility
// ---------------------------------------------------------------------------

test('old state without archivedAt still reads and is not rewritten by a GET', async (t) => {
  await withHome(t, async (harness, home) => {
    seedFleetState(home, { tasks: [fleetTask({ status: 'running' })] })
    const file = join(home, 'dsh-fleet', 'state.json')
    const before = readFileSync(file, 'utf8')
    const got = await callRoute(harness.route('/fleet/api/state'))
    assert.equal(got.status, 200)
    assert.equal(got.json.state.tasks.length, 1)
    assert.equal('archivedAt' in got.json.state.tasks[0], false, 'the absent field stays absent')
    assert.equal(readFileSync(file, 'utf8'), before, 'a GET never rewrites state')
  })
})

test('a state POST keeps archivedAt and the card metadata fields', async (t) => {
  await withHome(t, async (harness, home) => {
    const archivedAt = '2026-11-30T00:00:00.000Z'
    const posted = await callRoute(harness.route('/fleet/api/state'), {
      method: 'POST',
      body: JSON.stringify({
        tasks: [fleetTask({
          id: 'T1',
          archivedAt,
          executor: 'worker',
          exception: 'readonly',
          note: '等复核',
          evidence: ['a.md', { path: 'b.json', recordedAt: '2026-11-01T00:00:00.000Z' }],
          source: 'fleetd-report',
        })],
      }),
    })
    assert.equal(posted.json.ok, true)
    const task = posted.json.state.tasks[0]
    assert.equal(task.archivedAt, archivedAt, 'the UI archive flag survives the host whitelist')
    assert.equal(task.executor, 'worker')
    assert.equal(task.exception, 'readonly')
    assert.equal(task.note, '等复核')
    assert.equal(task.evidence.length, 2)
    assert.equal(task.source, 'fleetd-report')
    assert.ok(readState(home).tasks[0].archivedAt === archivedAt)
  })
})

test('FLEET_ARCHIVE_HOURS falls back to 24 on missing or junk input', () => {
  assert.equal(DEFAULT_ARCHIVE_HOURS, 24)
  assert.equal(archiveHoursFromEnv({}), 24)
  assert.equal(archiveHoursFromEnv({ FLEET_ARCHIVE_HOURS: '' }), 24)
  assert.equal(archiveHoursFromEnv({ FLEET_ARCHIVE_HOURS: '6' }), 6)
  assert.equal(archiveHoursFromEnv({ FLEET_ARCHIVE_HOURS: '0' }), 0)
  assert.equal(archiveHoursFromEnv({ FLEET_ARCHIVE_HOURS: '-3' }), 24)
  assert.equal(archiveHoursFromEnv({ FLEET_ARCHIVE_HOURS: 'nope' }), 24)
})

// ---------------------------------------------------------------------------
// MODELBAL1: new ordinary sessions rotate across provider plans
// ---------------------------------------------------------------------------

/** Minimal fake of the DSH Agent surface the balancer is allowed to touch. */
function modelBalancerAgent(sessionId, options = {}) {
  const selections = []
  const calls = { followup: 0, inject: 0 }
  const agent = {
    id: sessionId,
    session: {
      id: sessionId,
      header: { isSeeded: false, delegationDepth: 0, ...(options.header ?? {}) },
      snapshotEvents: () => options.events ?? [],
    },
    model: {
      select: (selection) => {
        if (options.selectError !== undefined) throw options.selectError
        selections.push(selection)
      },
    },
    followup: () => { calls.followup += 1 },
    inject: () => { calls.inject += 1 },
  }
  return { agent, selections, calls }
}

function modelBalancerConfig(home, value) {
  const dir = join(home, 'dsh-fleet')
  mkdirSync(dir, { recursive: true })
  writeFileSync(join(dir, 'model-balancer.json'), typeof value === 'string' ? value : JSON.stringify(value), 'utf8')
}

test('new ordinary sessions rotate across the default pool using only agent.model.select', async (t) => {
  await withHome(t, async (harness, home) => {
    assert.deepEqual(
      DEFAULT_MODEL_BALANCER_PROVIDERS.map(({ provider, model, reasoningEffort }) => ({ provider, model, reasoningEffort })),
      [
        { provider: 'fi', model: 'deepseek-v4.1-flash', reasoningEffort: 'max' },
        { provider: 'opencode-go-2', model: 'deepseek-v4.1-flash', reasoningEffort: 'max' },
      ],
    )
    assert.equal(DEFAULT_MODEL_BALANCER_PROVIDERS.some(({ provider }) => provider === 'opencode-go'), false,
      'the old exhausted opencode-go route must not enter the default rotation')

    const assigned = []
    for (const id of ['session-new-1', 'session-new-2', 'session-new-3']) {
      const probe = modelBalancerAgent(id)
      harness.emit('agent/created', { agent: probe.agent, source: 'startup' })
      assert.equal(probe.selections.length, 1, id + ' must receive exactly one selection')
      assert.equal(probe.calls.followup, 0, 'rotation must not enqueue a followup turn')
      assert.equal(probe.calls.inject, 0, 'rotation must not inject a message')
      assigned.push(probe.selections[0])
    }
    // The initial cursor is 1 (opencode-go-2) so the first new session after
    // deployment relieves the then-heavy fi quota, then the two alternate.
    assert.deepEqual(assigned.map((selection) => selection.provider), ['opencode-go-2', 'fi', 'opencode-go-2'])
    assert.deepEqual(assigned[0], { provider: 'opencode-go-2', model: 'deepseek-v4.1-flash', reasoningEffort: 'max' })
    assert.deepEqual(assigned[1], { provider: 'fi', model: 'deepseek-v4.1-flash', reasoningEffort: 'max' })

    const stateFile = join(home, 'dsh-fleet', 'model-balancer-state.json')
    const state = JSON.parse(readFileSync(stateFile, 'utf8'))
    assert.equal(state.nextIndex, 0)
    assert.equal(state.assigned, 3)
    assert.equal(state.lastAssignment.provider, 'opencode-go-2')
    assert.equal(state.lastAssignment.sessionId, 'session-new-3')
  })
})

test('rotation state persists across plugin instances and continues fi -> opencode-go-2 -> fi', async (t) => {
  await withHome(t, async (harness, home) => {
    const dir = join(home, 'dsh-fleet')
    mkdirSync(dir, { recursive: true })
    const stateFile = join(dir, 'model-balancer-state.json')
    writeFileSync(stateFile, JSON.stringify({ version: 1, nextIndex: 0, assigned: 0 }), 'utf8')

    const first = modelBalancerAgent('session-persist-1')
    harness.emit('agent/created', { agent: first.agent, source: 'startup' })
    assert.equal(first.selections[0].provider, 'fi')
    assert.equal(JSON.parse(readFileSync(stateFile, 'utf8')).nextIndex, 1)

    const second = modelBalancerAgent('session-persist-2')
    harness.emit('agent/created', { agent: second.agent, source: 'startup' })
    assert.equal(second.selections[0].provider, 'opencode-go-2')
    assert.equal(JSON.parse(readFileSync(stateFile, 'utf8')).nextIndex, 0)

    const third = modelBalancerAgent('session-persist-3')
    harness.emit('agent/created', { agent: third.agent, source: 'startup' })
    assert.equal(third.selections[0].provider, 'fi')
    let persisted = JSON.parse(readFileSync(stateFile, 'utf8'))
    assert.equal(persisted.nextIndex, 1)
    assert.equal(persisted.assigned, 3)

    // A fresh apply() is the plugin hot-reload/restart path: it must read the
    // cursor from disk rather than starting the alternation over.
    harness.dispose()
    const reloaded = createHarness()
    try {
      const fourth = modelBalancerAgent('session-persist-4')
      reloaded.emit('agent/created', { agent: fourth.agent, source: 'startup' })
      assert.equal(fourth.selections[0].provider, 'opencode-go-2')
      persisted = JSON.parse(readFileSync(stateFile, 'utf8'))
      assert.equal(persisted.nextIndex, 0)
      assert.equal(persisted.assigned, 4)
      assert.equal(persisted.lastAssignment.sessionId, 'session-persist-4')
    } finally {
      reloaded.dispose()
    }
  })
})

test('resumed, cleared, compacted, forked, side, rewind, subagent and pre-selected sessions are untouched', async (t) => {
  await withHome(t, async (harness, home) => {
    const cases = [
      { label: 'resume', source: 'resume', options: {} },
      { label: 'clear', source: 'clear', options: {} },
      { label: 'compact', source: 'compact', options: {} },
      { label: 'subagent', source: 'startup', options: { header: { origin: 'subagent' } } },
      { label: 'side conversation', source: 'startup', options: { header: { origin: 'side' } } },
      { label: 'rewind child', source: 'startup', options: { header: { origin: 'rewind' } } },
      { label: 'seeded fork', source: 'startup', options: { header: { isSeeded: true } } },
      { label: 'delegation child', source: 'startup', options: { header: { delegationDepth: 1 } } },
      {
        label: 'already selected',
        source: 'startup',
        options: { events: [{ type: 'model/selection', data: { provider: 'fi', model: 'deepseek-v4.1-flash', reasoningEffort: 'max' } }] },
      },
    ]
    for (const [index, entry] of cases.entries()) {
      const probe = modelBalancerAgent('session-skip-' + index, entry.options)
      harness.emit('agent/created', { agent: probe.agent, source: entry.source })
      assert.equal(probe.selections.length, 0, entry.label + ' must not be reassigned')
      assert.equal(probe.calls.followup, 0)
      assert.equal(probe.calls.inject, 0)
    }
    assert.equal(existsSync(join(home, 'dsh-fleet', 'model-balancer-state.json')), false,
      'skipped sessions must not consume a rotation slot')

    // Both delegationDepth=0 (the default fake header) and an absent value are
    // top-level sessions and do rotate. This is the first real assignment.
    const fresh = modelBalancerAgent('session-skip-fresh', { header: { delegationDepth: undefined } })
    harness.emit('agent/created', { agent: fresh.agent, source: 'startup' })
    assert.equal(fresh.selections[0].provider, 'opencode-go-2')
    assert.equal(JSON.parse(readFileSync(join(home, 'dsh-fleet', 'model-balancer-state.json'), 'utf8')).assigned, 1)
  })
})

test('the provider pool, optional effort and stateFile override come from the editable config', async (t) => {
  await withHome(t, async (harness, home) => {
    const dir = join(home, 'dsh-fleet')
    const stateFile = join(dir, 'custom', 'rotation.json')
    mkdirSync(dirname(stateFile), { recursive: true })
    writeFileSync(stateFile, JSON.stringify({ version: 1, nextIndex: 0, assigned: 0 }), 'utf8')
    modelBalancerConfig(home, {
      providers: [
        { provider: 'fi', model: 'deepseek-v4.1-flash', reasoningEffort: 'high' },
        { provider: 'opencode-go-2', model: 'deepseek-v4.1-flash', reasoningEffort: 'max' },
        { provider: 'third-plan', model: 'third-model' },
      ],
      stateFile: 'custom/rotation.json',
    })

    const assigned = []
    for (const id of ['session-config-1', 'session-config-2', 'session-config-3']) {
      const probe = modelBalancerAgent(id)
      harness.emit('agent/created', { agent: probe.agent, source: 'startup' })
      assigned.push(probe.selections[0])
    }
    assert.deepEqual(assigned, [
      { provider: 'fi', model: 'deepseek-v4.1-flash', reasoningEffort: 'high' },
      { provider: 'opencode-go-2', model: 'deepseek-v4.1-flash', reasoningEffort: 'max' },
      { provider: 'third-plan', model: 'third-model' },
    ])
    assert.equal('reasoningEffort' in assigned[2], false, 'an omitted effort stays omitted')
    assert.equal(existsSync(join(dir, 'model-balancer-state.json')), false, 'the stateFile override is honored')
    const state = JSON.parse(readFileSync(stateFile, 'utf8'))
    assert.equal(state.assigned, 3)
    assert.equal(state.nextIndex, 0)
    assert.equal(state.lastAssignment.provider, 'third-plan')
  })
})

test('adding a provider to the config takes effect on later sessions without reloading the plugin', async (t) => {
  await withHome(t, async (harness, home) => {
    const two = [
      { provider: 'alpha', model: 'alpha-1' },
      { provider: 'beta', model: 'beta-1' },
    ]
    modelBalancerConfig(home, { providers: two })
    const first = modelBalancerAgent('session-dynamic-1')
    harness.emit('agent/created', { agent: first.agent, source: 'startup' })
    assert.equal(first.selections[0].provider, 'beta', 'an unconfigured state starts at the second pool entry')

    modelBalancerConfig(home, { providers: [...two, { provider: 'gamma', model: 'gamma-1' }] })
    const providers = []
    for (const id of ['session-dynamic-2', 'session-dynamic-3', 'session-dynamic-4']) {
      const probe = modelBalancerAgent(id)
      harness.emit('agent/created', { agent: probe.agent, source: 'startup' })
      providers.push(probe.selections[0].provider)
    }
    assert.deepEqual(providers, ['alpha', 'beta', 'gamma'])
    const state = JSON.parse(readFileSync(join(home, 'dsh-fleet', 'model-balancer-state.json'), 'utf8'))
    assert.equal(state.assigned, 4)
    assert.equal(state.nextIndex, 0)
  })
})

test('a corrupt rotation state warns and recovers at the initial index', async (t) => {
  await withHome(t, async (harness, home) => {
    const dir = join(home, 'dsh-fleet')
    mkdirSync(dir, { recursive: true })
    const stateFile = join(dir, 'model-balancer-state.json')
    writeFileSync(stateFile, JSON.stringify({ version: 1, nextIndex: 'not-a-number', assigned: 9 }), 'utf8')

    const warnings = []
    const originalWarn = console.warn
    console.warn = (...args) => { warnings.push(args.map(String).join(' ')) }
    try {
      const first = modelBalancerAgent('session-corrupt-state')
      harness.emit('agent/created', { agent: first.agent, source: 'startup' })
      assert.equal(first.selections[0].provider, 'opencode-go-2')
      assert.ok(warnings.some((line) => line.includes('invalid nextIndex')))
    } finally {
      console.warn = originalWarn
    }
    const recovered = JSON.parse(readFileSync(stateFile, 'utf8'))
    assert.equal(recovered.nextIndex, 0)
    assert.equal(recovered.assigned, 1, 'a corrupt counter does not poison the recovered state')
  })
})

test('a state write failure warns and keeps rotating in memory', async (t) => {
  await withHome(t, async (harness, home) => {
    const dir = join(home, 'dsh-fleet')
    mkdirSync(dir, { recursive: true })
    writeFileSync(join(dir, 'blocked'), 'a file, not a directory', 'utf8')
    modelBalancerConfig(home, {
      providers: DEFAULT_MODEL_BALANCER_PROVIDERS.map((candidate) => ({ ...candidate })),
      stateFile: 'blocked/state.json',
    })

    const warnings = []
    const originalWarn = console.warn
    console.warn = (...args) => { warnings.push(args.map(String).join(' ')) }
    try {
      const assigned = []
      for (const id of ['session-unwritable-1', 'session-unwritable-2', 'session-unwritable-3']) {
        const probe = modelBalancerAgent(id)
        harness.emit('agent/created', { agent: probe.agent, source: 'startup' })
        assigned.push(probe.selections[0].provider)
      }
      assert.deepEqual(assigned, ['opencode-go-2', 'fi', 'opencode-go-2'])
      assert.ok(warnings.some((line) => line.includes('could not persist state') && line.includes('continuing in memory')),
        'the write failure must be recorded as a warning')
    } finally {
      console.warn = originalWarn
    }

    const status = await callRoute(harness.route('/fleet/api/model-balancer'))
    assert.equal(status.status, 200)
    assert.equal(status.json.assigned, 3, 'the in-memory count survives the failed write')
    assert.equal(status.json.nextIndex, 0)
    assert.deepEqual(status.json.recent.map((entry) => entry.provider), ['opencode-go-2', 'fi', 'opencode-go-2'])
    assert.match(status.json.warning, /could not persist state/)
  })
})

test('a throwing model.select is contained and does not consume a rotation slot', async (t) => {
  await withHome(t, async (harness, home) => {
    const warnings = []
    const originalWarn = console.warn
    console.warn = (...args) => { warnings.push(args.map(String).join(' ')) }
    try {
      const bad = modelBalancerAgent('session-bad-select', { selectError: new Error('select exploded') })
      assert.doesNotThrow(() => harness.emit('agent/created', { agent: bad.agent, source: 'startup' }))
      assert.equal(bad.selections.length, 0)
      assert.ok(warnings.some((line) => line.includes('assignment skipped') && line.includes('select exploded')))
      assert.equal(existsSync(join(home, 'dsh-fleet', 'model-balancer-state.json')), false,
        'a failed selection must not persist a consumed slot')

      const good = modelBalancerAgent('session-after-failed-select')
      harness.emit('agent/created', { agent: good.agent, source: 'startup' })
      assert.equal(good.selections[0].provider, 'opencode-go-2', 'the next healthy session retries the same slot')
    } finally {
      console.warn = originalWarn
    }
  })
})

test('malformed config and malformed agent/created payloads fall back without throwing', async (t) => {
  await withHome(t, async (harness, home) => {
    modelBalancerConfig(home, '{not valid json')
    const warnings = []
    const originalWarn = console.warn
    console.warn = (...args) => { warnings.push(args.map(String).join(' ')) }
    try {
      const payloads = [
        undefined,
        null,
        'startup',
        {},
        { source: 'startup' },
        { source: 'startup', agent: null },
        { source: 'startup', agent: { session: { header: {} } } },
        { source: 'startup', agent: { session: { id: 'session-no-model', header: { isSeeded: false } }, model: {} } },
      ]
      for (const payload of payloads) {
        assert.doesNotThrow(() => harness.emit('agent/created', payload))
      }
      const first = modelBalancerAgent('session-after-malformed')
      harness.emit('agent/created', { agent: first.agent, source: 'startup' })
      assert.equal(first.selections[0].provider, 'opencode-go-2', 'a broken config still rotates on built-in providers')
      assert.ok(warnings.some((line) => line.includes('could not read config')), 'the bad config is reported')
    } finally {
      console.warn = originalWarn
    }
  })
})

test('disposing the plugin unregisters the agent/created listener', async (t) => {
  await withHome(t, async (harness) => {
    const before = modelBalancerAgent('session-dispose-before')
    harness.emit('agent/created', { agent: before.agent, source: 'startup' })
    assert.equal(before.selections.length, 1)

    harness.dispose()
    const after = modelBalancerAgent('session-dispose-after')
    harness.emit('agent/created', { agent: after.agent, source: 'startup' })
    assert.equal(after.selections.length, 0, 'a disposed listener must never select a model')
    assert.equal(after.calls.followup, 0)
    assert.equal(after.calls.inject, 0)
  })
})

test('the read-only model-balancer route reports pool, cursor and recent assignments', async (t) => {
  await withHome(t, async (harness, home) => {
    const route = harness.route('/fleet/api/model-balancer')
    const initial = await callRoute(route)
    assert.equal(initial.status, 200)
    assert.equal(initial.json.ok, true)
    assert.equal(initial.json.configFile, modelBalancerConfigFile())
    assert.equal(initial.json.stateFile, join(home, 'dsh-fleet', 'model-balancer-state.json'))
    assert.deepEqual(initial.json.providers, DEFAULT_MODEL_BALANCER_PROVIDERS)
    assert.equal(initial.json.nextIndex, 1)
    assert.deepEqual(initial.json.nextProvider, {
      provider: 'opencode-go-2', model: 'deepseek-v4.1-flash', reasoningEffort: 'max',
    })
    assert.equal(initial.json.assigned, 0)
    assert.equal(initial.json.lastAssignment, null)
    assert.deepEqual(initial.json.recent, [])

    const agent = modelBalancerAgent('session-route-1')
    harness.emit('agent/created', { agent: agent.agent, source: 'startup' })
    const after = await callRoute(route)
    assert.equal(after.json.nextIndex, 0)
    assert.equal(after.json.nextProvider.provider, 'fi')
    assert.equal(after.json.assigned, 1)
    assert.equal(after.json.lastAssignment.sessionId, 'session-route-1')
    assert.equal(after.json.lastAssignment.provider, 'opencode-go-2')
    assert.deepEqual(after.json.recent.map((entry) => entry.sessionId), ['session-route-1'])

    const repeat = await callRoute(route)
    assert.equal(repeat.json.assigned, 1, 'reading the route must not advance the cursor')
    assert.equal(repeat.json.nextIndex, 0)
    const post = await callRoute(route, { method: 'POST', body: '{}' })
    assert.equal(post.status, 405)
  })
})
