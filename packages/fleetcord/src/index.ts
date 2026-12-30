/**
 * dsh-fleet — HOST half (Node side).
 *
 * Owns the command center's small persistent state (tasks / commander session /
 * briefing records) and exposes it through fenced JSON routes. The browser half
 * reads and writes it.
 *
 * State file: $DSH_HOME/dsh-fleet/state.json (falls back to ~/.dsh/...).
 * Written atomically (tmp + rename) and never contains credentials.
 *
 * Route prefix is plugin-owned `/fleet/api/*`; the host's own `/api/*` is
 * off limits (duplicate prefix routes can fail the whole plugin tree).
 */

import { createHash, randomUUID } from 'node:crypto'
import { appendFileSync, existsSync, mkdirSync, readFileSync, readdirSync, renameSync, statSync, unlinkSync, writeFileSync } from 'node:fs'
import { homedir } from 'node:os'
import { dirname, isAbsolute, join, resolve } from 'node:path'
import { BRIEFING } from './briefing.generated.js'

interface HttpRequestLike {
  method?: string
  url?: string
  headers: Record<string, string | string[] | undefined>
  on?: (event: string, listener: (...args: unknown[]) => void) => void
}

interface HttpResponseLike {
  writeHead(status: number, headers?: Record<string, string>): void
  end(body?: string | Uint8Array): void
}

interface WebServerService {
  register(route: {
    kind: 'exact' | 'prefix'
    path: string
    /** Host-enforced admission policy; omitted routes default to 'required' in DSH. */
    auth?: 'anonymous' | 'required' | 'deny'
    handler: (req: HttpRequestLike, res: HttpResponseLike) => void | Promise<void>
  }): () => void
}

/** Subset of the host `agents` service (dsh-agent): live handles by session id. */
interface AgentHandleLike {
  agent?: { inject?(input: unknown): unknown }
  inject?(input: unknown): unknown
}

interface AgentsService {
  get?(id: string): AgentHandleLike | undefined
}

interface HostContext {
  agents?: AgentsService
  effect(callback: () => (() => void | Promise<void>) | void, label: string): void
  inject(services: string[], callback: (scoped: HostContext) => void): void
  webServer: WebServerService
  /** String-keyed host event bus; absent in some compositions. */
  on?(event: string, listener: (...args: any[]) => void): () => void
  /** Host service used by the new-Session bridge; absent in some compositions. */
  sessionController?: SessionControllerLike
}

interface SessionEventLike {
  type?: string
  seq?: number
  time?: number
  data?: unknown
}

export const name = 'fleetcord'
export const inject = ['webServer']

const MAX_BODY = 512 * 1024
/** A relayed instruction is a message, not a document; keep it bounded. */
const MAX_RELAY_TEXT = 8000
/** Append-only pending summary shared with tools/fleetd.py (see readPendingSummary). */
const PENDING_SUMMARY_FILE = 'pending-summary.jsonl'

/**
 * Content hash of the injected briefing. Stored per session so a reload can
 * tell "same protocol already injected" from "the doc changed, inject again".
 */
export const BRIEFING_VERSION = createHash('sha256').update(BRIEFING).digest('hex').slice(0, 16)

export interface BriefingRecord {
  version: string
  injectedAt: string
}

export interface FleetState {
  version: 2
  commanderSessionId: string | null
  briefings: Record<string, BriefingRecord>
  tasks: FleetTask[]
  /** Session ids the operator removed from the left column (the session itself stays alive). */
  hiddenSessions: string[]
  updatedAt: string
}

export interface FleetTask {
  id: string
  title: string
  workspace: string
  workerSessionId: string
  /** Session that emitted the report (normally the commander). Never a worker guess. */
  reporterSessionId?: string
  status: 'queued' | 'dispatched' | 'running' | 'verifying' | 'rework' | 'needs_decision' | 'blocked' | 'passed' | 'failed' | 'paused'
  round: number
  updatedAt: string
  /** Durable archive flag (ISO). Absent on old state and on live cards. */
  archivedAt?: string
  /** Who executes the card; absent means "derive it from the bindings". */
  executor?: 'worker' | 'commander' | 'unassigned'
  /** Operator exception class; absent/none means no badge. */
  exception?: 'readonly' | 'firefight' | 'none'
  note?: string
  evidence?: unknown[]
  source?: string
  /** Parsed from the markdown report's 验收 line (✅/❌ counts). */
  acceptance?: { passed: number; failed: number }
  /** Session-feed seq per reporting session; seq only orders events within one session. */
  lastEventSeqBySession?: Record<string, number>
  /** Unknown fields written by fleetd (source/reportedAt/note/evidence/…) survive a reload. */
  [key: string]: unknown
}

/** One parsed `**汇报 · T01 …**` block from an assistant message. */
export interface FleetReport {
  taskId: string
  title: string
  status: FleetTask['status']
  /** Only set when the report's 证据 line names a round. */
  round?: number
  /** Only set when the report carries an explicit `- **会话**：session-…` line. */
  workerSessionId?: string
  conclusion: string
  nextStep: string
  acceptance: { passed: number; failed: number }
}

/** Extract the model-facing text of an `assistant/message` session event. */
export function assistantMessageText(event: SessionEventLike): string | undefined {
  if (event.type !== 'assistant/message') return undefined
  const data = event.data
  if (data === null || typeof data !== 'object') return undefined
  const message = (data as { message?: unknown }).message
  if (message === null || typeof message !== 'object') return undefined
  const content = (message as { content?: unknown }).content
  if (!Array.isArray(content)) return undefined
  const parts: string[] = []
  for (const block of content) {
    if (block === null || typeof block !== 'object') continue
    const typed = block as { type?: unknown; text?: unknown }
    if (typed.type === 'text' && typeof typed.text === 'string') parts.push(typed.text)
  }
  return parts.length > 0 ? parts.join('\n') : undefined
}

/** Strip negated keyword phrases before positive matching.
 * Decisions use a short explicit form (无需决策/无需你决定) so a preceding
 * "无需返工" cannot swallow a later "需要你决策" in the same clause.
 * Rework allows a long insertion inside one clause, but stops at punctuation,
 * contrast words and decision keywords. */
function stripNegatedDecision(text: string): string {
  return text.replace(/(?:无需|无须|不需|不用|不必|不需要)(?:你)?(?:决策|拍板|决定)/g, '')
}

function stripNegatedRework(text: string): string {
  return text.replace(
    new RegExp('(?:无需|无须|不需|不用|不必|不需要)[^，。；;、\\n但然却决拍定]*返工', 'g'),
    '',
  )
}

function reportStatus(statusText: string | undefined, failed: number): FleetTask['status'] {
  const text = statusText ?? ''
  // Ordered rules: decision/failure/negative phrases win over positive substrings.
  if (/待拍板|需.*决策|待决策|需要决策|需.*拍板|需.*决定/.test(stripNegatedDecision(text))) {
    return 'needs_decision'
  }
  // An explicit "blocked" is actionable even when the same report names a
  // failed attempt: the commander must unblock, not accept a failure.
  if (/阻塞|卡住|卡死/.test(text)) return 'blocked'
  if (/失败|无法完成|已放弃|中断|无法通过|未能通过|没有通过|不能通过/.test(text)) return 'failed'
  // An explicit pause outranks a rework/mismatch word: the operator stopped it.
  if (/已暂停|暂停/.test(text)) return 'paused'
  if (/未通过|未完成|不通过|返工/.test(stripNegatedRework(text))) return 'rework'
  if (failed > 0) return 'verifying'
  if (/通过|已交付|完成/.test(text)) return 'passed'
  // Unknown status word: stay neutral rather than claiming success.
  return 'running'
}

/** Read a fixed report field, tolerating `- `, `* ` and `1. ` list markers. */
function reportField(lines: string[], label: string): string | undefined {
  const needle = '**' + label + '**'
  for (const line of lines) {
    const stripped = line.replace(/^\s*(?:[-*•]|\d+[.)])\s*/, '')
    if (!stripped.startsWith(needle)) continue
    return stripped.slice(needle.length).replace(/^[：:]\s*/, '').trim()
  }
  return undefined
}

/** Parse every complete fixed-format report block in one assistant message. */
export function parseFleetReports(text: string): FleetReport[] {
  if (!text.includes('汇报')) return []
  const lines = text.split(/\r?\n/)
  const reports: FleetReport[] = []
  let current: { heading: RegExpMatchArray; lines: string[] } | undefined
  const flush = (): void => {
    if (current === undefined) return
    const [, taskId, rawTitle, headerRest] = current.heading
    const acceptanceText = reportField(current.lines, '验收')
    const conclusion = reportField(current.lines, '结论')
    const nextStep = reportField(current.lines, '下一步')
    // A block is complete with a verdict line, or with both an explicit
    // conclusion and a next step (the newer prose format). Truncated blocks,
    // and casual mentions, stay plain chat instead of inventing a task state.
    if (acceptanceText === undefined && (conclusion === undefined || nextStep === undefined)) {
      current = undefined
      return
    }
    const statusMatch = headerRest.match(/`([^`]*)`/)
    const acceptance = acceptanceText ?? ''
    // Fixed prose counts ("4 项通过，1 项未过") win over symbol counting, so the
    // briefing can drop emoji punctuation without losing the verdict.
    const passedMatch = acceptance.match(/(\d+)\s*项通过/)
    const failedMatch = acceptance.match(/(\d+)\s*项未过/)
    const passed = passedMatch !== null
      ? Number(passedMatch[1])
      : (acceptance.match(/[✅✔✓]/g) ?? []).length
    const failed = failedMatch !== null
      ? Number(failedMatch[1])
      : (acceptance.match(/[❌✖✗×]/g) ?? []).length
    // The round comes from 证据 (or the verdict line): 下一步 may legitimately
    // mention the NEXT round.
    const evidence = reportField(current.lines, '证据') ?? ''
    const roundMatch = (evidence + ' ' + acceptance).match(/第\s*(\d+)\s*轮/)
    const sessionText = reportField(current.lines, '会话') ?? ''
    // A worker is either a top-level session ("session-…") or a subagent session
    // (bare UUID, e.g. the children Agent Teams spawns).
    const workerMatch = sessionText.match(/session-[0-9A-Za-z_-]+|[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}/i)
    reports.push({
      taskId: taskId.toUpperCase(),
      title: rawTitle.trim().replace(/`/g, ''),
      status: reportStatus(statusMatch?.[1], failed),
      round: roundMatch === null ? undefined : Number(roundMatch[1]),
      workerSessionId: workerMatch === null ? undefined : workerMatch[0],
      conclusion: reportField(current.lines, '结论') ?? '',
      nextStep: reportField(current.lines, '下一步') ?? '',
      acceptance: { passed, failed },
    })
    current = undefined
  }
  for (const line of lines) {
    const heading = line.match(/^\s*\*\*汇报\s*·\s*([A-Za-z]+-?\d+)\s+([^*]+?)\*\*(.*)$/)
    if (heading !== null) {
      flush()
      current = { heading, lines: [] }
      continue
    }
    if (current !== undefined) current.lines.push(line)
  }
  flush()
  return reports
}

/** Upsert parsed reports into the persisted task table. */
export function upsertFleetReports(
  tasks: FleetTask[],
  reports: FleetReport[],
  sessionId: string,
  nowIso: string,
  eventSeq?: number,
): FleetTask[] {
  const byId = new Map(tasks.map((task) => [task.id, task]))
  for (const report of reports) {
    const existing = byId.get(report.taskId)
    // Seq only orders events within one session; different reporters are not comparable.
    const previousSeq = existing?.lastEventSeqBySession?.[sessionId]
    if (previousSeq !== undefined && eventSeq !== undefined && eventSeq < previousSeq) continue
    const seqMap: Record<string, number> = { ...(existing?.lastEventSeqBySession ?? {}) }
    if (eventSeq !== undefined) seqMap[sessionId] = eventSeq
    byId.set(report.taskId, {
      id: report.taskId,
      title: report.title,
      workspace: existing?.workspace ?? '',
      // A report's emitter is normally the commander, so it is never used as the
      // worker binding; only an explicit 会话 field (or a previous binding) sets it.
      workerSessionId: report.workerSessionId ?? existing?.workerSessionId ?? '',
      reporterSessionId: sessionId,
      status: report.status,
      round: report.round ?? existing?.round ?? 1,
      updatedAt: nowIso,
      acceptance: report.acceptance,
      lastEventSeqBySession: Object.keys(seqMap).length > 0 ? seqMap : undefined,
    })
  }
  return [...byId.values()].sort((a, b) => a.id.localeCompare(b.id)).slice(0, 200)
}

/** A client-input failure that must not surface as an internal server error. */
class HttpError extends Error {
  readonly status: number
  constructor(status: number, message: string) {
    super(message)
    this.status = status
  }
}

function dshHome(): string {
  return process.env.DSH_HOME || join(homedir(), '.dsh')
}

function stateFile(): string {
  return join(dshHome(), 'dsh-fleet', 'state.json')
}

/** `session-<uuid>` and a bare `<uuid>` name the same Session (same rule as the client). */
function bareSessionId(id: string): string {
  return id.startsWith('session-') ? id.slice('session-'.length) : id
}

/**
 * Complete scan of session directory names, or `undefined` when any directory
 * could not be read. A partial scan must not be read as "that id is gone".
 * Scanned fresh on each call: a cached set would report a Session created or
 * removed moments ago as if it did not exist, and clearing is irreversible
 * from the client's side.
 */
function knownSessionIds(): Set<string> | undefined {
  const workspaces = readdirDirs(join(dshHome(), 'sessions'))
  if (workspaces === undefined) return undefined
  const ids = new Set<string>()
  for (const workspace of workspaces) {
    const entries = readdirDirs(join(dshHome(), 'sessions', workspace))
    if (entries === undefined) return undefined
    for (const entry of entries) if (entry !== '') ids.add(bareSessionId(entry))
  }
  return ids
}

function readdirDirs(path: string): string[] | undefined {
  try {
    return readdirSync(path, { withFileTypes: true })
      .filter((entry) => entry.isDirectory())
      .map((entry) => entry.name)
  } catch {
    return undefined
  }
}

/**
 * A stored worker binding is kept only when that session exists (in either id
 * spelling) and is not the reporter/commander. An incomplete scan keeps the
 * bindings untouched instead of clearing valid ones.
 */
function sanitizeTaskBindings(tasks: FleetTask[], state: FleetState): FleetTask[] {
  const ids = knownSessionIds()
  if (ids === undefined) return tasks
  const commander = state.commanderSessionId === null ? undefined : bareSessionId(state.commanderSessionId)
  let changed = false
  const next = tasks.map((task) => {
    const worker = task.workerSessionId
    if (worker === '') return task
    const key = bareSessionId(worker)
    const reporter = task.reporterSessionId === undefined ? undefined : bareSessionId(task.reporterSessionId)
    if (ids.has(key) && key !== reporter && key !== commander) return task
    changed = true
    return { ...task, workerSessionId: '' }
  })
  return changed ? next : tasks
}

function normalizeBriefings(raw: unknown): Record<string, BriefingRecord> {
  const briefings: Record<string, BriefingRecord> = {}
  if (raw === null || typeof raw !== 'object' || Array.isArray(raw)) return briefings
  for (const [sessionId, value] of Object.entries(raw as Record<string, unknown>)) {
    if (sessionId === '') continue
    const record = value as { version?: unknown; injectedAt?: unknown } | null
    if (record === null || typeof record !== 'object') continue
    if (typeof record.version !== 'string' || typeof record.injectedAt !== 'string') continue
    briefings[sessionId] = { version: record.version, injectedAt: record.injectedAt }
  }
  return briefings
}

function emptyState(): FleetState {
  return {
    version: 2,
    commanderSessionId: null,
    briefings: {},
    tasks: [],
    hiddenSessions: [],
    updatedAt: new Date().toISOString(),
  }
}

/** Sidebar removals are presentation state: ids only, deduped and bounded. */
function normalizeHiddenSessions(raw: unknown): string[] {
  if (!Array.isArray(raw)) return []
  const seen = new Set<string>()
  for (const value of raw) {
    if (typeof value !== 'string' || value === '') continue
    seen.add(value)
    if (seen.size >= 500) break
  }
  return [...seen]
}

