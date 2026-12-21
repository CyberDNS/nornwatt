// Support page (server/support_api.py): sections, defaults and the issue form.
import type { SupportInfo, SupportPreviewFile } from './types'
import { call, download, json } from './client'

export const fetchSupport = () => call<SupportInfo>('/api/support')
/** The bundle's files as they would be shared (anonymised). */
export const previewSupportBundle = (body: Record<string, unknown>) =>
  call<{ files: SupportPreviewFile[], size: number }>('/api/support/preview', json('POST', body))
/** The bundle file: `{ blob, disposition }`. */
export const downloadSupportBundle = (body: Record<string, unknown>) => download('/api/support/bundle', json('POST', body))
