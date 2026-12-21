import { afterEach, describe, expect, it, vi } from 'vitest'
import { ApiError, call, configCall, parseDetail, readableError } from './client'

const answer = (status: number, statusText: string, body: string) =>
  vi.stubGlobal('fetch', vi.fn(async () => new Response(body, { status, statusText })))

afterEach(() => vi.unstubAllGlobals())

describe('parseDetail', () => {
  it('reads a sentence', () => {
    expect(parseDetail({ detail: 'unknown storage device: x' }).errors).toEqual(['unknown storage device: x'])
  })
  it('reads a list of problems', () => {
    expect(parseDetail({ detail: { errors: ['a', 'b'] } }).errors).toEqual(['a', 'b'])
  })
  it("reads the request's validation errors", () => {
    expect(parseDetail({ detail: [{ loc: ['body', 'name'], msg: 'Field required' }] }).errors).toEqual(['Field required'])
  })
  it('reads the body as text', () => {
    expect(parseDetail('{"detail":"no profile 7"}').errors).toEqual(['no profile 7'])
  })
  it('names no problem for anything else', () => {
    expect(parseDetail('<html>502</html>').errors).toEqual([])
    expect(parseDetail(null).errors).toEqual([])
    expect(parseDetail({ detail: { errors: [] } }).errors).toEqual([])
  })
})

describe('ApiError', () => {
  it('shows the problems, without the status', () => {
    const e = new ApiError(409, 'Conflict', { detail: { errors: ['wrong passphrase', 'too old'] } })
    expect(e.message).toBe('wrong passphrase · too old')
    expect(e.errors).toEqual(['wrong passphrase', 'too old'])
    expect(e.status).toBe(409)
    expect(e.detail).toEqual({ errors: ['wrong passphrase', 'too old'] })
    expect(readableError(e)).toBe('wrong passphrase · too old')
  })
  it('falls back to the status line', () => {
    const e = new ApiError(502, 'Bad Gateway', '')
    expect(e.message).toBe('502 Bad Gateway')
    expect(e.errors).toEqual(['502 Bad Gateway'])
  })
})

describe('call', () => {
  it('answers with the JSON body', async () => {
    answer(200, 'OK', '{"a":1}')
    expect(await call('/api/x')).toEqual({ a: 1 })
  })
  it('throws an ApiError with the server\'s words', async () => {
    answer(404, 'Not Found', '{"detail":"Unknown device: \'x\'"}')
    const e = await call("/api/x").catch((e: ApiError) => e) as ApiError
    expect(e).toBeInstanceOf(ApiError)
    expect(e.status).toBe(404)
    expect(e.message).toBe("Unknown device: 'x'")
  })
})

describe('configCall', () => {
  it('spreads the body of an accepted call', async () => {
    answer(200, 'OK', '{"revision":"r2"}')
    expect(await configCall('/api/config/x')).toEqual({ ok: true, errors: [], revision: 'r2' })
  })
  it('lists the problems of a refused one', async () => {
    answer(409, 'Conflict', '{"detail":{"errors":["devices.x: unknown type"]}}')
    expect(await configCall('/api/config/x')).toEqual({ ok: false, status: 409, errors: ['devices.x: unknown type'] })
  })
  it('falls back to the status line', async () => {
    answer(500, 'Internal Server Error', 'oops')
    expect((await configCall('/api/config/x')).errors).toEqual(['500 Internal Server Error'])
  })
  it('says when the server is not reachable', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => { throw new TypeError('Failed to fetch') }))
    expect(await configCall('/api/config/x')).toEqual({ ok: false, errors: ['Server not reachable: Failed to fetch'] })
  })
})