/** Validate tasks read from disk; v1 wrote the reporter into workerSessionId. */
function normalizeTasks(raw: unknown, migrateFromV1: boolean): FleetTask[] {
  if (!Array.isArray(raw)) return []
  const tasks: FleetTask[] = []
  for (const item of raw) {
    if (item === null || typeof item !== 'object') continue
    const record = item as Record<string, unknown>
    if (typeof record.id !== 'string' || record.id === '') continue
    if (typeof record.title !== 'string' || typeof record.status !== 'string') continue
    const legacyWorker = typeof record.workerSessionId === 'string' ? record.workerSessionId : ''
    const reporter = typeof record.reporterSessionId === 'string' ? record.reporterSessionId : undefined
    const acceptance = record.acceptance as { passed?: unknown; failed?: unknown } | null | undefined
    const seqMap: Record<string, number> = {}
    const rawSeqMap = record.lastEventSeqBySession
    if (rawSeqMap !== null && typeof rawSeqMap === 'object' && !Array.isArray(rawSeqMap)) {
      for (const [seqSession, seq] of Object.entries(rawSeqMap as Record<string, unknown>)) {
        if (seqSession !== '' && typeof seq === 'number') seqMap[seqSession] = seq
      }
    }
    // v1 carried two shapes: old (workerSessionId = reporter) and the split shape
    // written by 3625d3b (reporterSessionId + real workerSessionId).
    const splitShape = reporter !== undefined
    const keepWorker = !migrateFromV1 || (splitShape && legacyWorker !== '' && legacyWorker !== reporter)
    const legacySeq = typeof record.lastEventSeq === 'number' ? record.lastEventSeq : undefined
    if (legacySeq !== undefined && reporter !== undefined && seqMap[reporter] === undefined) seqMap[reporter] = legacySeq
    // Normalize the fields this process owns, but keep everything else verbatim:
    // fleetd writes source/reportedAt/note/evidence and future fields, and a
    // whitelist rebuild would silently drop them on every GET/POST round-trip.
    const task = {
      ...record,
      id: record.id,
      title: record.title,
      workspace: typeof record.workspace === 'string' ? record.workspace : '',
      workerSessionId: keepWorker ? legacyWorker : '',
      reporterSessionId: reporter ?? (migrateFromV1 && legacyWorker !== '' ? legacyWorker : undefined),
      status: record.status as FleetTask['status'],
      round: typeof record.round === 'number' ? record.round : 1,
      updatedAt: typeof record.updatedAt === 'string' ? record.updatedAt : new Date().toISOString(),
      acceptance: acceptance !== undefined && acceptance !== null
        && typeof acceptance.passed === 'number' && typeof acceptance.failed === 'number'
        ? { passed: acceptance.passed, failed: acceptance.failed }
        : undefined,
      lastEventSeqBySession: Object.keys(seqMap).length > 0 ? seqMap : undefined,
    } as FleetTask
    if (task.reporterSessionId === undefined) delete task.reporterSessionId
    if (task.acceptance === undefined) delete task.acceptance
    if (task.lastEventSeqBySession === undefined) delete task.lastEventSeqBySession
    tasks.push(task)
  }
  return tasks
}

function readState(): FleetState {
  const file = stateFile()
  try {
    if (!existsSync(file)) return emptyState()
    const parsed = JSON.parse(readFileSync(file, 'utf8'))
    if (parsed === null || typeof parsed !== 'object') return emptyState()
    if (parsed.version !== 1 && parsed.version !== 2) return emptyState()
    const migrate = parsed.version === 1
    return {
      version: 2,
      commanderSessionId: typeof parsed.commanderSessionId === 'string' && parsed.commanderSessionId !== ''
        ? parsed.commanderSessionId
        : null,
      briefings: normalizeBriefings(parsed.briefings),
      tasks: normalizeTasks(parsed.tasks, migrate),
      hiddenSessions: normalizeHiddenSessions(parsed.hiddenSessions),
      updatedAt: typeof parsed.updatedAt === 'string' ? parsed.updatedAt : new Date().toISOString(),
    }
  } catch {
    return emptyState()
  }
}

function writeState(state: FleetState): void {
  const file = stateFile()
  mkdirSync(dirname(file), { recursive: true })
  const tmp = file + '.tmp-' + process.pid
  writeFileSync(tmp, JSON.stringify(state, null, 2), 'utf8')
  renameSync(tmp, file)
}

/** Serialize read-modify-write cycles on state.json inside this process. */
let stateMutex: Promise<unknown> = Promise.resolve()

function withStateLock<T>(work: () => T): Promise<T> {
  const run = stateMutex.then(work, work)
  stateMutex = run.then(() => undefined, () => undefined)
  return run
}

/**
 * Archiving is a view rule with a durable mark, not a delete: `archivedAt` is
 * the flag, and the age rule below is only how the flag gets set automatically.
 * A card therefore survives every archive/restore cycle in state.json, and old
 * state that never had the field stays readable (absent = not archived).
 */
export const DEFAULT_ARCHIVE_HOURS = 24
/** `FLEET_ARCHIVE_HOURS` (>= 0, default 24); invalid input falls back, never crashes. */
export function archiveHoursFromEnv(env: Record<string, string | undefined> = process.env): number {
  const raw = env.FLEET_ARCHIVE_HOURS
  if (typeof raw !== 'string' || raw.trim() === '') return DEFAULT_ARCHIVE_HOURS
  const value = Number(raw)
  return Number.isFinite(value) && value >= 0 ? value : DEFAULT_ARCHIVE_HOURS
}

export const TERMINAL_TASK_STATUSES = ['passed', 'failed', 'paused'] as const

export function isTerminalTask(task: Pick<FleetTask, 'status'>): boolean {
  return (TERMINAL_TASK_STATUSES as readonly string[]).includes(task.status)
}

/** The durable archive mark, or undefined for never-archived / malformed cards. */
export function taskArchivedAt(task: Pick<FleetTask, 'archivedAt'>): string | undefined {
  return typeof task.archivedAt === 'string' && task.archivedAt !== '' ? task.archivedAt : undefined
}

/**
 * File-drop bridge (A2A without the HTTP fence): a local process appends JSONL
 * lines `{sessionId, text, id?}` to `dsh-fleet/relay-queue.jsonl`; the host poll
 * injects each line into that live session as a user message and records the
 * outcome in `relay-log.jsonl`.
 *
 * Delivery is at-least-once and only successful lines leave the queue:
 *  - the queue is atomically renamed to `relay-queue.processing.jsonl` before
 *    delivery, so a writer appending during the drain lands in a fresh queue
 *    file instead of the batch being processed;
 *  - delivered lines are dropped;
 *  - recoverable failures (`no live agent`, a throwing inject) are appended
 *    back with `retry` / `firstAttemptAt` / `lastAttemptAt` / `lastErrorKind`,
 *    so they are never silently lost. Retries are spaced by
 *    RELAY_RETRY_INTERVAL_MS; only an offline target that just came online is
 *    delivered on the next tick. A line is dead-lettered to `relay-dead.jsonl`
 *    only after MAX_RELAY_RETRIES attempts or RELAY_RETRY_DEADLINE_MS.
 *
 * Lines are appended back instead of rewriting the queue with tmp + rename: the
 * Python writer appends without a lock, so replacing the file could drop a line
 * that lands between our read and the rename. O_APPEND never clobbers it.
 */
export interface RelayQueuePaths {
  queue: string
  log: string
  /** Lines that exhausted retries; defaults next to the queue. */
  dead?: string
}

/** Recoverable failures retry on this cadence, not on every 1.5s poll tick. */
const RELAY_RETRY_INTERVAL_MS = 10_000
/** Attempts before a line is dead-lettered (10s * 180 = 30 min). */
const MAX_RELAY_RETRIES = 180
/** Wall-clock budget from the first attempt before a line is dead-lettered. */
const RELAY_RETRY_DEADLINE_MS = 30 * 60 * 1000

export function relayQueuePaths(): RelayQueuePaths {
  const dir = join(process.env.DSH_HOME || join(homedir(), '.dsh'), 'dsh-fleet')
  return { queue: join(dir, 'relay-queue.jsonl'), log: join(dir, 'relay-log.jsonl') }
}

function relaySibling(queue: string, name: string): string {
  return join(dirname(queue), name)
}

interface RelayAgentLike {
  inject?(input: unknown): unknown
  /** Wake a live agent and start a turn (Agent API: send(next-turn, wakeup=true)). */
  followup?(input: unknown): unknown
  /** Deliver on the next step of a busy turn and wake an idle agent (Agent API: send(next-step, wakeup=true)). */
  steer?(input: unknown): unknown
}

/** The slice of `ctx.agents` the relay needs (get + optional resume). */
interface RelayAgentsLike {
  get?(id: string): unknown
  /**
   * `ctx.agents.resume({resumeSessionId})` rebuilds a persisted Session's live
   * Agent. This is what turns "no live agent" (an idle/closed conversation)
   * into a deliverable target instead of a dead letter.
   */
  resume?(options: { resumeSessionId: string }): unknown
}

interface RelayHandleLike {
  agent?: RelayAgentLike
  dispose?(): unknown
}

/** Agents resumed by the relay, kept alive so the delivered turn can run. */
const resumedRelayAgents = new Map<string, RelayHandleLike>()
/** A failed resume is retried on this cadence, not on every 1.5s poll. */
const RELAY_RESUME_COOLDOWN_MS = 10_000
const relayResumeFailedAt = new Map<string, number>()

function relayAgentOf(handle: unknown): RelayAgentLike | undefined {
  if (handle === null || handle === undefined) return undefined
  const typed = handle as RelayHandleLike
  const agent = (typed.agent ?? typed) as RelayAgentLike | undefined
  if (agent === undefined) return undefined
  return typeof agent.steer === 'function'
    || typeof agent.followup === 'function'
    || typeof agent.inject === 'function'
    ? agent
    : undefined
}

/**
 * Resolve a deliverable agent: live first, then a lazy resume of the persisted
 * Session. Returns the source so the relay log can distinguish "live" from
 * "resumed" from "unavailable" (R3).
 */
async function resolveRelayAgent(
  agents: RelayAgentsLike | undefined,
  sessionId: string,
): Promise<{ agent?: RelayAgentLike; source: 'live' | 'resumed' | 'none'; error?: string }> {
  const live = relayAgentOf(agents?.get?.(sessionId))
  if (live !== undefined) return { agent: live, source: 'live' }
  const cached = resumedRelayAgents.get(sessionId)
  const cachedAgent = relayAgentOf(cached)
  if (cachedAgent !== undefined) return { agent: cachedAgent, source: 'resumed' }
  if (typeof agents?.resume !== 'function') return { source: 'none', error: 'resume unavailable' }
  const failedAt = relayResumeFailedAt.get(sessionId)
  if (failedAt !== undefined && Date.now() - failedAt < RELAY_RESUME_COOLDOWN_MS) {
    return { source: 'none', error: 'resume retry cooldown' }
  }
  try {
    const handle = await Promise.resolve(agents.resume({ resumeSessionId: sessionId }))
    if (handle !== null && typeof handle === 'object') {
      resumedRelayAgents.set(sessionId, handle as RelayHandleLike)
    }
    const resumed = relayAgentOf(handle)
    if (resumed === undefined) {
      relayResumeFailedAt.set(sessionId, Date.now())
      return { source: 'none', error: 'resume returned no live agent' }
    }
    relayResumeFailedAt.delete(sessionId)
    return { agent: resumed, source: 'resumed' }
  } catch (error) {
    relayResumeFailedAt.set(sessionId, Date.now())
    return { source: 'none', error: 'resume failed: ' + (error instanceof Error ? error.message : String(error)) }
  }
}

/** Dispose the agents the relay resumed (plugin teardown); best effort. */
export async function disposeResumedRelayAgents(): Promise<void> {
  const handles = [...resumedRelayAgents.values()]
  resumedRelayAgents.clear()
  for (const handle of handles) {
    try { await Promise.resolve(handle.dispose?.()) } catch { /* already gone */ }
  }
}

/**
 * Deliver a relay message to a live agent. Prefer `steer` (next-step + wake):
 * a busy agent consumes it on its next step instead of leaving it queued in
 * next-turn until a long turn ends (the "Fleet report piles up in the inbox"
 * bug). Fall back to `followup` (next-turn + wake), then `inject` (no wake).
 */
function deliverToAgent(agent: RelayAgentLike, message: unknown): unknown {
  if (typeof agent.steer === 'function') return agent.steer(message)
  if (typeof agent.followup === 'function') return agent.followup(message)
  return agent.inject?.(message)
}

function appendRelayLines(file: string, lines: string[]): void {
  if (lines.length === 0) return
  mkdirSync(dirname(file), { recursive: true })
  appendFileSync(file, lines.join('\n') + '\n', 'utf8')
}

/** A crash after the rename leaves a processing batch; fold it back first. */
function recoverProcessingBatch(queue: string, processing: string): boolean {
  if (!existsSync(processing)) return true
  try {
    const leftover = readFileSync(processing, 'utf8')
    if (leftover.trim() !== '') appendRelayLines(queue, [leftover.replace(/\r?\n$/, '')])
    unlinkSync(processing)
    return true
  } catch {
    // Another drain or a stuck handle still owns it; retry the whole tick later.
    return false
  }
}

/** Tail size scanned for delivered message ids (a log may be years old). */
const RELAY_LOG_SCAN_CHARS = 4 * 1024 * 1024

/**
 * Ids the relay already delivered, per relay-log file. Report wake-ups carry a
 * STABLE id (`fleet-report-t01-r2`), so a replay (crash recovery folds a
 * processing batch back; a producer retries after a lost ack) is recognised and
 * dropped. This is the consumer-side half of the taskId+round idempotency
 * contract; `tools/fleetd.py` owns the producer-side ledger.
 *
 * The log is scanned once per process (lazily, on the first line that carries
 * an id) and then kept current in-process, because this host is the only
 * writer of `relay-log.jsonl`. That keeps a 1.5 s drain from re-reading a
 * multi-megabyte log forever.
 */
const deliveredIdCache = new Map<string, Set<string>>()

function deliveredRelayIds(logFile: string): Set<string> {
  const cached = deliveredIdCache.get(logFile)
  if (cached !== undefined) return cached
  const ids = new Set<string>()
  try {
    const raw = readFileSync(logFile, 'utf8')
    const tail = raw.length > RELAY_LOG_SCAN_CHARS ? raw.slice(raw.length - RELAY_LOG_SCAN_CHARS) : raw
    for (const line of tail.split(/\r?\n/)) {
      if (line.trim() === '') continue
      try {
        const parsed = JSON.parse(line) as { messageId?: unknown; outcome?: unknown }
        if (typeof parsed.messageId === 'string' && parsed.outcome === 'delivered') ids.add(parsed.messageId)
      } catch { /* a torn tail line is not a crash */ }
    }
  } catch { /* no log yet: nothing was delivered */ }
  deliveredIdCache.set(logFile, ids)
  return ids
}

