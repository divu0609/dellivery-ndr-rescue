export interface Conversation {
  id: string
  awb: string
  ndr_id?: string
  brand: string
  reason_code: string
  language: string
  status: string
  outcome_action?: string | null
  outcome_payload?: Record<string, unknown> | null
  customer_name: string
  customer_phone_masked: string
  address: { line1?: string; landmark?: string; city?: string; pincode?: string }
  cod_amount: number
  payment_mode: string
  payment_link?: string | null
  opted_out: boolean
  reminder_sent: boolean
  human_takeover: boolean
  voice_escalation_triggered: boolean
  cost_inr: number
  created_at: string
  updated_at: string
  resolved_at?: string | null
}

export interface ChatMessage {
  id: string
  conversation_id: string
  sender: 'agent' | 'customer' | 'ops' | 'system'
  text: string
  masked_text: string
  language: string
  created_at: string
}

export interface TimelineEvent {
  id: string
  conversation_id: string
  awb: string
  event_type: string
  detail: string
  idempotency_key?: string | null
  created_at: string
}

export interface Metrics {
  total_conversations: number
  contacted: number
  resolved: number
  rescued: number
  rescued_pct: number
  rto: number
  opted_out: number
  escalated: number
  median_resolve_seconds: number
  avg_resolve_seconds: number
  total_cost_inr: number
  cost_per_rescued_inr: number
  estimated_rto_savings_inr: number
}

export interface BrandConfig {
  brand: string
  tone: string
  allowed_actions: string[]
  allowed_languages: string[]
}

export interface EvalResult {
  total: number
  passed: number
  failed: number
  accuracy_pct: number
  by_action: Record<string, { passed?: number; failed?: number }>
  by_language: Record<string, { passed?: number; failed?: number }>
  cost_per_rescued_inr: number
  rescued_count: number
}

async function req<T>(url: string, options?: RequestInit): Promise<T> {
  const res = await fetch(url, {
    headers: { 'Content-Type': 'application/json', ...(options?.headers || {}) },
    ...options,
  })
  if (!res.ok) {
    const errText = await res.text()
    throw new Error(errText || `HTTP ${res.status}`)
  }
  return res.json() as Promise<T>
}

export const api = {
  createTenant: (name: string) =>
    req<{ tenant_id: string; api_key: string; ndr_events: number }>('/api/sandbox/tenant', {
      method: 'POST',
      body: JSON.stringify({ name }),
    }),
  createSandboxNdr: (payload: { tms_api_key: string; reason_code: string; language: string; customer_name: string }) =>
    req<{ ndr: Record<string, unknown>; conversation_id: string; messages: { text: string }[] }>('/api/sandbox/ndr', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),
  syncNdrs: (tms_api_key: string, max_pages = 1, limit_conversations = 15) =>
    req<{ fetched: number; started: number; skipped: number }>('/api/tms/sync', {
      method: 'POST',
      body: JSON.stringify({ tms_api_key, max_pages, auto_start: true, limit_conversations }),
    }),
  listConversations: (filters: Record<string, string>) => {
    const params = new URLSearchParams()
    Object.entries(filters).forEach(([k, v]) => {
      if (v) params.set(k, v)
    })
    return req<{ items: Conversation[] }>(`/api/conversations?${params.toString()}`)
  },
  getConversation: (id: string, includeTms = true) =>
    req<{
      conversation: Conversation
      messages: ChatMessage[]
      timeline: TimelineEvent[]
      tms_snapshot: Record<string, unknown> | null
    }>(`/api/conversations/${id}?include_tms=${includeTms}`),
  sendCustomerMessage: (id: string, text: string) =>
    req<{ messages: { text: string }[] }>(`/api/conversations/${id}/customer-message`, {
      method: 'POST',
      body: JSON.stringify({ text }),
    }),
  sendOpsMessage: (id: string, text: string) =>
    req<ChatMessage>(`/api/conversations/${id}/ops-message`, {
      method: 'POST',
      body: JSON.stringify({ text }),
    }),
  toggleTakeover: (id: string, active: boolean) =>
    req<{ conversation: Conversation }>(`/api/conversations/${id}/takeover`, {
      method: 'POST',
      body: JSON.stringify({ active }),
    }),
  sendReminder: (id: string) =>
    req<{ sent: boolean; text?: string; reason?: string }>(`/api/conversations/${id}/remind`, {
      method: 'POST',
    }),
  triggerVoiceCall: (id: string) =>
    req<{ triggered: boolean; script?: string; reason?: string }>(`/api/conversations/${id}/voice-call`, {
      method: 'POST',
    }),
  getMetrics: () => req<Metrics>('/api/metrics'),
  listBrands: () => req<{ items: BrandConfig[] }>('/api/brands'),
  saveBrand: (brand: string, body: Omit<BrandConfig, 'brand'>) =>
    req<BrandConfig>(`/api/brands/${encodeURIComponent(brand)}`, {
      method: 'PUT',
      body: JSON.stringify(body),
    }),
  runEval: () => req<EvalResult>('/api/eval/run', { method: 'POST' }),
}
