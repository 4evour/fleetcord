/**
 * Zero-dependency Node ambient declarations for the host half.
 *
 * The packaged host ships no .d.ts and this package intentionally installs no
 * @types/node; it only needs this small slice of the Node surface at runtime.
 */

declare module 'node:fs' {
  export function existsSync(path: string): boolean
  export function mkdirSync(path: string, options?: { recursive?: boolean }): void
  export function readFileSync(path: string, encoding: string): string
  export function writeFileSync(path: string, data: string, encoding?: string): void
  export function appendFileSync(path: string, data: string, encoding?: string): void
  export function renameSync(oldPath: string, newPath: string): void
  export function unlinkSync(path: string): void
  export function statSync(path: string): { isDirectory(): boolean }
  export function readdirSync(path: string, options?: { withFileTypes?: boolean }): Array<{ name: string; isDirectory(): boolean }>
}

declare module 'node:crypto' {
  export function createHash(algorithm: string): {
    update(data: string): { digest(encoding: string): string }
    digest(encoding: string): string
  }
  export function randomUUID(): string
}

declare module 'node:os' {
  export function homedir(): string
}

declare module 'node:path' {
  export function join(...parts: string[]): string
  export function dirname(path: string): string
  export function isAbsolute(path: string): boolean
  export function resolve(...parts: string[]): string
}

declare const process: {
  env: Record<string, string | undefined>
  pid: number
}

declare const Buffer: {
  isBuffer(value: unknown): value is { length: number }
  from(value: unknown): { length: number; toString(encoding: string): string }
  concat(chunks: unknown[]): { toString(encoding: string): string }
}

declare function setInterval(handler: () => void, timeout: number): unknown
declare function clearInterval(handle: unknown): void