/** One drain attempt; the caller serializes overlapping ticks. */
async function drainRelayQueueOnce(
  agents: RelayAgentsLike | undefined,
  paths: RelayQueuePaths,
): Promise<number> {
  const processing = relaySibling(paths.queue, 'relay-queue.processing.jsonl')
  const dead = paths.dead ?? relaySibling(paths.queue, 'relay-dead.jsonl')
  if (!recoverProcessingBatch(paths.queue, processing)) return 0
  if (!existsSync(paths.queue)) return 0
  try {
    renameSync(paths.queue, processing)
  } catch {
    // A writer holds the queue (Windows sharing) or another drain won: keep the
    // file untouched and let the next tick retry; nothing is cleared up front.
    return 0
  }
  const raw = existsSync(processing) ? readFileSync(processing, 'utf8') : ''
  if (raw.trim() === '') {
    try { unlinkSync(processing) } catch { /* retried by recovery next tick */ }
    return 0
  }
  const now = Date.now()
  const nowIso = new Date(now).toISOString()
  // Scanned lazily: only a line that carries a stable id needs the replay guard.
  let deliveredIds: Set<string> | undefined
  let delivered = 0
  const retryLines: string[] = []
  const deadLines: string[] = []
  for (const line of raw.split(/\r?\n/)) {
    if (line.trim() === '') continue
    let request: { id?: unknown; sessionId?: unknown; text?: unknown; retry?: unknown; firstAttemptAt?: unknown; lastAttemptAt?: unknown; lastErrorKind?: unknown; source?: unknown; taskId?: unknown; round?: unknown; kind?: unknown; ledger?: unknown; ledgerKey?: unknown }
    try {
      const parsed = JSON.parse(line)
      if (parsed === null || typeof parsed !== 'object' || Array.isArray(parsed)) throw new Error('not an object')
      request = parsed as typeof request
    } catch {
      deadLines.push(JSON.stringify({ at: nowIso, reason: 'invalid json line', raw: line.slice(0, 500) }))
      continue
    }
    const sessionId = typeof request.sessionId === 'string' ? request.sessionId : ''
    const text = typeof request.text === 'string' ? request.text.trim() : ''
    if (sessionId === '' || text === '' || text.length > MAX_RELAY_TEXT) {
      deadLines.push(JSON.stringify({
        at: nowIso,
        sessionId,
        reason: sessionId === '' ? 'missing sessionId' : (text === '' ? 'missing text' : 'text too long'),
        chars: text.length,
      }))
      continue
    }
    const attempts = typeof request.retry === 'number' && Number.isFinite(request.retry)
      ? Math.max(0, Math.floor(request.retry))
      : 0
    // Stable-id replay guard: a report wake-up that already reached the session
    // must never reach it twice (taskId+round is one delivery, period).
    const stableId = typeof request.id === 'string' ? request.id : ''
    if (stableId !== '' && (deliveredIds ??= deliveredRelayIds(paths.log)).has(stableId)) {
      try {
        appendRelayLines(paths.log, [JSON.stringify({
          at: nowIso,
          sessionId,
          messageId: stableId,
          chars: text.length,
          retry: attempts,
          outcome: 'duplicate: already delivered',
        })])
      } catch { /* logging is best effort */ }
      continue
    }
    const firstAttemptAt = typeof request.firstAttemptAt === 'string' ? Date.parse(request.firstAttemptAt) : Number.NaN
    const lastAttemptAt = typeof request.lastAttemptAt === 'string' ? Date.parse(request.lastAttemptAt) : Number.NaN
    const pastDeadline = !Number.isNaN(firstAttemptAt) && now - firstAttemptAt > RELAY_RETRY_DEADLINE_MS
    const liveAgent = relayAgentOf(agents?.get?.(sessionId))
    const canDeliver = liveAgent !== undefined
    // Only the offline -> online transition skips the interval: the operator
    // was waiting for the session and should not wait up to 10s more. A live
    // session that keeps throwing (busy/already pending) stays on the interval,
    // so 180 attempts really do cover the 30-minute budget.
    const lastFailureWasOffline = request.lastErrorKind === 'offline'
    if (!pastDeadline && attempts > 0
      && !Number.isNaN(lastAttemptAt) && now - lastAttemptAt < RELAY_RETRY_INTERVAL_MS
      && !(canDeliver && lastFailureWasOffline)) {
      retryLines.push(line)
      continue
    }
    // R3: "no live agent" means the conversation is idle/closed, not that the
    // session is gone. Resume the persisted Session before declaring it offline;
    // this is what lets a notification wake an idle commander.
    const resolved = liveAgent === undefined
      ? await resolveRelayAgent(agents, sessionId)
      : { agent: liveAgent, source: 'live' as const }
    const agent = resolved.agent
    const wakeSource = resolved.source
    const messageId = typeof request.id === 'string' && request.id !== ''
      ? request.id
      : 'fleet-relay-' + now.toString(36) + '-' + Math.random().toString(36).slice(2, 8)
    // R5/R2 delivery revalidation: a reminder/block notice may have waited in
    // the queue while the operator accepted the card. Only non-terminal,
    // non-archived cards may be woken; a stale notice is dropped and its
    // ledger key is marked resolved. Completion/report notices are NOT subject
    // to this guard (they are how the commander learns a card just became final).
    const noticeSource = typeof request.source === 'string' ? request.source : ''
    const noticeKind = typeof request.kind === 'string' ? request.kind : ''
    const noticeTaskId = typeof request.taskId === 'string' ? request.taskId.toUpperCase() : ''
    const isStaleCheckable = noticeTaskId !== '' && (
      noticeSource === 'fleet-reminder'
      || noticeSource === 'fleet-block'
      || noticeKind === 'unreported'
      || noticeKind === 'blocked'
    )
    if (isStaleCheckable) {
      const current = noticeTaskState(noticeTaskId)
      if (current.known && current.drop) {
        const reason = 'task ' + (current.status ?? 'terminal') + ' since enqueue'
        try {
          appendRelayLines(paths.log, [JSON.stringify({
            at: nowIso,
            sessionId,
            messageId,
            chars: text.length,
            retry: attempts,
            outcome: 'dropped: ' + reason,
            wake: 'stale',
            dropped: true,
            taskId: noticeTaskId,
            taskStatus: current.status,
          })])
        } catch { /* logging is best effort */ }
        resolvePendingSummary(
          noticeKind === 'blocked' ? ['block'] : ['unreported'],
          noticeTaskId,
          undefined,
          'dropped: ' + reason,
        )
        resolveNoticeLedger(
          request.ledger,
          request.ledgerKey,
          noticeTaskId,
          Number(request.round) || 0,
          'resolved: ' + reason,
        )
        continue
      }
    }
    let outcome = 'delivered'
    let recoverable = false
    let errorText = ''
    let failureKind = ''
    let fallback = ''
    if (agent === undefined) {
      const reason = resolved.error ?? 'no live agent for this session'
      outcome = 'no live agent for this session'
      recoverable = true
      errorText = outcome + '; ' + reason
      failureKind = 'offline'
      // R3 fallback: the queue keeps retrying, but the operator must see the
      // item now. The pending summary is the command center's pinned reminder;
      // a later successful delivery resolves it.
      fallback = 'pending-summary'
      ensurePendingSummary({
        key: 'relay:' + messageId,
        kind: 'relay',
        taskId: '',
        round: 0,
        state: 'open',
        reason: 'cannot wake session: ' + reason,
        sessionId,
        messageId,
        detail: text.slice(0, 200),
      })
    } else {
      try {
        const injected = deliverToAgent(agent, {
          id: messageId,
          role: 'user',
          content: [{ type: 'text', text }],
          source: { kind: 'user' },
        })
        if (injected !== null && typeof injected === 'object' && typeof (injected as { then?: unknown }).then === 'function') {
          await (injected as PromiseLike<unknown>)
        }
        delivered += 1
        deliveredIds?.add(messageId)
        resolvePendingSummary(['relay'], '', 'relay:' + messageId)
      } catch (error) {
        outcome = error instanceof Error ? error.message : String(error)
        recoverable = true
        errorText = outcome
        failureKind = 'inject'
        if (wakeSource === 'none') fallback = 'pending-summary'
      }
    }
    let deadLetter = false
    let nextRetry = attempts
    if (recoverable) {
      nextRetry = attempts + 1
      deadLetter = pastDeadline || nextRetry >= MAX_RELAY_RETRIES
      if (!deadLetter) {
        retryLines.push(JSON.stringify({
          ...request,
          id: messageId,
          retry: nextRetry,
          firstAttemptAt: Number.isNaN(firstAttemptAt) ? nowIso : new Date(firstAttemptAt).toISOString(),
          lastAttemptAt: nowIso,
          lastErrorKind: failureKind,
        }))
        outcome = 'retry ' + String(nextRetry) + '/' + String(MAX_RELAY_RETRIES) + ': ' + errorText
      }
    }
    if (deadLetter) {
      deadLines.push(JSON.stringify({
        ...request,
        id: messageId,
        retry: nextRetry,
        deadAt: nowIso,
        reason: pastDeadline ? 'retry deadline exceeded' : 'retry limit reached',
        lastError: errorText,
      }))
      outcome = 'dead-letter: ' + (pastDeadline ? 'retry deadline exceeded' : 'retry limit reached: ' + errorText)
      ensurePendingSummary({
        key: 'relay:' + messageId,
        kind: 'relay',
        taskId: '',
        round: 0,
        state: 'open',
        reason: 'dead-letter: ' + errorText,
        sessionId,
        messageId,
        detail: text.slice(0, 200),
      })
    }
    try {
      appendRelayLines(paths.log, [JSON.stringify({
        at: nowIso,
        sessionId,
        messageId,
        chars: text.length,
        retry: deadLetter ? nextRetry : (recoverable ? nextRetry : attempts),
        outcome,
        wake: wakeSource,
        ...(fallback === '' ? {} : { fallback }),
      })])
    } catch { /* logging is best effort */ }
  }
  try {
    appendRelayLines(dead, deadLines)
  } catch { /* best effort: an unwritable dead file must not stall the live queue */ }
  try {
    appendRelayLines(paths.queue, retryLines)
  } catch { /* keep the processing batch for recovery next tick */ return delivered }
  try { unlinkSync(processing) } catch { /* recovered on the next tick */ }
  return delivered
}

/** One drain per process at a time: two renames would interleave the batch. */
let relayDrainInFlight = false

export async function drainRelayQueue(
  agents: RelayAgentsLike | undefined,
  paths: RelayQueuePaths = relayQueuePaths(),
): Promise<number> {
  if (relayDrainInFlight) return 0
  relayDrainInFlight = true
  try {
    return await drainRelayQueueOnce(agents, paths)
  } finally {
    relayDrainInFlight = false
  }
}

/**
 * New-Session bridge (B′): a local process appends one JSON line
 * `{id, alias, cwd?, title?, prompt, sessionId?}` to `dsh-fleet/spawn-queue.jsonl`;
 * the host creates the Session through the internal `sessionController` service,
 * names it, delivers the first prompt and appends the outcome to
 * `dsh-fleet/spawn-result.jsonl`.
 *
 * Why a file queue: every `/fleet/api/*` route is fenced by the signed connection
 * cookie, so the sidecar CLI cannot call it. The bridge has the same trust boundary
 * as the relay queue (any local process that can write this file can start a
 * desktop-profile Session); it is not exposed over the network.
 *
 * Files are independent from the relay bridge:
 *   spawn-queue.jsonl            fleetd → host (append)
 *   spawn-queue.processing.jsonl host internal batch (crash recovery)
 *   spawn-result.jsonl           host → fleetd (append, one line per request)
 *   spawn-dead.jsonl             unparsable lines / lines without an id
 *
 * Processing is at-least-once. The caller passes a stable `sessionId` and the host
 * derives a stable prompt `requestId` from `id`, so a retried line reuses the blank
 * Session (`create` reuses a blank Session of that id) and deduplicates the prompt
 * (`hasPromptRequest`). A caller that omits `sessionId` accepts a fresh one per try.
 */
export interface SpawnQueuePaths {
  queue: string
  result: string
  /** Lines that could not be correlated; defaults next to the queue. */
  dead?: string
}

/** The slice of the host `sessionController` service this bridge uses (verified contract). */
export interface SessionControllerLike {
  /**
   * Reuses a blank Session with the same id and cwd; otherwise mints a fresh id.
   * Throws `session/conflict`, `agent-preset/conflict|not-found`,
   * `workspace/not-found`, `gateway/bad-request`, `session/workspace-attach-failed`.
   */
  create?(request: {
    sessionId?: string
    cwd?: string
    workspaceId?: string
    agentPreset?: string
  }): Promise<{ sessionId: string; agentPreset?: string }> | { sessionId: string; agentPreset?: string }
  /** `{agent}` or `{error:{code}}`; never throws for a missing Session. */
  resolveAgent?(sessionId: string): Promise<unknown> | unknown
  /** `{title,seq}`; the only supported way to set a title. */
  rename?(request: { sessionId: string; title: string }): Promise<{ title: string; seq?: number }> | { title: string; seq?: number }
  /** `{accepted:true}`; requestId is the idempotency key. Throws session/not-found, agent-busy, attachment-invalid. */
  prompt?(
    request: {
      sessionId: string
      content: Array<{ type: 'text'; text: string }>
      requestId?: string
      mode?: 'followup' | 'steer'
      clientTimeZone?: string
    },
    signal: AbortSignal,
  ): Promise<{ accepted: true }> | { accepted: true }
  /** Completion wake (N4): resolves on idle/input-required or after timeoutMs. */
  wait?(
    request: { sessionId: string; timeoutMs: number; afterSeq?: number; maxMessages?: number },
    signal: AbortSignal,
  ): Promise<{ reason: 'idle' | 'input-required' | 'timeout'; state?: unknown; output?: unknown }>
    | { reason: 'idle' | 'input-required' | 'timeout'; state?: unknown; output?: unknown }
}

export const MAX_SPAWN_PROMPT = 64 * 1024
const MAX_SPAWN_TITLE = 200
const MAX_SPAWN_ID = 128
const SPAWN_POLL_MS = 800
const DEFAULT_SPAWN_STEP_TIMEOUT_MS = 120_000

export function spawnQueuePaths(): SpawnQueuePaths {
  const dir = join(process.env.DSH_HOME || join(homedir(), '.dsh'), 'dsh-fleet')
  return { queue: join(dir, 'spawn-queue.jsonl'), result: join(dir, 'spawn-result.jsonl') }
}

interface SpawnRequest {
  id: string
  alias: string
  prompt: string
  cwd?: string
  title?: string
  sessionId?: string
  createdAt?: string
  /** ISO deadline; the host must not create a Session for an expired request. */
  expiresAt?: string
}

interface SpawnResultLine {
  id: string
  alias?: string
  ok: boolean
  sessionId?: string
  title?: string
  agentPreset?: string | null
  /** A failed rename does not fail the spawn; the operator still sees why the title is missing. */
  renameError?: { code: string; message: string }
  code?: string
  message?: string
  requestedAt?: string
  completedAt: string
}

class SpawnError extends Error {
  readonly code: string
  readonly sessionId: string | undefined

  constructor(code: string, message: string, sessionId?: string) {
    super(message)
    this.name = 'SpawnError'
    this.code = code
    this.sessionId = sessionId
  }
}

function spawnSibling(queue: string, name: string): string {
  return join(dirname(queue), name)
}

function appendSpawnLines(file: string, lines: string[]): void {
  if (lines.length === 0) return
  mkdirSync(dirname(file), { recursive: true })
  appendFileSync(file, lines.join('\n') + '\n', 'utf8')
}

/**
 * Request ids that already have a durable result line. A replayed batch must
 * not run them again: `spawn-result.jsonl` is the at-least-once ledger.
 */
function answeredSpawnIds(result: string): Set<string> {
  const ids = new Set<string>()
  if (!existsSync(result)) return ids
  try {
    for (const line of readFileSync(result, 'utf8').split(/\r?\n/)) {
      if (line.trim() === '') continue
      try {
        const value: unknown = JSON.parse(line)
        const id = value !== null && typeof value === 'object' ? (value as { id?: unknown }).id : undefined
        if (typeof id === 'string' && id !== '') ids.add(id)
      } catch {
        // A torn line is not a result; the caller still gets a fresh attempt.
      }
    }
  } catch {
    // Unreadable ledger: fall back to conservative in-memory dedupe only.
  }
  return ids
}

function spawnErrorText(error: unknown): string {
  const text = error instanceof Error ? error.message : String(error)
  return text.length > 500 ? text.slice(0, 500) : text
}

/**
 * A host contract error carries a stable code (`session/not-found`,
 * `agent-busy`, `attachment-invalid`, …). Preserve that code in the receipt
 * instead of flattening every prompt failure to `spawn/*`.
 */
function hostErrorCode(error: unknown): string | undefined {
  if (error === null || typeof error !== 'object') return undefined
  const record = error as { code?: unknown; message?: unknown }
  const shape = /^[a-z][a-z0-9-]*(\/[a-z][a-z0-9-]*)?$/
  const code = record.code
  if (typeof code === 'string' && shape.test(code)) return code
  // Some host versions prefix the contract code on the message instead of `code`.
  const message = record.message
  if (typeof message === 'string') {
    const match = message.match(/^([a-z][a-z0-9-]*(?:\/[a-z][a-z0-9-]*)?):/)
    if (match !== null) return match[1]
  }
  return undefined
}

/** Reject a step that never settles; the caller sees `spawn/timeout` instead of a hung drain. */
function withSpawnTimeout<T>(work: T | Promise<T>, ms: number, step: string, sessionId?: string): Promise<T> {
  return new Promise<T>((resolve, reject) => {
    const timer = setTimeout(() => {
      reject(new SpawnError('spawn/timeout', step + ' timed out after ' + String(ms) + 'ms', sessionId))
    }, ms)
    Promise.resolve(work).then(
      (value) => { clearTimeout(timer); resolve(value) },
      (error) => { clearTimeout(timer); reject(error) },
    )
  })
}

