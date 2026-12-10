export async function fetchResearch(path, token, options = {}) {
  const headers = new Headers(options.headers)
  if (token) headers.set('Authorization', 'Bearer ' + token)
  const response = await fetch(path, { ...options, headers, redirect: 'error', cache: 'no-store' })
  if (response.ok) return response
  const body = await response.json().catch(() => ({}))
  const detail = typeof body.detail === 'string' ? body.detail : ''
  const errors = { OPERATOR_AUTH_REQUIRED: '此操作需要操作员令牌', TASK_NOT_FOUND: '任务不存在或当前令牌无权访问',
    ERP_MCP_DISABLED: '当前实例未启用 ERP MCP', SANDBOX_DISABLED: '当前实例未启用 Sandbox' }
  throw new Error(errors[detail] || detail || `请求失败（${response.status}）`)
}

export async function research(path, token, data) {
  const options = data === undefined ? {} : { method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(data) }
  return (await fetchResearch(path, token, options)).json()
}

export async function uploadFile(path, token, file) {
  if (file.size > 6 * 1024 * 1024) throw new Error('文件大小不能超过 6 MiB')
  const content_base64 = await new Promise((resolve, reject) => {
    const reader = new FileReader()
    reader.onload = () => resolve(reader.result.split(',')[1])
    reader.onerror = () => reject(new Error('无法读取文件'))
    reader.readAsDataURL(file)
  })
  return research(path, token, { name: file.name, content_base64 })
}

export function download(blob, name) {
  const href = URL.createObjectURL(blob)
  const link = document.createElement('a')
  link.href = href
  link.download = name
  link.click()
  setTimeout(() => URL.revokeObjectURL(href), 1000)
}
