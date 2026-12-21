import { afterEach, describe, expect, it, vi } from 'vitest'
import { UPLOAD_TOO_LARGE, uploadBackup } from './backup'

class FakeXhr {
  static answer = { status: 200, statusText: '', responseText: '' }
  status = 0
  statusText = ''
  responseText = ''
  upload: Record<string, unknown> = {}
  onload: () => void = () => {}
  onerror: () => void = () => {}
  open() {}
  setRequestHeader() {}
  send() {
    Object.assign(this, FakeXhr.answer)
    queueMicrotask(() => this.onload())
  }
}

function answer(status: number, statusText: string, responseText: string) {
  FakeXhr.answer = { status, statusText, responseText }
  vi.stubGlobal('XMLHttpRequest', FakeXhr)
  return uploadBackup(new Blob(['x']), 'pass')
}

afterEach(() => vi.unstubAllGlobals())

describe('uploadBackup', () => {
  it('explains a 413 with an HTML body', async () => {
    const r = await answer(413, 'Content Too Large', '<html><h1>413 Request Entity Too Large</h1></html>')
    expect(r.ok).toBe(false)
    expect(r.status).toBe(413)
    expect(r.errors).toEqual([UPLOAD_TOO_LARGE])
    expect(r.errors[0]).toContain('too large')
    expect(r.errors[0]).not.toBe('413 Content Too Large')
  })

  it('explains a 413 with an empty body', async () => {
    const r = await answer(413, 'Content Too Large', '')
    expect(r.errors).toEqual([UPLOAD_TOO_LARGE])
  })

  it('keeps the reasons of a refused import (409)', async () => {
    const detail = { ok: false, errors: ['wrong passphrase'] }
    const r = await answer(409, 'Conflict', JSON.stringify({ detail }))
    expect(r.errors).toEqual(['wrong passphrase'])
    expect(r.report).toEqual(detail)
  })

  it('keeps other answers as before', async () => {
    expect((await answer(400, 'Bad Request', JSON.stringify({ detail: 'the upload is empty' }))).errors)
      .toEqual(['the upload is empty'])
    expect((await answer(502, 'Bad Gateway', '')).errors).toEqual(['502 Bad Gateway'])
  })
})