/** Validate one queue line; `code` is the stable failure code the caller sees. */
function spawnRequestFromLine(parsed: Record<string, unknown>): { request?: SpawnRequest; code?: string; error?: string } {
  const id = typeof parsed.id === 'string' ? parsed.id.trim() : ''
  if (id === '' || id.length > MAX_SPAWN_ID) {
    return { code: 'spawn/invalid-request', error: 'id must be a non-empty string up to ' + String(MAX_SPAWN_ID) + ' chars' }
  }
  const alias = typeof parsed.alias === 'string' ? parsed.alias.trim() : ''
  if (alias === '') return { code: 'spawn/invalid-request', error: 'alias must be a non-empty string' }
  const prompt = typeof parsed.prompt === 'string' ? parsed.prompt.trim() : ''
  if (prompt === '') return { code: 'spawn/invalid-request', error: 'prompt must be non-empty text' }
  if (prompt.length > MAX_SPAWN_PROMPT) {
    return { code: 'spawn/invalid-request', error: 'prompt is ' + String(prompt.length) + ' chars; max is ' + String(MAX_SPAWN_PROMPT) }
  }
  let title: string | undefined
  if (parsed.title !== undefined) {
    if (typeof parsed.title !== 'string') return { code: 'spawn/invalid-request', error: 'title must be a string' }
    title = parsed.title.trim()
    if (title === '' || title.length > MAX_SPAWN_TITLE) {
      return { code: 'spawn/invalid-request', error: 'title must be 1..' + String(MAX_SPAWN_TITLE) + ' chars' }
    }
  }
  let cwd: string | undefined
  if (parsed.cwd !== undefined) {
    if (typeof parsed.cwd !== 'string' || parsed.cwd.trim() === '') {
      return { code: 'spawn/invalid-request', error: 'cwd must be a non-empty path' }
    }
    cwd = parsed.cwd
    if (!isAbsolute(cwd)) return { code: 'spawn/cwd-not-found', error: 'cwd must be absolute: ' + cwd }
    try {
      if (!statSync(cwd).isDirectory()) return { code: 'spawn/cwd-not-found', error: 'cwd is not a directory: ' + cwd }
    } catch {
      return { code: 'spawn/cwd-not-found', error: 'cwd does not exist: ' + cwd }
    }
  }
  let sessionId: string | undefined
  if (parsed.sessionId !== undefined) {
    if (typeof parsed.sessionId !== 'string' || parsed.sessionId.trim() === '' || parsed.sessionId.length > MAX_SPAWN_ID) {
      return { code: 'spawn/invalid-request', error: 'sessionId must be a non-empty string up to ' + String(MAX_SPAWN_ID) + ' chars' }
    }
    sessionId = parsed.sessionId
  }
  return {
    request: {
      id,
      alias,
      prompt,
      cwd,
      title,
      sessionId,
      createdAt: typeof parsed.createdAt === 'string' ? parsed.createdAt : undefined,
      expiresAt: typeof parsed.expiresAt === 'string' ? parsed.expiresAt : undefined,
    },
  }
}

function spawnResultLine(request: SpawnRequest, extra: Omit<Partial<SpawnResultLine>, 'id' | 'alias' | 'completedAt'>): string {
  const line: SpawnResultLine = {
    id: request.id,
    alias: request.alias,
    ok: extra.ok === true,
    completedAt: new Date().toISOString(),
  }
  if (extra.sessionId !== undefined) line.sessionId = extra.sessionId
  if (extra.title !== undefined) line.title = extra.title
  if (extra.agentPreset !== undefined) line.agentPreset = extra.agentPreset
  if (extra.renameError !== undefined) line.renameError = extra.renameError
  if (extra.ok !== true) {
    line.code = extra.code ?? 'spawn/internal'
    line.message = extra.message ?? ''
  }
  if (request.createdAt !== undefined) line.requestedAt = request.createdAt
  return JSON.stringify(line)
}

/** `resolveAgent` returns `{agent}` (or `{error}`); id/cwd live on the agent record. */
interface SpawnAgentLike {
  id?: unknown
  status?: unknown
  session?: { header?: { cwd?: unknown } }
}

function spawnAgent(value: unknown): SpawnAgentLike | undefined {
  if (value === null || typeof value !== 'object') return undefined
  const agent = (value as { agent?: unknown }).agent
  return agent !== null && typeof agent === 'object' ? agent as SpawnAgentLike : undefined
}

/**
 * The ONLY field `create()` returns that names the Session: `{sessionId}`.
 * Legacy `{agent.id}` / `{agent.session.id}` shapes are not guessed anymore; a
 * response without `sessionId` is recorded as unparsed instead.
 */
function createdSessionId(value: unknown): string | undefined {
  if (value === null || typeof value !== 'object') return undefined
  const sessionId = (value as { sessionId?: unknown }).sessionId
  return typeof sessionId === 'string' && sessionId !== '' ? sessionId : undefined
}

/** `resolveAgent({agent})` names the live Session on `agent.id`, not a top-level field. */
function resolvedAgentId(value: unknown): string | undefined {
  const id = spawnAgent(value)?.id
  return typeof id === 'string' && id !== '' ? id : undefined
}

/** Shape summary for the ledger (key names only, never values). */
function spawnResultShape(value: unknown): string {
  if (value === null || typeof value !== 'object') return typeof value
  const record = value as Record<string, unknown>
  const keys = Object.keys(record).slice(0, 8)
  const agent = record.agent
  if (agent !== null && typeof agent === 'object') {
    keys.push('agent:' + Object.keys(agent as Record<string, unknown>).slice(0, 6).join('+'))
  }
  return '{' + keys.join(',') + '}'
}

function spawnAgentCwd(value: unknown): string | undefined {
  const cwd = spawnAgent(value)?.session?.header?.cwd
  return typeof cwd === 'string' ? cwd : undefined
}

/** `create` may return an id other than the requested one; remember it across a crash. */
interface SpawnAttempt {
  requestId: string
  requestedId: string
  /** '' when the host's answer had no parsable id. */
  actualId: string
  at: string
  shape?: string
}

interface SpawnAttemptLedger {
  byRequest: Map<string, string>
  byRequested: Map<string, string>
  unparsedRequests: Set<string>
  unparsedRequested: Set<string>
}

function readSpawnAttempts(file: string): SpawnAttemptLedger {
  const ledger: SpawnAttemptLedger = {
    byRequest: new Map(),
    byRequested: new Map(),
    unparsedRequests: new Set(),
    unparsedRequested: new Set(),
  }
  if (!existsSync(file)) return ledger
  try {
    for (const line of readFileSync(file, 'utf8').split(/\r?\n/)) {
      if (line.trim() === '') continue
      try {
        const value: unknown = JSON.parse(line)
        if (value === null || typeof value !== 'object') continue
        const record = value as { requestId?: unknown; requestedId?: unknown; actualId?: unknown }
        if (typeof record.actualId !== 'string') continue
        const requestId = typeof record.requestId === 'string' ? record.requestId : ''
        const requestedId = typeof record.requestedId === 'string' ? record.requestedId : ''
        if (record.actualId !== '') {
          if (requestId !== '') ledger.byRequest.set(requestId, record.actualId)
          // A printed retry keeps the reserved sessionId but mints a new request id.
          if (requestedId !== '') ledger.byRequested.set(requestedId, record.actualId)
        } else {
          // A Session may exist but its id was unparsable: never create again blindly.
          if (requestId !== '') ledger.unparsedRequests.add(requestId)
          if (requestedId !== '') ledger.unparsedRequested.add(requestedId)
        }
      } catch {
        // A torn line cannot name a Session; replay creates a fresh one.
      }
    }
  } catch {
    // Unreadable ledger: treat it as empty (at-least-once replay).
  }
  return ledger
}

function appendSpawnAttempt(file: string, attempt: SpawnAttempt): void {
  mkdirSync(dirname(file), { recursive: true })
  appendFileSync(file, JSON.stringify(attempt) + '\n', 'utf8')
}

/** Reject a resolved Session that is locked elsewhere or rooted in another workspace. */
function checkResolvedSpawnAgent(existing: unknown, sessionId: string, cwd: string | undefined): void {
  const resolveError = spawnAgentError(existing)
  if (resolveError !== undefined && resolveError.code !== undefined && resolveError.code !== 'session/not-found') {
    throw new SpawnError(
      'spawn/resolve-failed',
      'resolveAgent failed: ' + resolveError.code + ' ' + (resolveError.message ?? ''),
      sessionId,
    )
  }
  const existingCwd = spawnAgentCwd(existing)
  if (cwd !== undefined && existingCwd !== undefined && existingCwd !== cwd) {
    // Replaying into a Session rooted elsewhere would edit the wrong workspace.
    throw new SpawnError(
      'spawn/cwd-conflict',
      'Session ' + sessionId + ' is rooted at ' + existingCwd + ', not ' + cwd,
      sessionId,
    )
  }
}

/** resolveAgent reports a missing Session as `{error:{code:'session/not-found'}}`, not by throwing. */
function spawnAgentError(value: unknown): { code?: string; message?: string } | undefined {
  if (value === null || typeof value !== 'object') return undefined
  const error = (value as { error?: unknown }).error
  if (error === null || error === undefined) return undefined
  if (typeof error === 'object') return error as { code?: string; message?: string }
  return { message: String(error) }
}

function spawnAgentMissing(value: unknown): boolean {
  return spawnAgent(value) === undefined
}

/** Create + name + prompt one Session; failures carry the stable `spawn/*` code. */
async function processSpawnRequest(
  controller: SessionControllerLike,
  request: SpawnRequest,
  timeoutMs: number,
  expired: boolean,
  recordedActualId: string | undefined,
  recordedUnparsed: boolean,
  attemptsFile: string,
): Promise<SpawnResultLine> {
  if (typeof controller.create !== 'function' || typeof controller.resolveAgent !== 'function'
    || typeof controller.rename !== 'function' || typeof controller.prompt !== 'function') {
    throw new SpawnError('spawn/unsupported-host', 'this host has no sessionController.create/resolveAgent/rename/prompt')
  }
  const requestedId = request.sessionId ?? 'session-' + randomUUID()
  // Derived from the reserved session id (not the per-attempt request id), so a
  // retry with --reuse-session-id reuses the same prompt key and the host dedupes.
  const promptRequestId = 'fleet-spawn-' + requestedId + '-initial'
  let sessionId: string | undefined
  let record: { agentPreset?: unknown } | undefined
  let step = 'resolveAgent'
  try {
    if (recordedUnparsed && recordedActualId === undefined) {
      // A previous attempt created a Session whose id we could not parse; creating
      // again would duplicate it, so surface the same state for manual recovery.
      throw new SpawnError(
        'spawn/create-unparsed',
        'a previous attempt returned no parsable Session id; check the host session list before retrying',
        requestedId,
      )
    }
    if (recordedActualId !== undefined) {
      // A crash replay: the actual Session id was persisted before the result
      // line, so reuse it instead of executing create a second time.
      const recorded = await withSpawnTimeout(
        Promise.resolve(controller.resolveAgent(recordedActualId)), timeoutMs, step)
      checkResolvedSpawnAgent(recorded, recordedActualId, request.cwd)
      if (!spawnAgentMissing(recorded)) {
        const resolvedActualId = resolvedAgentId(recorded) ?? recordedActualId
        sessionId = resolvedActualId
        // Every Session id we resolved or created is ledgered, even when it equals
        // the reserved id: a crash replay must find it without guessing.
        appendSpawnAttempt(attemptsFile, {
          requestId: request.id,
          requestedId,
          actualId: resolvedActualId,
          at: new Date().toISOString(),
        })
      }
    }
    if (sessionId === undefined && request.sessionId !== undefined) {
      // A crash replay (or a retried line) must observe the named Session instead
      // of creating a second one; a blank/live Session is then prompted with the
      // stable requestId, so an already accepted prompt is not delivered twice.
      const existing = await withSpawnTimeout(
        Promise.resolve(controller.resolveAgent(request.sessionId)), timeoutMs, step)
      checkResolvedSpawnAgent(existing, request.sessionId, request.cwd)
      if (!spawnAgentMissing(existing)) {
        const resolvedActualId = resolvedAgentId(existing) ?? request.sessionId
        sessionId = resolvedActualId
        appendSpawnAttempt(attemptsFile, {
          requestId: request.id,
          requestedId,
          actualId: resolvedActualId,
          at: new Date().toISOString(),
        })
      }
    }
    if (sessionId === undefined) {
      if (expired) {
        throw new SpawnError('spawn/expired', 'request expired before the host drained it; no Session was created')
      }
      step = 'create'
      const created = await withSpawnTimeout(
        Promise.resolve(controller.create({
          sessionId: requestedId,
          ...request.cwd === undefined ? {} : { cwd: request.cwd },
        })),
        timeoutMs,
        step,
      )
      record = created !== null && typeof created === 'object'
        ? created as { agentPreset?: unknown }
        : undefined
      const createdId = createdSessionId(created)
      if (createdId === undefined) {
        // Never guess: record that a Session may exist without a parsable id, so
        // neither this replay nor a printed retry silently creates a second one.
        appendSpawnAttempt(attemptsFile, {
          requestId: request.id,
          requestedId,
          actualId: '',
          shape: spawnResultShape(created),
          at: new Date().toISOString(),
        })
        throw new SpawnError(
          'spawn/create-unparsed',
          'create returned no parsable Session id (shape ' + spawnResultShape(created) + ')',
          requestedId,
        )
      }
      sessionId = createdId
      // Persist the id before prompt (even when create honoured the requested id):
      // a crash before the result line must replay onto this Session.
      appendSpawnAttempt(attemptsFile, {
        requestId: request.id,
        requestedId,
        actualId: createdId,
        at: new Date().toISOString(),
      })
    }
    let renameError: { code: string; message: string } | undefined
    if (request.title !== undefined) {
      step = 'rename'
      try {
        await withSpawnTimeout(Promise.resolve(controller.rename({ sessionId, title: request.title })), timeoutMs, step, sessionId)
      } catch (error) {
        // A title is presentation, never delivery: record it and keep prompting.
        renameError = {
          code: error instanceof SpawnError ? error.code : hostErrorCode(error) ?? 'spawn/rename-failed',
          message: spawnErrorText(error),
        }
        console.error('[dsh-fleet] spawn ' + request.id + ' rename failed (' + renameError.code + '): ' + renameError.message)
      }
    }
    step = 'prompt'
    await withSpawnTimeout(
      Promise.resolve(controller.prompt({
        sessionId,
        content: [{ type: 'text', text: request.prompt }],
        requestId: promptRequestId,
      }, new AbortController().signal)),
      timeoutMs,
      step,
      sessionId,
    )
    const result: SpawnResultLine = {
      id: request.id,
      alias: request.alias,
      ok: true,
      sessionId,
      completedAt: new Date().toISOString(),
    }
    if (request.title !== undefined) result.title = request.title
    if (renameError !== undefined) result.renameError = renameError
    if (request.createdAt !== undefined) result.requestedAt = request.createdAt
    if (typeof record?.agentPreset === 'string') result.agentPreset = record.agentPreset
    return result
  } catch (error) {
    if (error instanceof SpawnError) {
      if (error.sessionId === undefined && sessionId !== undefined) throw new SpawnError(error.code, error.message, sessionId)
      throw error
    }
    const code = step === 'create'
      ? 'spawn/create-failed'
      : step === 'resolveAgent'
        ? 'spawn/resolve-failed'
        : step === 'rename'
          ? 'spawn/rename-failed'
          // Keep the host's real prompt failure code (session/not-found,
          // agent-busy, attachment-invalid, …) instead of a single opaque code.
          : hostErrorCode(error) ?? 'spawn/prompt-failed'
    throw new SpawnError(code, step + ' failed: ' + spawnErrorText(error), sessionId)
  }
}

export interface CompletionWaitOptions {
  /** Per `wait()` call; defaults to 10 minutes. */
  timeoutMs?: number
  /** How many timeout rounds to re-arm; defaults 1 (a timeout is not a completion). */
  maxRounds?: number
  /** Resume cursor from an earlier `wait()`/`turn/end`; avoids re-reading the same tail. */  afterSeq?: number
  signal?: AbortSignal
}

export interface CompletionWaitResult {
  reason: 'idle' | 'input-required' | 'timeout'
  /** 1-based number of `wait()` calls spent. */
  rounds: number
  state?: unknown
  output?: unknown
}

/**
 * N4 completion wake: use the host `wait()` primitive instead of a 5 s poll.
 * `wait()` resolves on `turn/end` (idle), on an operator question
 * (input-required), or on timeout. Only idle/input-required mean the child
 * finished a turn; a timeout returns as-is so the caller decides whether to
 * re-arm. Re-arming without a cursor is avoided: if the state carries no
 * numeric `cursor`, a timeout stops the loop instead of re-reading the same tail.
 */
