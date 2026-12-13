export const SESSION = '::operator-session::'

let accountId
export function bindAccount(value) { accountId = value }

function clientBinding() {
  let value = localStorage.getItem('rp.client')
  if (!value) {
    value = crypto.randomUUID().replaceAll('-', '')
    localStorage.setItem('rp.client', value)
  }
  return value
}

export async function fetchResearch(path, token, options = {}) {
  const headers = new Headers(options.headers)
  if (token === SESSION || path === '/api/session') headers.set('X-RP-Client', clientBinding())
  if (token && token !== SESSION) headers.set('Authorization', 'Bearer ' + token)
  if (accountId && token === SESSION) headers.set('X-RP-Account', accountId)
  const response = await fetch(path, { ...options, headers, redirect: 'error', cache: 'no-store' })
  if (response.ok) return response
  if (token === SESSION && path !== '/api/account/login' && response.status === 401) window.dispatchEvent(new Event('rp-session-expired'))
  const body = await response.json().catch(() => ({}))
  const detail = typeof body.detail === 'string' ? body.detail : ''
  const errors = { LOCAL_MODEL_UNAVAILABLE_OR_CHANGED:'模型不存在或版本已变化，请刷新列表或联系管理员下载。',MODEL_ALREADY_INSTALLED:'本机已有该模型，无需下载。',MODEL_SIZE_UNKNOWN:'无法读取官方模型清单，请检查模型名称和网络。',LOCAL_INFERENCE_FAILED:'推理失败，请检查本机服务及资源。',MODEL_MISSING_OR_LOADED:'模型不存在或仍在运行。',MODEL_FORBIDDEN:'当前账号无权使用该模型。', OPERATOR_AUTH_REQUIRED: '此操作需要操作员令牌', TASK_NOT_FOUND: '任务不存在或当前令牌无权访问',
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