export async function waitForSessionCompletion(
  controller: SessionControllerLike,
  sessionId: string,
  options: CompletionWaitOptions = {},
): Promise<CompletionWaitResult> {
  if (typeof controller.wait !== 'function') {
    throw new SpawnError('spawn/unsupported-host', 'this host has no sessionController.wait')
  }
  const signal = options.signal ?? new AbortController().signal
  const timeoutMs = options.timeoutMs ?? 10 * 60_000
  const maxRounds = Math.max(1, options.maxRounds ?? 1)
  let afterSeq = options.afterSeq
  let state: unknown
  let output: unknown
  let reason: CompletionWaitResult['reason'] = 'timeout'
  let rounds = 0
  for (let round = 1; round <= maxRounds; round += 1) {
    rounds = round
    let result: { reason: 'idle' | 'input-required' | 'timeout'; state?: unknown; output?: unknown }
    try {
      result = await controller.wait({
        sessionId,
        timeoutMs,
        ...afterSeq === undefined ? {} : { afterSeq },
      }, signal)
    } catch (error) {
      // The host throws `session/wait-timeout` when no state arrived before the
      // deadline; that is still a timeout, not an unexpected failure.
      if (hostErrorCode(error) === 'session/wait-timeout') return { reason: 'timeout', rounds, state, output }
      throw error
    }
    reason = result?.reason ?? 'timeout'
    state = result?.state
    output = result?.output
    if (reason !== 'timeout') return { reason, rounds, state, output }
    // Session state identifies the tail as `cursor` (readState: {cursor,...}).
    const cursor = state !== null && typeof state === 'object' ? (state as { cursor?: unknown }).cursor : undefined
    if (typeof cursor !== 'number') break
    afterSeq = cursor
  }
  return { reason, rounds, state, output }
}

/** One-line wake message for the commander; the session id is the durable address. */
export function completionNoticeText(sessionId: string, reason: 'idle' | 'input-required'): string {
  const what = reason === 'input-required' ? '等待输入' : '已完成本轮'
  return '【Fleet 完成唤醒】' + sessionId + ' ' + what + '；请查看汇报并验收。'
}

/**
 * Completion hand-off (path ③): the host's `session/event` feed is the hook.
 * A worker's `turn/end` queues ONE notice for the commander into the relay
 * queue; the existing relay drain spends it on the commander's next turn, so
 * nobody polls and the operator does not have to nudge. This is gptme's
 * "fire-and-forget then get alerted" with AutoGen's mailbox/dead-letter shape.
 *
 * Idempotency key is the same `taskId:round` used by `tools/fleetd.py`:
 *  - `report-notify.jsonl` (sidecar, report path) is read, so a report that
 *    already woke the commander suppresses the turn-end notice, and
 *  - a new round claims a new key.
 * Both ledgers are append-only (`pending|sent|dead`, last line per key wins);
 * this host only appends to `relay-wake.jsonl`, so the sidecar can read it
 * without a shared lock. A failed queue append stays `pending`, is retried on
 * a timer, and after MAX_WAKE_ATTEMPTS is dead-lettered to `relay-dead.jsonl`.
 */
export interface NotifyLedgerPaths {
  queue: string
  dead: string
  /** Written by tools/fleetd.py (`fleetd report` / parse-reports); read-only here. */
  sidecarLedger: string
  /** Append-only turn-end ledger owned by this host. */
  wakeLedger: string
}

export function notifyLedgerPaths(): NotifyLedgerPaths {
  const dir = join(process.env.DSH_HOME || join(homedir(), '.dsh'), 'dsh-fleet')
  return {
    queue: join(dir, 'relay-queue.jsonl'),
    dead: join(dir, 'relay-dead.jsonl'),
    sidecarLedger: join(dir, 'report-notify.jsonl'),
    wakeLedger: join(dir, 'relay-wake.jsonl'),
  }
}

/** Attempts before a turn-end notice is dead-lettered instead of retried. */
export const MAX_WAKE_ATTEMPTS = 5

interface NotifyLedgerEntry {
  key?: unknown
  state?: unknown
  attempts?: unknown
  at?: unknown
  messageId?: unknown
  taskId?: unknown
  round?: unknown
  sessionId?: unknown
  workerSessionId?: unknown
  via?: unknown
  reason?: unknown
}

/** Stable one-notice-per-task-round key, shared with tools/fleetd.py. */
export function reportNotifyKey(taskId: string, round: unknown): string {
  const parsed = typeof round === 'number' ? round : Number(round)
  const value = Number.isFinite(parsed) ? Math.trunc(parsed) : 0
  return String(taskId).toUpperCase() + ':' + String(value)
}

function readNotifyLedger(file: string): Map<string, NotifyLedgerEntry> {
  const entries = new Map<string, NotifyLedgerEntry>()
  if (!existsSync(file)) return entries
  try {
    for (const line of readFileSync(file, 'utf8').split(/\r?\n/)) {
      if (line.trim() === '') continue
      let parsed: unknown
      try { parsed = JSON.parse(line) } catch { continue }
      if (parsed === null || typeof parsed !== 'object' || Array.isArray(parsed)) continue
      const entry = parsed as NotifyLedgerEntry
      if (typeof entry.key === 'string' && entry.key !== '') entries.set(entry.key, entry)
    }
  } catch { /* an unreadable ledger means "nothing claimed yet" */ }
  return entries
}

function appendNotifyEntry(file: string, entry: Record<string, unknown>): void {
  mkdirSync(dirname(file), { recursive: true })
  appendFileSync(file, JSON.stringify(entry) + '\n', 'utf8')
}

/**
 * R1: the durable "待办摘要" (pending summary).
 *
 * The file is append-only JSONL shared with `tools/fleetd.py`: each line is
 * `{key, state:'open'|'resolved', ...}` and the last line for a key wins. A
 * turn-end that was suppressed (or failed to queue) leaves an open item here,
 * so "the hook fired but stayed silent" is visible in the command center and
 * through `GET /fleet/api/pending` instead of existing only in a log.
 */
export type PendingSummaryKind = 'turn-end' | 'block' | 'unreported' | 'relay'

export interface PendingSummaryEntry {
  key: string
  kind: PendingSummaryKind | string
  taskId: string
  round: number
  state: 'open' | 'resolved'
  reason: string
  title?: string
  status?: string
  workerSessionId?: string
  sessionId?: string
  messageId?: string
  delivery?: TurnEndDelivery
  detail?: string
  lastActivityAt?: string
  ageMinutes?: number
  at: string
  updatedAt?: string
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === 'object' && !Array.isArray(value)
}

export function pendingSummaryFile(): string {
  return join(dshHome(), 'dsh-fleet', PENDING_SUMMARY_FILE)
}

/** Reminder/block ledgers written by tools/fleetd.py; the relay resolves stale keys here. */
function reminderLedgerFile(): string {
  return join(dshHome(), 'dsh-fleet', 'reminder-alerts.jsonl')
}

function blockLedgerFile(): string {
  return join(dshHome(), 'dsh-fleet', 'blocked-notify.jsonl')
}

/**
 * R5 delivery revalidation: the card may have been accepted/archived after the
 * reminder was queued. Only drop when the state file is readable; a transient
 * read error must not silently eat a valid notification.
 */
function noticeTaskState(taskId: string): { known: boolean; drop: boolean; status?: string } {
  try {
    const file = stateFile()
    if (!existsSync(file)) return { known: false, drop: false }
    const parsed: unknown = JSON.parse(readFileSync(file, 'utf8'))
    if (!isRecord(parsed) || !Array.isArray(parsed.tasks)) return { known: false, drop: false }
    const wanted = taskId.toUpperCase()
    const task = parsed.tasks.find((item) => isRecord(item)
      && String(item.id).toUpperCase() === wanted) as Record<string, unknown> | undefined
    if (task === undefined) return { known: true, drop: true, status: 'missing' }
    const status = typeof task.status === 'string' ? task.status : ''
    if ((TERMINAL_TASK_STATUSES as readonly string[]).includes(status)) {
      return { known: true, drop: true, status }
    }
    if (typeof task.archivedAt === 'string' && task.archivedAt !== '') {
      return { known: true, drop: true, status: 'archived' }
    }
    return { known: true, drop: false, status }
  } catch {
    return { known: false, drop: false }
  }
}

function resolveNoticeLedger(
  ledger: unknown,
  key: unknown,
  taskId: string,
  round: number,
  reason: string,
): void {
  const ledgerKey = typeof key === 'string' ? key : ''
  if (ledgerKey === '') return
  const kind = typeof ledger === 'string' ? ledger : ''
  const file = kind === 'blocked' ? blockLedgerFile() : kind === 'reminder' ? reminderLedgerFile() : ''
  if (file === '') return
  try {
    appendNotifyEntry(file, {
      key: ledgerKey,
      taskId,
      round,
      state: 'resolved',
      reason,
      at: new Date().toISOString(),
      resolvedAt: new Date().toISOString(),
    })
  } catch (error) {
    console.error('[dsh-fleet] notice ledger resolve failed:', error)
  }
}

/** Fold the append-only file into the currently-open items (last line wins). */
export function readPendingSummary(file: string = pendingSummaryFile()): PendingSummaryEntry[] {
  const latest = new Map<string, PendingSummaryEntry>()
  if (!existsSync(file)) return []
  try {
    for (const line of readFileSync(file, 'utf8').split(/\r?\n/)) {
      if (line.trim() === '') continue
      let parsed: unknown
      try { parsed = JSON.parse(line) } catch { continue }
      if (!isRecord(parsed)) continue
      const key = typeof parsed.key === 'string' ? parsed.key : ''
      if (key === '') continue
      if (parsed.state === 'resolved') {
        latest.delete(key)
        continue
      }
      latest.set(key, {
        key,
        kind: typeof parsed.kind === 'string' ? parsed.kind : 'turn-end',
        taskId: typeof parsed.taskId === 'string' ? parsed.taskId : '',
        round: typeof parsed.round === 'number' ? parsed.round : 0,
        state: 'open',
        reason: typeof parsed.reason === 'string' ? parsed.reason : '',
        title: typeof parsed.title === 'string' ? parsed.title : undefined,
        status: typeof parsed.status === 'string' ? parsed.status : undefined,
        workerSessionId: typeof parsed.workerSessionId === 'string' ? parsed.workerSessionId : undefined,
        sessionId: typeof parsed.sessionId === 'string' ? parsed.sessionId : undefined,
        messageId: typeof parsed.messageId === 'string' ? parsed.messageId : undefined,
        delivery: typeof parsed.delivery === 'string' ? parsed.delivery as TurnEndDelivery : undefined,
        detail: typeof parsed.detail === 'string' ? parsed.detail : undefined,
        lastActivityAt: typeof parsed.lastActivityAt === 'string' ? parsed.lastActivityAt : undefined,
        ageMinutes: typeof parsed.ageMinutes === 'number' ? parsed.ageMinutes : undefined,
        at: typeof parsed.at === 'string' ? parsed.at : '',
        updatedAt: typeof parsed.updatedAt === 'string' ? parsed.updatedAt : undefined,
      })
    }
  } catch { /* an unreadable summary means "nothing pending" */ }
  return [...latest.values()].sort((left, right) =>
    String(right.updatedAt ?? right.at).localeCompare(String(left.updatedAt ?? left.at)))
}

function appendPendingSummary(entry: Record<string, unknown>): void {
  try {
    appendNotifyEntry(pendingSummaryFile(), { ...entry, at: entry.at ?? new Date().toISOString() })
  } catch (error) {
    console.error('[dsh-fleet] pending summary append failed:', error)
  }
}

/** Append only when this exact open item is not already recorded (retry spam guard). */
function ensurePendingSummary(entry: Record<string, unknown>): void {
  const key = typeof entry.key === 'string' ? entry.key : ''
  if (key !== '') {
    const existing = readPendingSummary().find((item) => item.key === key)
    if (existing !== undefined
      && existing.reason === entry.reason
      && existing.state === 'open') return
  }
  appendPendingSummary(entry)
}

export function pendingSummaryKey(kind: string, taskId: string, round: unknown, extra?: string): string {
  const value = String(taskId).toUpperCase() + ':' + String(Number(round) || 0)
  return kind + ':' + value + (extra === undefined ? '' : ':' + extra)
}

function resolvePendingSummary(kinds: string[], taskId: string, key?: string, reason = 'delivered'): void {
  for (const item of readPendingSummary()) {
    if (item.taskId !== taskId || !kinds.includes(item.kind)) continue
    if (key !== undefined && item.key !== key) continue
    appendPendingSummary({
      key: item.key,
      kind: item.kind,
      taskId: item.taskId,
      round: item.round,
      state: 'resolved',
      reason,
      at: new Date().toISOString(),
      resolvedAt: new Date().toISOString(),
    })
  }
}

/** Ledger states that mean the notice for this key really happened (or was given up).
 *
 * `skipped` is deliberately NOT here: `tools/fleetd.py` writes it to document a
 * trigger that stayed silent (self-write, no worker). It is not a delivery, so
 * it must never suppress the host's turn-end wake — that mismatch is exactly
 * why `via=turn-end` stayed at 0 while every worker report wrote `skipped:self`
 * for the same taskId:round (`notify_terminal_entry` in fleetd.py already uses
 * the same three terminal states). */
export const CLAIMED_NOTIFY_STATES = ['sent', 'dead', 'ignored'] as const

/** True when either writer already claimed this taskId+round with a terminal state. */
export function notifyKeyClaimed(key: string, paths: NotifyLedgerPaths = notifyLedgerPaths()): boolean {
  for (const file of [paths.sidecarLedger, paths.wakeLedger]) {
    const entry = readNotifyLedger(file).get(key)
    if (entry !== undefined
      && (CLAIMED_NOTIFY_STATES as readonly unknown[]).includes(entry.state)) return true
  }
  return false
}

/** One-line turn-end notice; the card id + round identify what to inspect. */
export function turnEndNoticeText(taskId: string, round: unknown, sessionId: string): string {
  return '【Fleet 完成唤醒】' + sessionId + ' 已结束本轮（' + String(taskId).toUpperCase() +
    ' 第' + String(round) + '轮），已完成，待验收；请查看汇报并验收。'
}

/** The card this session is the bound worker of; the commander is never a worker. */
export function workerTaskFor(
  tasks: FleetTask[],
  sessionId: string,
  commanderSessionId: string | null,
): FleetTask | undefined {
  const bare = bareSessionId(sessionId)
  if (bare === '') return undefined
  if (commanderSessionId !== null && bareSessionId(commanderSessionId) === bare) return undefined
  const hits = tasks.filter((task) => typeof task.workerSessionId === 'string'
    && task.workerSessionId !== ''
    && bareSessionId(task.workerSessionId) === bare)
  if (hits.length === 0) return undefined
  // Old data may bind one session to several cards: wake for the newest one.
  return hits.sort((left, right) => String(right.updatedAt).localeCompare(String(left.updatedAt)))[0]
}

interface WakeTarget {
  key: string
  taskId: string
  round: number
  /** Commander session that should receive the notice. */
  sessionId: string
  workerSessionId: string
}

/** Append one wake notice; on failure keep a `pending` ledger line for a retry. */
function queueWakeNotice(
  paths: NotifyLedgerPaths,
  target: WakeTarget,
  attempts: number,
): 'sent' | 'pending' | 'dead' {
  const messageId = 'fleet-wake-' + target.key.replace(':', '-r').toLowerCase()
  const entry = {
    key: target.key,
    taskId: target.taskId,
    round: target.round,
    messageId,
    sessionId: target.sessionId,
    workerSessionId: target.workerSessionId,
    via: 'turn-end',
    attempts,
    at: new Date().toISOString(),
  }
  try {
    mkdirSync(dirname(paths.queue), { recursive: true })
    appendFileSync(paths.queue, JSON.stringify({
      id: messageId,
      sessionId: target.sessionId,
      text: turnEndNoticeText(target.taskId, target.round, target.workerSessionId),
      source: 'fleet-turn-end',
      taskId: target.taskId,
      round: target.round,
    }) + '\n', 'utf8')
    appendNotifyEntry(paths.wakeLedger, { ...entry, state: 'sent' })
    return 'sent'
  } catch (error) {
    const reason = 'relay queue write failed: ' + (error instanceof Error ? error.message : String(error))
    try {
      if (attempts >= MAX_WAKE_ATTEMPTS) {
        appendNotifyEntry(paths.wakeLedger, { ...entry, state: 'dead', reason })
        appendNotifyEntry(paths.dead, {
          ...entry, reason, deadAt: new Date().toISOString(), key: target.key,
        })
        return 'dead'
      }
      appendNotifyEntry(paths.wakeLedger, { ...entry, state: 'pending', reason })
      return 'pending'
    } catch {
      // The ledger itself is unwritable; the card is still durable in
      // state.json, so the wake-up is lost but nothing else is.
      return 'pending'
    }
  }
}

/**
 * Queue the turn-end notice for one card. Returns `duplicate` when a report
 * (sidecar) or an earlier turn already claimed this taskId+round.
 */
export function notifyTurnEnd(
  task: Pick<FleetTask, 'id' | 'round' | 'workerSessionId'>,
  commanderSessionId: string,
  paths: NotifyLedgerPaths = notifyLedgerPaths(),
): 'sent' | 'pending' | 'dead' | 'duplicate' {
  const key = reportNotifyKey(task.id, task.round)
  if (notifyKeyClaimed(key, paths)) return 'duplicate'
  const previous = readNotifyLedger(paths.wakeLedger).get(key)
  const attempts = (previous?.state === 'pending' ? Number(previous.attempts) || 0 : 0) + 1
  return queueWakeNotice(paths, {
    key,
    taskId: String(task.id).toUpperCase(),
    round: Number(task.round) || 0,
    sessionId: commanderSessionId,
    workerSessionId: task.workerSessionId,
  }, attempts)
}

/**
 * Turn-end diagnostics: the operator's proof that the completion path ran.
 *
 * Before this, every non-delivery was silent (unbound session, terminal card,
 * already-claimed key), so `0 via=turn-end` in `report-notify.jsonl` could not
 * be told apart from "the hook never fired". Now every observed `turn/end`
 * appends one JSON line to `turn-end.log` and bumps `turn-end-stats.json`;
 * `GET /fleet/api/turn-end` exposes both read-only to the operator.
 */
export interface TurnEndDiagnosticPaths {
  /** Append-only one line per observed `turn/end` (JSONL). */
  log: string
  /** Counters + last decision, rewritten atomically per event. */
  stats: string
}

export function turnEndDiagnosticPaths(): TurnEndDiagnosticPaths {
  const dir = join(process.env.DSH_HOME || join(homedir(), '.dsh'), 'dsh-fleet')
  return { log: join(dir, 'turn-end.log'), stats: join(dir, 'turn-end-stats.json') }
}

export type TurnEndOutcome = 'sent' | 'pending' | 'dead' | 'duplicate' | 'skipped'

/**
 * R1's three-state delivery vocabulary. `outcome` keeps the finer decision
 * (pending/dead/duplicate/skipped) for compatibility; every observation also
 * gets exactly one of these so an operator can ask "was it sent, suppressed,
 * or failed" without translating reasons.
 */
export type TurnEndDelivery = 'sent' | 'suppressed' | 'failed'

export function turnEndDelivery(decision: Pick<TurnEndDecision, 'outcome' | 'reason'>): TurnEndDelivery {
  if (decision.outcome === 'sent') return 'sent'
  if (decision.outcome === 'pending' || decision.outcome === 'dead' || decision.reason === 'error') {
    return 'failed'
  }
  return 'suppressed'
}

/** Why a turn-end produced (or did not produce) a notice. */
export type TurnEndReason =
  | 'queued'        // notice appended to relay-queue.jsonl
  | 'key-claimed'   // this taskId:round was already delivered by report/turn-end
  | 'no-binding'    // session is not the bound worker of any card
  | 'card-terminal' // the card is passed/failed/paused already
  | 'no-commander'  // state has no commanderSessionId to wake
  | 'queue-failed'  // queue append failed (kept `pending` for the retry timer)
  | 'error'         // unexpected failure while deciding; never breaks the host

export interface TurnEndDecision {
  /** ISO timestamp of the observation. */
  at: string
  sessionId: string
  eventType: string
  outcome: TurnEndOutcome
  reason: TurnEndReason
  taskId?: string
  round?: number
  workerSessionId?: string
  error?: string
  /** R1 delivery vocabulary, filled by recordTurnEnd/decideTurnEnd consumers. */
  delivery?: TurnEndDelivery
}

/** Statuses where a worker's `turn/end` must not wake the commander. */
export const TURN_END_TERMINAL_STATUSES = ['passed', 'failed', 'paused'] as const

/**
 * Pure decision for one `turn/end` observation (no logging, no timers).
 *
 * A card bound to this session decides; the commander itself and unbound
 * sessions are skipped with a reason instead of vanishing.
 */
export function decideTurnEnd(
  state: { tasks: FleetTask[]; commanderSessionId?: string | null },
  sessionId: string,
  paths: NotifyLedgerPaths = notifyLedgerPaths(),
  options: { eventType?: string; at?: Date } = {},
): TurnEndDecision {
  const at = (options.at ?? new Date()).toISOString()
  const eventType = options.eventType ?? 'turn/end'
  const commander = typeof state.commanderSessionId === 'string' && state.commanderSessionId !== ''
    ? state.commanderSessionId
    : null
  const task = workerTaskFor(state.tasks, sessionId, commander)
  if (task === undefined) return { at, sessionId, eventType, outcome: 'skipped', reason: 'no-binding' }
  const base: TurnEndDecision = {
    at,
    sessionId,
    eventType,
    outcome: 'skipped',
    reason: 'no-binding',
    taskId: String(task.id).toUpperCase(),
    round: Number(task.round) || 0,
    workerSessionId: task.workerSessionId,
  }
  if ((TURN_END_TERMINAL_STATUSES as readonly string[]).includes(String(task.status))) {
    return { ...base, reason: 'card-terminal' }
  }
  if (commander === null) return { ...base, reason: 'no-commander' }
  const result = notifyTurnEnd(task, commander, paths)
  if (result === 'sent') return { ...base, outcome: 'sent', reason: 'queued' }
  if (result === 'duplicate') return { ...base, outcome: 'duplicate', reason: 'key-claimed' }
  if (result === 'dead') return { ...base, outcome: 'dead', reason: 'queue-failed' }
  return { ...base, outcome: 'pending', reason: 'queue-failed' }
}

export interface TurnEndStats {
  version: 1
  /** `unavailable` means this DSH composition gives the plugin no session feed. */
  hook: 'registered' | 'unavailable'
  updatedAt: string
  observed: number
  sent: number
  pending: number
  dead: number
  duplicate: number
  skipped: number
  /** reason -> count, so `jq .reasons` answers "why skipped" at a glance. */
  reasons: Record<string, number>
  last: TurnEndDecision | null
}

export function emptyTurnEndStats(hook: TurnEndStats['hook'] = 'registered'): TurnEndStats {
  return {
    version: 1,
    hook,
    updatedAt: new Date(0).toISOString(),
    observed: 0,
    sent: 0,
    pending: 0,
    dead: 0,
    duplicate: 0,
    skipped: 0,
    reasons: {},
    last: null,
  }
}

/** Tolerant reader: a missing/corrupt stats file means "nothing observed yet". */
export function readTurnEndStats(paths: TurnEndDiagnosticPaths = turnEndDiagnosticPaths()): TurnEndStats {
  try {
    const parsed: unknown = JSON.parse(readFileSync(paths.stats, 'utf8'))
    if (parsed === null || typeof parsed !== 'object' || Array.isArray(parsed)) return emptyTurnEndStats()
    const record = parsed as Partial<TurnEndStats>
    const reasons = record.reasons !== null && typeof record.reasons === 'object' && !Array.isArray(record.reasons)
      ? { ...record.reasons as Record<string, number> }
      : {}
    return {
      ...emptyTurnEndStats(record.hook === 'unavailable' ? 'unavailable' : 'registered'),
      ...record,
      reasons,
      last: record.last ?? null,
    }
  } catch {
    return emptyTurnEndStats()
  }
}

function writeTurnEndStats(stats: TurnEndStats, paths: TurnEndDiagnosticPaths): void {
  mkdirSync(dirname(paths.stats), { recursive: true })
  const tmp = paths.stats + '.tmp-' + String(process.pid)
  writeFileSync(tmp, JSON.stringify(stats, null, 2) + '\n', 'utf8')
  renameSync(tmp, paths.stats)
}

/** Record whether this composition had a session feed at mount time. */
export function markTurnEndHook(
  hook: TurnEndStats['hook'],
  paths: TurnEndDiagnosticPaths = turnEndDiagnosticPaths(),
): void {
  const stats = readTurnEndStats(paths)
  stats.hook = hook
  stats.updatedAt = new Date().toISOString()
  try {
    writeTurnEndStats(stats, paths)
  } catch (error) {
    console.error('[dsh-fleet] turn-end diagnostics unavailable:', error)
  }
}

/**
 * Log one decision and bump its counter. Never throws: diagnostics must not
 * break the host's event delivery nor lose a task card.
 */
export function recordTurnEnd(
  decision: TurnEndDecision,
  paths: TurnEndDiagnosticPaths = turnEndDiagnosticPaths(),
): TurnEndStats {
  const enriched: TurnEndDecision = { ...decision, delivery: turnEndDelivery(decision) }
  const stats = readTurnEndStats(paths)
  stats.observed += 1
  stats[decision.outcome] += 1
  stats.reasons[decision.reason] = (stats.reasons[decision.reason] ?? 0) + 1
  stats.last = enriched
  stats.updatedAt = decision.at
  try {
    mkdirSync(dirname(paths.log), { recursive: true })
    appendFileSync(paths.log, JSON.stringify(enriched) + '\n', 'utf8')
  } catch (error) {
    console.error('[dsh-fleet] turn-end log append failed:', error)
  }
  recordPendingForTurnEnd(enriched)
  try {
    writeTurnEndStats(stats, paths)
  } catch (error) {
    console.error('[dsh-fleet] turn-end stats write failed:', error)
  }
  return stats
}

/**
 * R1: every suppressed/failed turn-end leaves an open pending-summary item;
 * a later successful send for the same taskId+round closes it. `no-binding`
 * observations have no card, so there is nothing actionable to pin.
 */
function recordPendingForTurnEnd(decision: TurnEndDecision): void {
  if (decision.taskId === undefined || decision.taskId === '') return
  const key = pendingSummaryKey('turn-end', decision.taskId, decision.round)
  if (decision.delivery === 'sent') {
    resolvePendingSummary(['turn-end'], decision.taskId, key)
    return
  }
  if (decision.delivery === undefined) return
  // `duplicate` means another trigger already delivered this taskId+round: it
  // is suppressed, but there is nothing for the operator to do. Record the
  // suppression as resolved so the audit trail exists without a false TODO.
  if (decision.outcome === 'duplicate') {
    appendPendingSummary({
      key,
      kind: 'turn-end',
      taskId: decision.taskId,
      round: decision.round ?? 0,
      state: 'resolved',
      reason: 'already-delivered',
      delivery: decision.delivery,
      sessionId: decision.sessionId,
      at: decision.at,
      resolvedAt: decision.at,
    })
    return
  }
  let task: FleetTask | undefined
  try {
    task = readState().tasks.find((item) => String(item.id).toUpperCase() === decision.taskId)
  } catch { /* the summary can still be written without title/status */ }
  ensurePendingSummary({
    key,
    kind: 'turn-end',
    taskId: decision.taskId,
    round: decision.round ?? 0,
    state: 'open',
    reason: decision.reason,
    delivery: decision.delivery,
    title: task?.title,
    status: task?.status,
    workerSessionId: decision.workerSessionId,
    sessionId: decision.sessionId,
    detail: decision.error,
    lastActivityAt: decision.at,
  })
}

/** Retry pending turn-end notices; returns how many were queued this round. */
export function retryPendingWakes(paths: NotifyLedgerPaths = notifyLedgerPaths()): number {
  let delivered = 0
  for (const [key, entry] of readNotifyLedger(paths.wakeLedger)) {
    if (entry.state !== 'pending') continue
    if (notifyKeyClaimed(key, paths)) continue
    const attempts = Number(entry.attempts) || 0
    if (attempts >= MAX_WAKE_ATTEMPTS) continue
    const target: WakeTarget = {
      key,
      taskId: typeof entry.taskId === 'string' ? entry.taskId : '',
      round: Number(entry.round) || 0,
      sessionId: typeof entry.sessionId === 'string' ? entry.sessionId : '',
      workerSessionId: typeof entry.workerSessionId === 'string' ? entry.workerSessionId : '',
    }
    if (target.taskId === '' || target.sessionId === '' || target.workerSessionId === '') continue
    if (queueWakeNotice(paths, target, attempts + 1) === 'sent') delivered += 1
  }
  return delivered
}


/** One drain per process at a time: two renames would interleave the batch. */
let spawnDrainInFlight = false
export async function drainSpawnQueue(
  controller: SessionControllerLike | undefined,
  paths: SpawnQueuePaths = spawnQueuePaths(),
  options: { stepTimeoutMs?: number } = {},
): Promise<number> {
  if (spawnDrainInFlight) return 0
  spawnDrainInFlight = true
  try {
    return await drainSpawnQueueOnce(controller, paths, options)
  } finally {
    spawnDrainInFlight = false
  }
}

async function drainSpawnQueueOnce(
  controller: SessionControllerLike | undefined,
  paths: SpawnQueuePaths,
  options: { stepTimeoutMs?: number },
): Promise<number> {
  const processing = spawnSibling(paths.queue, 'spawn-queue.processing.jsonl')
  const dead = paths.dead ?? spawnSibling(paths.queue, 'spawn-dead.jsonl')
  const timeoutMs = options.stepTimeoutMs ?? DEFAULT_SPAWN_STEP_TIMEOUT_MS
  try {
    if (existsSync(processing)) {
      const leftover = readFileSync(processing, 'utf8')
      if (leftover.trim() !== '') appendSpawnLines(paths.queue, [leftover.replace(/\r?\n$/, '')])
      unlinkSync(processing)
    }
  } catch {
    // Another drain or a stuck handle still owns it; retry the whole tick later.
    return 0
  }
  if (!existsSync(paths.queue)) return 0
  try {
    renameSync(paths.queue, processing)
  } catch {
    // A writer holds the queue (Windows sharing) or another drain won: keep the
    // file untouched and let the next tick retry; nothing is cleared up front.
    return 0
  }
  const raw = existsSync(processing) ? readFileSync(processing, 'utf8') : ''
  if (raw.trim() === '') {
    try { unlinkSync(processing) } catch { /* retried by recovery next tick */ }
    return 0
  }
  const nowIso = new Date().toISOString()
  const resultLines: string[] = []
  const deadLines: string[] = []
  const answered = answeredSpawnIds(paths.result)
  const attemptsFile = spawnSibling(paths.queue, 'spawn-attempts.jsonl')
  const attempts = readSpawnAttempts(attemptsFile)
  let processed = 0
  for (const line of raw.split(/\r?\n/)) {
    if (line.trim() === '') continue
    let parsed: Record<string, unknown>
    try {
      const value: unknown = JSON.parse(line)
      if (value === null || typeof value !== 'object' || Array.isArray(value)) throw new Error('not an object')
      parsed = value as Record<string, unknown>
    } catch {
      deadLines.push(JSON.stringify({ at: nowIso, reason: 'invalid json line', raw: line.slice(0, 500) }))
      continue
    }
    const id = typeof parsed.id === 'string' ? parsed.id.trim() : ''
    if (id === '') {
      deadLines.push(JSON.stringify({ at: nowIso, reason: 'missing id', raw: line.slice(0, 500) }))
      continue
    }
    if (answered.has(id)) {
      // Replayed batch line: this request already has a durable result; running
      // it again could create a second Session and deliver the task twice.
      continue
    }
    const parsedRequest = spawnRequestFromLine(parsed)
    if (parsedRequest.request === undefined) {
      resultLines.push(JSON.stringify({
        id,
        alias: typeof parsed.alias === 'string' ? parsed.alias : '',
        ok: false,
        code: parsedRequest.code ?? 'spawn/invalid-request',
        message: parsedRequest.error ?? 'invalid request',
        completedAt: new Date().toISOString(),
      }))
      continue
    }
    const request = parsedRequest.request
    try {
      if (controller === undefined) throw new SpawnError('spawn/unsupported-host', 'this host mounts no sessionController service')
      const expired = request.expiresAt !== undefined && Date.parse(request.expiresAt) <= Date.now()
      const recordedActualId = attempts.byRequest.get(request.id)
        ?? (request.sessionId === undefined ? undefined : attempts.byRequested.get(request.sessionId))
      const recordedUnparsed = attempts.unparsedRequests.has(request.id)
        || (request.sessionId !== undefined && attempts.unparsedRequested.has(request.sessionId))
      const result = await processSpawnRequest(controller, request, timeoutMs, expired,
        recordedActualId, recordedUnparsed, attemptsFile)
      resultLines.push(JSON.stringify(result))
      processed += 1
    } catch (error) {
      const spawnError = error instanceof SpawnError ? error : new SpawnError('spawn/internal', spawnErrorText(error))
      resultLines.push(spawnResultLine(request, {
        ok: false,
        code: spawnError.code,
        message: spawnError.message,
        sessionId: spawnError.sessionId,
      }))
      console.error('[dsh-fleet] spawn ' + request.id + ' failed (' + spawnError.code + '): ' + spawnError.message)
    }
  }
  try {
    appendSpawnLines(paths.result, resultLines)
    appendSpawnLines(dead, deadLines)
  } catch {
    // Keep the processing batch; the next tick recovers and retries it.
    return processed
  }
  try { unlinkSync(processing) } catch { /* recovered on the next tick */ }
  return processed
}

function sendJson(response: HttpResponseLike, status: number, payload: unknown): void {
  response.writeHead(status, {
    'cache-control': 'no-store',
    'content-type': 'application/json; charset=utf-8',
  })
  response.end(JSON.stringify(payload))
}

function readBody(request: HttpRequestLike): Promise<string> {
  return new Promise((resolve, reject) => {
    const chunks: unknown[] = []
    let size = 0
    let settled = false
    const onData = (chunk: unknown): void => {
      if (settled) return
      const buffer = Buffer.isBuffer(chunk) ? chunk : Buffer.from(String(chunk))
      size += buffer.length
      if (size > MAX_BODY) {
        settled = true
        reject(new HttpError(413, 'request body too large'))
        return
      }
      chunks.push(buffer)
    }
    request.on?.('data', onData)
    request.on?.('end', () => {
      if (settled) return
      settled = true
      resolve(Buffer.concat(chunks).toString('utf8'))
    })
    request.on?.('error', (error) => {
      if (settled) return
      settled = true
      reject(error)
    })
  })
}

/** Parse a JSON object body, mapping client mistakes to 400 instead of 500. */
async function readJsonBody(request: HttpRequestLike): Promise<Record<string, unknown>> {
  const text = await readBody(request)
  let parsed: unknown
  try {
    parsed = JSON.parse(text)
  } catch {
    throw new HttpError(400, 'invalid JSON body')
  }
  if (parsed === null || typeof parsed !== 'object' || Array.isArray(parsed)) {
    throw new HttpError(400, 'JSON body must be an object')
  }
  return parsed as Record<string, unknown>
}

/**
 * Guard a route handler so an unexpected error becomes a JSON 500 instead of
 * an unhandled rejection. Admission is owned by the host web server: routes
 * registered without an `auth` policy default to `required`, so the old
 * `ctx.connection.requestRejection` pre-check (removed from DSH) is gone.
 */
function fenced(handler: (req: HttpRequestLike, res: HttpResponseLike) => Promise<void> | void) {
  return async (request: HttpRequestLike, response: HttpResponseLike): Promise<void> => {
    try {
      await handler(request, response)
    } catch (error) {
      if (error instanceof HttpError) {
        sendJson(response, error.status, { ok: false, error: error.message })
        return
      }
      // Never echo parser/runtime internals to the browser; keep them in the log.
      console.error('[dsh-fleet] route failed:', error)
      sendJson(response, 500, { ok: false, error: 'internal error' })
    }
  }
}

// ---------------------------------------------------------------------------
// New-session model balancer
// ---------------------------------------------------------------------------

/** One provider/model pair a new Session can be rotated onto. */
export interface ModelBalancerCandidate {
  provider: string
  model: string
  reasoningEffort?: string
}

/** An assignment persisted for diagnostics; it contains no credentials. */
export interface ModelBalancerAssignment extends ModelBalancerCandidate {
  sessionId: string
  at: string
}

/** Durable rotation cursor. `nextIndex` is always normalized into the candidate array. */
export interface ModelBalancerStateFile {
  version: 1
  nextIndex: number
  assigned: number
  lastAssignment?: ModelBalancerAssignment
  updatedAt?: string
}

export interface ModelBalancerLoadedConfig {
  configFile: string
  stateFile: string
  providers: ModelBalancerCandidate[]
  warning?: string
}

export interface ModelBalancerStatus {
  configFile: string
  stateFile: string
  providers: ModelBalancerCandidate[]
  nextIndex: number
  nextProvider: ModelBalancerCandidate
  assigned: number
  lastAssignment: ModelBalancerAssignment | null
  recent: ModelBalancerAssignment[]
  warning?: string
}

/**
 * Default pool. `opencode-go` (the old key / exhausted quota route) is
 * deliberately absent: adding it requires an explicit config edit.
 */
export const DEFAULT_MODEL_BALANCER_PROVIDERS: readonly ModelBalancerCandidate[] = Object.freeze([
  Object.freeze({ provider: 'fi', model: 'deepseek-v4.1-flash', reasoningEffort: 'max' }),
  Object.freeze({ provider: 'opencode-go-2', model: 'deepseek-v4.1-flash', reasoningEffort: 'max' }),
])

/** The editable pool configuration; runtime state stays beside it unless overridden. */
export function modelBalancerConfigFile(): string {
  return join(dshHome(), 'dsh-fleet', 'model-balancer.json')
}

function defaultModelBalancerStateFile(configFile: string): string {
  return join(dirname(configFile), 'model-balancer-state.json')
}

function copyModelBalancerCandidate(candidate: ModelBalancerCandidate): ModelBalancerCandidate {
  return {
    provider: candidate.provider,
    model: candidate.model,
    ...(candidate.reasoningEffort === undefined ? {} : { reasoningEffort: candidate.reasoningEffort }),
  }
}

function defaultModelBalancerProviders(): ModelBalancerCandidate[] {
  return DEFAULT_MODEL_BALANCER_PROVIDERS.map(copyModelBalancerCandidate)
}

function expandHomePath(file: string): string {
  if (file === '~') return homedir()
  if (file.startsWith('~/') || file.startsWith('~\\')) return join(homedir(), file.slice(2))
  return file
}

function errorSummary(error: unknown): string {
  return error instanceof Error ? error.message : String(error)
}

/**
 * Start on the second candidate so the first new session after deploying with
 * `[fi, opencode-go-2]` lands on `opencode-go-2` (the lighter quota at the time
 * this policy was requested). A single-entry pool starts on its only entry.
 */
function initialModelBalancerIndex(providerCount: number): number {
  return providerCount > 1 ? 1 : 0
}

function normalizeModelBalancerCandidate(value: unknown): ModelBalancerCandidate | undefined {
  if (value === null || typeof value !== 'object' || Array.isArray(value)) return undefined
  const record = value as Record<string, unknown>
  const provider = typeof record.provider === 'string' ? record.provider.trim() : ''
  const model = typeof record.model === 'string' ? record.model.trim() : ''
  if (provider === '' || model === '') return undefined
  const rawEffort = record.reasoningEffort
  if (rawEffort !== undefined && rawEffort !== null && typeof rawEffort !== 'string') return undefined
  const effort = typeof rawEffort === 'string' ? rawEffort.trim() : ''
  if (rawEffort !== undefined && rawEffort !== null && effort === '') return undefined
  return {
    provider,
    model,
    ...(effort === '' ? {} : { reasoningEffort: effort }),
  }
}

function normalizeModelBalancerAssignment(value: unknown): ModelBalancerAssignment | undefined {
  if (value === null || typeof value !== 'object' || Array.isArray(value)) return undefined
  const candidate = normalizeModelBalancerCandidate(value)
  if (candidate === undefined) return undefined
  const record = value as Record<string, unknown>
  const sessionId = typeof record.sessionId === 'string' ? record.sessionId : ''
  if (sessionId === '') return undefined
  return {
    sessionId,
    ...candidate,
    at: typeof record.at === 'string' ? record.at : '',
  }
}

/**
 * Read and validate the editable model pool. Missing config is normal (the
 * built-in two-provider pool is used); malformed config falls back to that pool
 * with a warning instead of blocking new sessions or touching the global default.
 */
export function readModelBalancerConfig(configFile: string = modelBalancerConfigFile()): ModelBalancerLoadedConfig {
  const fallback = (warning?: string): ModelBalancerLoadedConfig => ({
    configFile,
    stateFile: defaultModelBalancerStateFile(configFile),
    providers: defaultModelBalancerProviders(),
    ...(warning === undefined ? {} : { warning }),
  })
  if (!existsSync(configFile)) return fallback()

  let parsed: unknown
  try {
    parsed = JSON.parse(readFileSync(configFile, 'utf8'))
  } catch (error) {
    return fallback('could not read config ' + configFile + ': ' + errorSummary(error) + '; using built-in providers')
  }
  if (parsed === null || typeof parsed !== 'object' || Array.isArray(parsed)) {
    return fallback('config ' + configFile + ' must be a JSON object; using built-in providers')
  }
  const record = parsed as Record<string, unknown>
  if (!Array.isArray(record.providers) || record.providers.length === 0) {
    return fallback('config ' + configFile + ' must define a non-empty providers array; using built-in providers')
  }
  const providers: ModelBalancerCandidate[] = []
  for (const raw of record.providers) {
    const candidate = normalizeModelBalancerCandidate(raw)
    if (candidate === undefined) {
      return fallback('config ' + configFile + ' has an invalid provider entry (provider and model are required); using built-in providers')
    }
    providers.push(candidate)
  }

  let stateFile = defaultModelBalancerStateFile(configFile)
  let warning: string | undefined
  if (record.stateFile !== undefined && record.stateFile !== null) {
    if (typeof record.stateFile !== 'string' || record.stateFile.trim() === '') {
      warning = 'config ' + configFile + ' has an invalid stateFile; using ' + stateFile
    } else {
      const configured = expandHomePath(record.stateFile.trim())
      stateFile = isAbsolute(configured) ? configured : resolve(dirname(configFile), configured)
    }
  }
  return {
    configFile,
    stateFile,
    providers,
    ...(warning === undefined ? {} : { warning }),
  }
}

interface ModelBalancerLoadedState {
  state?: ModelBalancerStateFile
  warning?: string
}

function readModelBalancerState(stateFile: string): ModelBalancerLoadedState {
  if (!existsSync(stateFile)) return {}
  let parsed: unknown
  try {
    parsed = JSON.parse(readFileSync(stateFile, 'utf8'))
  } catch (error) {
    return { warning: 'could not read state ' + stateFile + ': ' + errorSummary(error) + '; starting at the initial index' }
  }
  if (parsed === null || typeof parsed !== 'object' || Array.isArray(parsed)) {
    return { warning: 'state ' + stateFile + ' must be a JSON object; starting at the initial index' }
  }
  const record = parsed as Record<string, unknown>
  const nextIndex = record.nextIndex
  if (typeof nextIndex !== 'number' || !Number.isSafeInteger(nextIndex) || nextIndex < 0) {
    return { warning: 'state ' + stateFile + ' has an invalid nextIndex; starting at the initial index' }
  }
  const assigned = typeof record.assigned === 'number' && Number.isSafeInteger(record.assigned) && record.assigned >= 0
    ? record.assigned
    : 0
  const lastAssignment = normalizeModelBalancerAssignment(record.lastAssignment)
  return {
    state: {
      version: 1,
      nextIndex,
      assigned,
      ...(lastAssignment === undefined ? {} : { lastAssignment }),
      ...(typeof record.updatedAt === 'string' ? { updatedAt: record.updatedAt } : {}),
    },
  }
}

/** Persist the cursor atomically so a crash cannot leave half-written state. */
function writeModelBalancerState(stateFile: string, state: ModelBalancerStateFile): void {
  mkdirSync(dirname(stateFile), { recursive: true })
  const tmp = stateFile + '.tmp-' + process.pid + '-' + Date.now().toString(36) + '-' + Math.random().toString(36).slice(2, 8)
  try {
    writeFileSync(tmp, JSON.stringify(state, null, 2) + '\n', 'utf8')
    renameSync(tmp, stateFile)
  } catch (error) {
    try {
      if (existsSync(tmp)) unlinkSync(tmp)
    } catch { /* best-effort cleanup; the original error is what matters */ }
    throw error
  }
}

interface ModelBalancerAgentLike {
  id?: unknown
  session?: {
    id?: unknown
    header?: {
      origin?: unknown
      isSeeded?: unknown
      delegationDepth?: unknown
    }
    snapshotEvents?: () => unknown
    ownEvents?: () => unknown
    events?: unknown
  }
  model?: {
    select?: (selection: ModelBalancerCandidate) => unknown
  }
}

/**
 * Read the durable subset we care about. `snapshotEvents` is the installed
 * 0.4.0-rc.2 synchronous API; `ownEvents`/`events` keep older/fake hosts
 * compatible. An unreadable log is treated as "no recorded selection" so a
 * genuinely fresh session is not blocked by a diagnostics-only read failure.
 */
function sessionHasModelSelection(session: NonNullable<ModelBalancerAgentLike['session']>): boolean {
  const hasSelection = (events: unknown): boolean => Array.isArray(events)
    && events.some((event) => {
      if (event === null || typeof event !== 'object') return false
      return (event as { type?: unknown }).type === 'model/selection'
    })
  for (const method of ['snapshotEvents', 'ownEvents'] as const) {
    const reader = session[method]
    if (typeof reader !== 'function') continue
    try {
      if (hasSelection(reader.call(session))) return true
    } catch {
      // Try the next reader; a genuinely fresh Session has nothing to find.
      continue
    }
  }
  return hasSelection(session.events)
}

function isRotatableNewSession(agent: unknown): agent is ModelBalancerAgentLike {
  if (agent === null || typeof agent !== 'object') return false
  const candidate = agent as ModelBalancerAgentLike
  const session = candidate.session
  if (session === undefined || session === null || typeof session !== 'object') return false
  const header = session.header
  if (header === undefined || header === null || typeof header !== 'object') return false
  // Subagent, side conversation, rewind, and fork children must keep their
  // existing route: only an ordinary, unseeded, top-level new Session balances.
  if (header.origin !== undefined && header.origin !== null) return false
  if (header.isSeeded === true) return false
  if (header.delegationDepth !== undefined && header.delegationDepth !== null && header.delegationDepth !== 0) return false
  return !sessionHasModelSelection(session)
}

/**
 * Per-host model rotation. The listener is synchronous and serialized by DSH's
 * `agent/created` dispatch, so reading the state once and advancing in memory is
 * race-free inside one host process. Persistence failures never block the
 * selection: the in-memory cursor continues and the next successful write
 * catches the file up.
 */
class ModelBalancer {
  private readonly configFile: string
  private initialized = false
  private stateFile: string | undefined
  private nextIndex: number | undefined
  private assigned = 0
  private lastAssignment: ModelBalancerAssignment | undefined
  private recent: ModelBalancerAssignment[] = []
  private warning: string | undefined

  constructor(options: { configFile?: string } = {}) {
    this.configFile = options.configFile ?? modelBalancerConfigFile()
  }

  private noteWarning(message: string): void {
    this.warning = message
    try {
      console.warn('[dsh-fleet] model-balancer: ' + message)
    } catch { /* logging must never break event delivery */ }
  }

  private adoptState(config: ModelBalancerLoadedConfig): void {
    if (this.initialized && this.stateFile === config.stateFile) return
    this.initialized = true
    this.stateFile = config.stateFile
    const loaded = readModelBalancerState(config.stateFile)
    if (loaded.warning !== undefined) this.noteWarning(loaded.warning)
    this.nextIndex = loaded.state?.nextIndex
    this.assigned = loaded.state?.assigned ?? 0
    this.lastAssignment = loaded.state?.lastAssignment
    this.recent = this.lastAssignment === undefined ? [] : [this.lastAssignment]
  }

  private pick(providers: ModelBalancerCandidate[]): { index: number; candidate: ModelBalancerCandidate } {
    const count = providers.length
    const index = typeof this.nextIndex === 'number' && Number.isSafeInteger(this.nextIndex) && this.nextIndex >= 0
      ? this.nextIndex % count
      : initialModelBalancerIndex(count)
    return { index, candidate: copyModelBalancerCandidate(providers[index]) }
  }

  handleAgentCreated(payload: unknown): void {
    try {
      if (payload === null || typeof payload !== 'object') return
      const event = payload as { agent?: unknown; source?: unknown }
      // `startup` is the only fresh-creation source. Resume, clear and compact
      // sessions retain their recorded route.
      if (event.source !== 'startup') return
      const agent = event.agent as ModelBalancerAgentLike | undefined
      if (!isRotatableNewSession(agent)) return
      if (agent === undefined || agent.model === undefined || typeof agent.model.select !== 'function') {
        this.noteWarning('a new session has no agent.model.select; skipped')
        return
      }

      const config = readModelBalancerConfig(this.configFile)
      if (config.warning !== undefined) this.noteWarning(config.warning)
      this.adoptState(config)
      const { index, candidate } = this.pick(config.providers)

      // The ONLY model write: an AgentModel selection appends one
      // `model/selection` event to this Session. It never saves the global default.
      agent.model.select(copyModelBalancerCandidate(candidate))

      const sessionId = typeof agent.session?.id === 'string' && agent.session.id !== ''
        ? agent.session.id
        : (typeof agent.id === 'string' ? agent.id : 'unknown-session')
      const assignment: ModelBalancerAssignment = {
        sessionId,
        ...copyModelBalancerCandidate(candidate),
        at: new Date().toISOString(),
      }
      this.nextIndex = (index + 1) % config.providers.length
      this.assigned += 1
      this.lastAssignment = assignment
      this.recent = [...this.recent, assignment].slice(-5)

      try {
        writeModelBalancerState(config.stateFile, {
          version: 1,
          nextIndex: this.nextIndex,
          assigned: this.assigned,
          lastAssignment: assignment,
          updatedAt: assignment.at,
        })
      } catch (error) {
        this.noteWarning('could not persist state to ' + config.stateFile + ': ' + errorSummary(error) + '; continuing in memory')
      }
      try {
        console.log('[dsh-fleet] model-balancer: ' + sessionId + ' -> ' + candidate.provider + '/' + candidate.model)
      } catch { /* logging must never affect assignment */ }
    } catch (error) {
      // A synchronous throw from an `agent/created` listener vetoes agent
      // publication in DSH. Contain every failure here.
      this.noteWarning('assignment skipped: ' + errorSummary(error))
    }
  }

  status(): ModelBalancerStatus {
    const config = readModelBalancerConfig(this.configFile)
    if (config.warning !== undefined && config.warning !== this.warning) this.noteWarning(config.warning)
    this.adoptState(config)
    const { index, candidate } = this.pick(config.providers)
    return {
      configFile: config.configFile,
      stateFile: config.stateFile,
      providers: config.providers.map(copyModelBalancerCandidate),
      nextIndex: index,
      nextProvider: candidate,
      assigned: this.assigned,
      lastAssignment: this.lastAssignment === undefined ? null : { ...this.lastAssignment },
      recent: this.recent.map((assignment) => ({ ...assignment })),
      ...(this.warning === undefined ? {} : { warning: this.warning }),
    }
  }
}

export function apply(ctx: HostContext): void {
  const modelBalancer = new ModelBalancer()
  ctx.effect(() => {
    const disposeHealth = ctx.webServer.register({
      kind: 'exact',
      path: '/fleet/api/health',
      auth: 'required',
      handler: fenced((request, response) => {
        sendJson(response, 200, { ok: true, plugin: name, time: new Date().toISOString() })
      }),
    })
    const disposeState = ctx.webServer.register({
      kind: 'exact',
      path: '/fleet/api/state',
      auth: 'required',
      handler: fenced(async (request, response) => {
        const method = (request.method || 'GET').toUpperCase()
        if (method === 'GET') {
          sendJson(response, 200, {
            ok: true,
            state: readState(),
            briefingVersion: BRIEFING_VERSION,
            archiveHours: archiveHoursFromEnv(),
            // R1/R3/R5: command-center pinned reminder items (`GET /fleet/api/pending`).
            pending: readPendingSummary(),
          })
          return
        }
        if (method !== 'POST') {
          sendJson(response, 405, { ok: false, error: 'method not allowed' })
          return
        }
        const body = await readJsonBody(request)
        // Partial merge: the UI owns the commander pointer, the host owns the
        // briefing records, so a client POST can never erase injection history.
        // The whole read-modify-write runs under the state lock: a briefing that
        // finishes its async inject meanwhile re-reads before writing, too.
        const state = await withStateLock(() => {
          const next = readState()
          if ('commanderSessionId' in body) {
            next.commanderSessionId = typeof body.commanderSessionId === 'string' && body.commanderSessionId !== ''
              ? body.commanderSessionId
              : null
          }
          if ('tasks' in body && Array.isArray(body.tasks)) next.tasks = sanitizeTaskBindings(normalizeTasks(body.tasks, false), next)
          // Removing a session card is a view concern; the session keeps running.
          if ('hiddenSessions' in body) next.hiddenSessions = normalizeHiddenSessions(body.hiddenSessions)
          next.updatedAt = new Date().toISOString()
          writeState(next)
          return next
        })
        sendJson(response, 200, { ok: true, state, briefingVersion: BRIEFING_VERSION, archiveHours: archiveHoursFromEnv() })
      }),
    })
    // Turn-end observability: read-only view of the completion diagnostics.
    // Kept on its own route so the operator can answer "did the hook fire, and
    // why was it skipped" without touching state.json or the browser.
    const disposeTurnEnd = ctx.webServer.register({
      kind: 'exact',
      path: '/fleet/api/turn-end',
      auth: 'required',
      handler: fenced((request, response) => {
        if ((request.method || 'GET').toUpperCase() !== 'GET') {
          sendJson(response, 405, { ok: false, error: 'method not allowed' })
          return
        }
        const paths = turnEndDiagnosticPaths()
        const stats = readTurnEndStats(paths)
        let recent: unknown[] = []
        try {
          recent = readFileSync(paths.log, 'utf8')
            .split(/\r?\n/)
            .filter((line) => line.trim() !== '')
            .slice(-20)
            .map((line) => {
              try { return JSON.parse(line) as unknown } catch { return { raw: line } }
            })
        } catch {
          // A missing log is normal before the first observed turn/end.
        }
        sendJson(response, 200, { ok: true, stats, recent, log: paths.log, statsFile: paths.stats })
      }),
    })
    // R1: read-only "待办摘要" for the operator and the command-center banner.
    // Suppressed/failed wake-ups are not allowed to exist only in a log.
    const disposePending = ctx.webServer.register({
      kind: 'exact',
      path: '/fleet/api/pending',
      auth: 'required',
      handler: fenced((request, response) => {
        if ((request.method || 'GET').toUpperCase() !== 'GET') {
          sendJson(response, 405, { ok: false, error: 'method not allowed' })
          return
        }
        const items = readPendingSummary()
        sendJson(response, 200, {
          ok: true,
          items,
          count: items.length,
          file: pendingSummaryFile(),
          updatedAt: items[0]?.updatedAt ?? items[0]?.at,
        })
      }),
    })
    // Read-only view of the new-session rotation: next cursor, provider pool,
    // and the most recent assignments make "did a new session get balanced?"
    // observable without reading the state file on disk.
    const disposeModelBalancer = ctx.webServer.register({
      kind: 'exact',
      path: '/fleet/api/model-balancer',
      auth: 'required',
      handler: fenced((request, response) => {
        if ((request.method || 'GET').toUpperCase() !== 'GET') {
          sendJson(response, 405, { ok: false, error: 'method not allowed' })
          return
        }
        sendJson(response, 200, { ok: true, ...modelBalancer.status() })
      }),
    })
    return () => { disposeHealth(); disposeState(); disposeTurnEnd(); disposePending(); disposeModelBalancer() }
  }, 'dsh-fleet: /fleet/api/*')

  // New-session model rotation. `agent/created` is serial and completes before
  // the agent drives queued work, so selecting here is safe and takes effect on
  // the first request. The handler is synchronous and contains every failure;
  // a throw from this listener would veto the host's agent publication.
  ctx.effect(() => {
    if (typeof ctx.on !== 'function') {
      console.warn('[dsh-fleet] model-balancer: agent/created feed unavailable; rotation disabled')
      return () => {}
    }
    try {
      const off = ctx.on('agent/created', (payload: unknown) => {
        try {
          modelBalancer.handleAgentCreated(payload)
        } catch (error) {
          console.error('[dsh-fleet] model-balancer: listener failed:', error)
        }
      })
      return () => {
        try { off() } catch { /* already disposed */ }
      }
    } catch (error) {
      console.error('[dsh-fleet] model-balancer: could not subscribe to agent/created:', error)
      return () => {}
    }
  }, 'dsh-fleet: model balancer')

  // Completion wake (path ③): the session feed is the hook. When a bound
  // worker's turn ends, queue ONE notice for the commander; the relay drain
  // below wakes that session on its next turn. A report that already claimed
  // the same taskId+round suppresses this notice (shared dedupe ledger).
  //
  // Every observed `turn/end` is recorded in `turn-end.log` + `turn-end-stats.json`
  // (exported at GET /fleet/api/turn-end) — including the skips: "the hook fired
  // and decided X" must be distinguishable from "the hook never fired".
  ctx.effect(() => {
    const diag = turnEndDiagnosticPaths()
    if (typeof ctx.on !== 'function') {
      // No session feed in this composition: record that fact instead of
      // leaving an empty log that looks like a broken hook.
      markTurnEndHook('unavailable', diag)
      return () => {}
    }
    markTurnEndHook('registered', diag)
    const paths = notifyLedgerPaths()
    const retry = (): void => {
      try { retryPendingWakes(paths) } catch (error) { console.error('[dsh-fleet] wake retry failed:', error) }
    }
    retry()
    const timer = setInterval(retry, 5000)
    const off = ctx.on('session/event', (session, event) => {
      if (event === null || typeof event !== 'object' || event.type !== 'turn/end') return
      const sessionId = (session as { id?: unknown } | null | undefined)?.id
      if (typeof sessionId !== 'string' || sessionId === '') return
      try {
        recordTurnEnd(decideTurnEnd(readState(), sessionId, paths), diag)
      } catch (error) {
        // A failed wake must never break the host's event delivery, but it must
        // still be visible: log it and count it as a skipped observation.
        console.error('[dsh-fleet] completion wake failed:', error)
        recordTurnEnd({
          at: new Date().toISOString(),
          sessionId,
          eventType: 'turn/end',
          outcome: 'skipped',
          reason: 'error',
          error: error instanceof Error ? error.message : String(error),
        }, diag)
      }
    })
    return () => {
      clearInterval(timer)
      try { off() } catch { /* already disposed */ }
    }
  }, 'dsh-fleet: completion wake')

  // Report parsing lives in the fleet sidecar (`tools/fleetd.py parse-reports`):
  // it scans the durable session logs and upserts state.tasks, so rule changes
  // need a sidecar restart, not a DSH restart. The host keeps only the stable
  // routes above and the file bridge. `parseFleetReports`/`upsertFleetReports`
  // stay exported as pure functions for tests.

  // The briefing route needs the host `agents` registry (dsh-agent). Nested
  // inject keeps the plugin loading on compositions without it; the client then
  // gets a 404 and shows the error instead of the plugin failing to boot.
  ctx.inject(['agents'], (scoped) => {
    const agents = scoped.agents
    /** Same-session requests must not both inject while one is awaiting the host. */
    const inFlight = new Set<string>()
    /** One relay per session at a time: two simultaneous injections would interleave. */
    const relaying = new Set<string>()
    scoped.effect(() => {
      const dispose = scoped.webServer.register({
        kind: 'exact',
        path: '/fleet/api/briefing',
        auth: 'required',
        handler: fenced(async (request, response) => {
          if ((request.method || '').toUpperCase() !== 'POST') {
            sendJson(response, 405, { ok: false, error: 'method not allowed' })
            return
          }
          const body = await readJsonBody(request)
          const sessionId = typeof body.sessionId === 'string' ? body.sessionId : ''
          if (sessionId === '') {
            sendJson(response, 400, { ok: false, error: 'sessionId is required' })
            return
          }
          // `force` is the explicit re-injection path (context compaction, agent
          // restart). Automatic calls stay deduplicated per session + version.
          const force = body.force === true
          const injected = readState().briefings[sessionId]
          if (!force && injected !== undefined && injected.version === BRIEFING_VERSION) {
            sendJson(response, 200, {
              ok: true,
              injected: false,
              alreadyInjected: true,
              sessionId,
              version: BRIEFING_VERSION,
            })
            return
          }
          const handle = agents?.get?.(sessionId)
          const agent = (handle?.agent ?? handle) as { inject?(input: unknown): unknown } | undefined
          if (agent === undefined || typeof agent.inject !== 'function') {
            sendJson(response, 409, { ok: false, error: 'no live agent for this session (open the conversation first)' })
            return
          }
          if (inFlight.has(sessionId)) {
            sendJson(response, 409, { ok: false, error: 'briefing injection already in progress for this session' })
            return
          }
          inFlight.add(sessionId)
          try {
            try {
              const outcome = agent.inject({
                // Inbox messages are identified; reusing the same id is rejected as
                // `message "..." is already pending`, so every injection gets one.
                id: 'fleet-briefing-' + Date.now().toString(36) + '-' + Math.random().toString(36).slice(2, 8),
                // The inbox stores the message verbatim and replays it as a
                // `user/message` event. History validation requires that event's
                // message to carry `role: "user"`; without it the session becomes
                // unloadable ("message must have role \"user\"") after the first turn.
                role: 'user',
                content: [{ type: 'text', text: BRIEFING }],
                // `kind: 'user'` is the documented source value for operator input.
                source: { kind: 'user' },
              })
              // The host may return a promise; a rejected/async failed inject must not
              // be recorded as success (otherwise the UI says 已注入 with no briefing).
              if (outcome !== null && typeof outcome === 'object' && typeof (outcome as { then?: unknown }).then === 'function') {
                await (outcome as PromiseLike<unknown>)
              }
            } catch (error) {
              sendJson(response, 409, { ok: false, error: error instanceof Error ? error.message : String(error) })
              return
            }
            // Re-read under the lock: a state POST (or another session's injection)
            // may have finished while this inject was awaiting the host.
            await withStateLock(() => {
              const latest = readState()
              latest.briefings[sessionId] = { version: BRIEFING_VERSION, injectedAt: new Date().toISOString() }
              latest.updatedAt = new Date().toISOString()
              writeState(latest)
            })
          } finally {
            inFlight.delete(sessionId)
          }
          sendJson(response, 200, { ok: true, injected: true, sessionId, version: BRIEFING_VERSION })
        }),
      })
      // A2A relay: the commander posts the operator's plain-language message into
      // another live session, so "tell T02 …" reaches that conversation verbatim.
      const disposeRelay = scoped.webServer.register({
        kind: 'exact',
        path: '/fleet/api/relay',
        auth: 'required',
        handler: fenced(async (request, response) => {
          if ((request.method || '').toUpperCase() !== 'POST') {
            sendJson(response, 405, { ok: false, error: 'method not allowed' })
            return
          }
          const body = await readJsonBody(request)
          const sessionId = typeof body.sessionId === 'string' ? body.sessionId : ''
          if (sessionId === '') {
            sendJson(response, 400, { ok: false, error: 'sessionId is required' })
            return
          }
          const text = typeof body.text === 'string' ? body.text.trim() : ''
          if (text === '') {
            sendJson(response, 400, { ok: false, error: 'text is required' })
            return
          }
          if (text.length > MAX_RELAY_TEXT) {
            sendJson(response, 400, { ok: false, error: 'text is too long (max ' + String(MAX_RELAY_TEXT) + ' chars)' })
            return
          }
          const relayHandle = agents?.get?.(sessionId)
          const relayAgent = (relayHandle?.agent ?? relayHandle) as RelayAgentLike | undefined
          if (relayAgent === undefined
            || (typeof relayAgent.steer !== 'function'
              && typeof relayAgent.followup !== 'function'
              && typeof relayAgent.inject !== 'function')) {
            sendJson(response, 409, { ok: false, error: 'no live agent for this session (open the conversation first)' })
            return
          }
          if (relaying.has(sessionId)) {
            sendJson(response, 409, { ok: false, error: 'a relay to this session is already in progress' })
            return
          }
          relaying.add(sessionId)
          const messageId = 'fleet-relay-' + Date.now().toString(36) + '-' + Math.random().toString(36).slice(2, 8)
          try {
            try {
              const outcome = deliverToAgent(relayAgent, {
                id: messageId,
                // Same history-validation invariant as the briefing injection.
                role: 'user',
                content: [{ type: 'text', text }],
                source: { kind: 'user' },
              })
              if (outcome !== null && typeof outcome === 'object' && typeof (outcome as { then?: unknown }).then === 'function') {
                await (outcome as PromiseLike<unknown>)
              }
            } catch (error) {
              sendJson(response, 409, { ok: false, error: error instanceof Error ? error.message : String(error) })
              return
            }
          } finally {
            relaying.delete(sessionId)
          }
          sendJson(response, 200, { ok: true, delivered: true, sessionId, messageId, chars: text.length })
        }),
      })
      return () => { dispose(); disposeRelay() }
    }, 'dsh-fleet: /fleet/api/briefing')

    // File-drop bridge: works without the browser cookie, so the commander (or a
    // script on this machine) can wake any live session. Drains once on startup.
    scoped.effect(() => {
      const tick = (): void => { void drainRelayQueue(agents).catch(() => { /* retried next tick */ }) }
      tick()
      const timer = setInterval(tick, 1500)
      return () => {
        clearInterval(timer)
        // Sessions the relay resumed are owned by this plugin instance; release
        // them so a reload does not leak live agents.
        void disposeResumedRelayAgents()
      }
    }, 'dsh-fleet: relay queue')
  })

  // New-Session bridge (B′): the only path from the local CLI to a fresh Session.
  // `sessionController` is optional in a composition; without it the queue is
  // simply never drained and `fleetd spawn` times out with a readable error.
  ctx.inject(['sessionController'], (scoped) => {
    scoped.effect(() => {
      const tick = (): void => {
        void drainSpawnQueue(scoped.sessionController).catch((error) => {
          console.error('[dsh-fleet] spawn queue drain failed:', error)
        })
      }
      tick()
      const timer = setInterval(tick, SPAWN_POLL_MS)
      return () => { clearInterval(timer) }
    }, 'dsh-fleet: spawn queue')
  })
}
