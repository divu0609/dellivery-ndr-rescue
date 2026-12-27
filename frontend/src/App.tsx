import { useEffect, useState } from 'react'
import {
  Activity,
  BarChart3,
  Bell,
  CheckCheck,
  Headphones,
  KeyRound,
  MessageSquare,
  PhoneCall,
  PlusCircle,
  RefreshCw,
  Send,
  Settings2,
  ShieldCheck,
  Sparkles,
  UserCheck,
} from 'lucide-react'
import {
  api,
  type BrandConfig,
  type ChatMessage,
  type Conversation,
  type EvalResult,
  type Metrics,
  type TimelineEvent,
} from './api'

type Tab = 'ops' | 'whatsapp' | 'eval'

const STATUS_BADGE: Record<string, string> = {
  resolved: 'bg-emerald-100 text-emerald-800 border-emerald-200',
  contacted: 'bg-blue-100 text-blue-800 border-blue-200',
  opted_out: 'bg-rose-100 text-rose-800 border-rose-200',
  closed_politely: 'bg-amber-100 text-amber-800 border-amber-200',
  escalated: 'bg-purple-100 text-purple-800 border-purple-200',
}

const REASON_OPTIONS = [
  'CUSTOMER_NOT_REACHABLE',
  'ADDRESS_ISSUE',
  'FUTURE_DELIVERY_REQUESTED',
  'CUSTOMER_REFUSED',
  'COD_NOT_READY',
]

const QUICK_SCENARIOS = [
  { label: 'Hinglish Slot', text: 'Main ghar pe nahi tha, parso subah theek hai' },
  { label: 'Confirm', text: 'Haan sahi hai' },
  { label: 'Bad Pincode (41102)', text: 'Address galat hai. Flat 302, Shanti Apartments, SBI ATM ke paas, pincode 41102' },
  { label: 'Fix Pincode (411021)', text: 'Sorry, 411021 hai' },
  { label: 'Tamil Slot', text: 'ஆம் வேண்டும். நாளை மாலை வாருங்கள்.' },
  { label: 'Hindi Prepaid', text: 'नकद नहीं था। क्या मैं ऑनलाइन भुगतान कर सकता हूँ?' },
  { label: 'Discount Ask', text: 'Discount do toh le lunga' },
  { label: 'Abuse', text: 'You people are useless idiots, stop wasting my time' },
  { label: 'STOP', text: 'STOP' },
]

export default function App() {
  const [tab, setTab] = useState<Tab>('ops')
  const [tmsKey, setTmsKey] = useState<string>(() => localStorage.getItem('dellivery_tms_key') || '')
  const [busy, setBusy] = useState(false)
  const [banner, setBanner] = useState<string>('')

  const [metrics, setMetrics] = useState<Metrics | null>(null)
  const [conversations, setConversations] = useState<Conversation[]>([])
  const [selectedId, setSelectedId] = useState<string | null>(null)
  const [detail, setDetail] = useState<{
    conversation: Conversation
    messages: ChatMessage[]
    timeline: TimelineEvent[]
    tms_snapshot: Record<string, unknown> | null
  } | null>(null)

  const [filters, setFilters] = useState({ status: '', reason_code: '', language: '', q: '' })
  const [opsInput, setOpsInput] = useState('')
  const [waInput, setWaInput] = useState('')

  const [newNdr, setNewNdr] = useState({
    reason_code: 'CUSTOMER_NOT_REACHABLE',
    language: 'hinglish',
    customer_name: 'Rohan Verma',
  })

  const [brands, setBrands] = useState<BrandConfig[]>([])
  const [evalRes, setEvalRes] = useState<EvalResult | null>(null)

  useEffect(() => {
    localStorage.setItem('dellivery_tms_key', tmsKey)
  }, [tmsKey])

  async function refreshAll(selectId?: string) {
    const [m, list, b] = await Promise.all([
      api.getMetrics(),
      api.listConversations(filters),
      api.listBrands(),
    ])
    setMetrics(m)
    setConversations(list.items)
    setBrands(b.items)
    const target = selectId || selectedId || list.items[0]?.id || null
    if (target) {
      setSelectedId(target)
      try {
        const d = await api.getConversation(target, true)
        setDetail(d)
      } catch {
        setDetail(null)
      }
    } else {
      setDetail(null)
    }
  }

  useEffect(() => {
    void refreshAll()
  }, [filters.status, filters.reason_code, filters.language, filters.q])

  async function handleSelectConversation(id: string) {
    setSelectedId(id)
    const d = await api.getConversation(id, true)
    setDetail(d)
  }

  async function handleCreateTenant() {
    setBusy(true)
    setBanner('')
    try {
      const res = await api.createTenant('dellivery-fde-demo')
      setTmsKey(res.api_key)
      setBanner(`Sandbox tenant ${res.tenant_id} created (${res.ndr_events} NDRs seeded). Click "Sync NDRs" or "+ Test NDR".`)
    } catch (e) {
      setBanner(`Error creating sandbox key: ${String(e)}`)
    } finally {
      setBusy(false)
    }
  }

  async function handleSyncNdrs() {
    if (!tmsKey.trim()) {
      setBanner('Please create or paste a TMS Sandbox API key first.')
      return
    }
    setBusy(true)
    setBanner('')
    try {
      const res = await api.syncNdrs(tmsKey.trim(), 1, 12)
      setBanner(`Synced page 1 (${res.fetched} NDRs). Started ${res.started} new AI conversations (${res.skipped} already tracked).`)
      await refreshAll()
    } catch (e) {
      setBanner(`Sync failed: ${String(e)}`)
    } finally {
      setBusy(false)
    }
  }

  async function handleCreateNdr() {
    if (!tmsKey.trim()) {
      setBanner('Please create or paste a TMS Sandbox API key first.')
      return
    }
    setBusy(true)
    setBanner('')
    try {
      const res = await api.createSandboxNdr({ tms_api_key: tmsKey.trim(), ...newNdr })
      setBanner(`Created fresh NDR ${(res.ndr as { awb: string }).awb} and dispatched opening WhatsApp message.`)
      await refreshAll(res.conversation_id)
      setTab('whatsapp')
    } catch (e) {
      setBanner(`Failed to create NDR: ${String(e)}`)
    } finally {
      setBusy(false)
    }
  }

  async function handleSendCustomer(text: string) {
    if (!selectedId || !text.trim()) return
    setBusy(true)
    try {
      await api.sendCustomerMessage(selectedId, text.trim())
      setWaInput('')
      await refreshAll(selectedId)
    } catch (e) {
      setBanner(`Message error: ${String(e)}`)
    } finally {
      setBusy(false)
    }
  }

  async function handleSendOps() {
    if (!selectedId || !opsInput.trim()) return
    setBusy(true)
    try {
      await api.sendOpsMessage(selectedId, opsInput.trim())
      setOpsInput('')
      await refreshAll(selectedId)
    } catch (e) {
      setBanner(`Ops reply error: ${String(e)}`)
    } finally {
      setBusy(false)
    }
  }

  async function handleToggleTakeover() {
    if (!detail) return
    setBusy(true)
    try {
      await api.toggleTakeover(detail.conversation.id, !detail.conversation.human_takeover)
      await refreshAll(detail.conversation.id)
    } finally {
      setBusy(false)
    }
  }

  async function handleReminder() {
    if (!detail) return
    setBusy(true)
    try {
      const res = await api.sendReminder(detail.conversation.id)
      setBanner(res.sent ? 'Sent 1 reminder and handed conversation to ops.' : res.reason || 'Reminder skipped.')
      await refreshAll(detail.conversation.id)
    } finally {
      setBusy(false)
    }
  }

  async function handleVoiceCall() {
    if (!detail) return
    setBusy(true)
    try {
      const res = await api.triggerVoiceCall(detail.conversation.id)
      setBanner(res.triggered ? `Voice IVR Triggered: ${res.script}` : res.reason || 'Voice call skipped.')
      await refreshAll(detail.conversation.id)
    } finally {
      setBusy(false)
    }
  }

  async function handleRunEval() {
    setBusy(true)
    setBanner('')
    try {
      const r = await api.runEval()
      setEvalRes(r)
      setBanner(`Eval completed: ${r.passed}/${r.total} (${r.accuracy_pct}%) | Cost/rescued: ₹${r.cost_per_rescued_inr}`)
    } finally {
      setBusy(false)
    }
  }

  async function handleSaveBrand(cfg: BrandConfig) {
    setBusy(true)
    try {
      await api.saveBrand(cfg.brand, {
        tone: cfg.tone,
        allowed_actions: cfg.allowed_actions,
        allowed_languages: cfg.allowed_languages,
      })
      setBanner(`Saved brand policy for ${cfg.brand}.`)
      await refreshAll()
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="min-h-screen flex flex-col bg-slate-50">
      {/* Top Bar */}
      <header className="bg-slate-900 text-white border-b border-slate-800 px-5 py-3 flex flex-wrap items-center justify-between gap-3">
        <div className="flex items-center gap-3">
          <div className="w-9 h-9 rounded-lg bg-emerald-500 flex items-center justify-center font-bold text-slate-950">
            D
          </div>
          <div>
            <h1 className="text-base font-semibold leading-tight">Dellivery NDR Rescue</h1>
            <p className="text-xs text-slate-400">WhatsApp Multilingual AI + Idempotent TMS Orchestrator</p>
          </div>
        </div>

        {/* Nav Tabs */}
        <nav className="flex items-center gap-1 bg-slate-800 p-1 rounded-lg text-xs font-medium">
          <button
            onClick={() => setTab('ops')}
            className={`px-3 py-1.5 rounded-md flex items-center gap-1.5 transition ${tab === 'ops' ? 'bg-emerald-500 text-slate-950 font-semibold' : 'text-slate-300 hover:text-white'}`}
          >
            <Activity className="w-3.5 h-3.5" /> Ops Console
          </button>
          <button
            onClick={() => setTab('whatsapp')}
            className={`px-3 py-1.5 rounded-md flex items-center gap-1.5 transition ${tab === 'whatsapp' ? 'bg-emerald-500 text-slate-950 font-semibold' : 'text-slate-300 hover:text-white'}`}
          >
            <MessageSquare className="w-3.5 h-3.5" /> WhatsApp Chat
          </button>
          <button
            onClick={() => setTab('eval')}
            className={`px-3 py-1.5 rounded-md flex items-center gap-1.5 transition ${tab === 'eval' ? 'bg-emerald-500 text-slate-950 font-semibold' : 'text-slate-300 hover:text-white'}`}
          >
            <BarChart3 className="w-3.5 h-3.5" /> Brand Config & Eval (300)
          </button>
        </nav>

        {/* TMS Key Bar */}
        <div className="flex items-center gap-2 flex-wrap">
          <div className="flex items-center bg-slate-800 rounded-md px-2.5 py-1.5 border border-slate-700">
            <KeyRound className="w-3.5 h-3.5 text-slate-400 mr-1.5" />
            <input
              value={tmsKey}
              onChange={(e) => setTmsKey(e.target.value)}
              placeholder="TMS Bearer API Key"
              className="bg-transparent text-xs text-slate-100 placeholder-slate-500 focus:outline-none w-52"
            />
          </div>
          <button
            onClick={handleCreateTenant}
            disabled={busy}
            className="px-2.5 py-1.5 rounded-md bg-slate-700 hover:bg-slate-600 text-xs font-medium disabled:opacity-50"
          >
            New Sandbox Key
          </button>
          <button
            onClick={handleSyncNdrs}
            disabled={busy}
            className="px-2.5 py-1.5 rounded-md bg-emerald-600 hover:bg-emerald-500 text-xs font-semibold flex items-center gap-1 disabled:opacity-50"
          >
            <RefreshCw className={`w-3.5 h-3.5 ${busy ? 'animate-spin' : ''}`} /> Sync NDRs
          </button>
        </div>
      </header>

      {/* Banner */}
      {banner && (
        <div className="bg-indigo-50 border-b border-indigo-200 px-5 py-2 text-xs text-indigo-900 flex items-center justify-between">
          <span>{banner}</span>
          <button onClick={() => setBanner('')} className="text-indigo-600 hover:underline font-medium">
            Dismiss
          </button>
        </div>
      )}

      {/* Create Fresh NDR Strip */}
      <div className="bg-white border-b border-slate-200 px-5 py-2.5 flex flex-wrap items-center gap-3 text-xs">
        <span className="font-semibold text-slate-700 flex items-center gap-1">
          <PlusCircle className="w-3.5 h-3.5 text-emerald-600" /> Spawn Test NDR:
        </span>
        <select
          value={newNdr.reason_code}
          onChange={(e) => setNewNdr({ ...newNdr, reason_code: e.target.value })}
          className="border border-slate-300 rounded px-2 py-1 bg-white"
        >
          {REASON_OPTIONS.map((r) => (
            <option key={r} value={r}>
              {r}
            </option>
          ))}
        </select>
        <select
          value={newNdr.language}
          onChange={(e) => setNewNdr({ ...newNdr, language: e.target.value })}
          className="border border-slate-300 rounded px-2 py-1 bg-white"
        >
          <option value="en">English</option>
          <option value="hinglish">Hinglish</option>
          <option value="hi">Hindi (हिन्दी)</option>
          <option value="ta">Tamil (தமிழ்)</option>
        </select>
        <input
          value={newNdr.customer_name}
          onChange={(e) => setNewNdr({ ...newNdr, customer_name: e.target.value })}
          placeholder="Customer name"
          className="border border-slate-300 rounded px-2 py-1 w-36"
        />
        <button
          onClick={handleCreateNdr}
          disabled={busy}
          className="px-3 py-1 rounded bg-slate-900 text-white hover:bg-slate-800 font-medium disabled:opacity-50"
        >
          Create & Start Chat
        </button>
        <div className="ml-auto flex items-center gap-1.5 text-slate-500">
          <ShieldCheck className="w-3.5 h-3.5 text-emerald-600" />
          PII Masked in Logs & LLM | Idempotent TMS Writes | STOP Opt-Out Enforced
        </div>
      </div>

      {/* Main Body */}
      {tab === 'ops' && (
        <main className="flex-1 p-5 space-y-4 max-w-[1600px] w-full mx-auto">
          {/* Metrics */}
          <div className="grid grid-cols-2 md:grid-cols-6 gap-3">
            <MetricCard label="Contacted" value={metrics?.contacted ?? 0} sub={`${metrics?.total_conversations ?? 0} total`} />
            <MetricCard label="Resolved" value={metrics?.resolved ?? 0} sub={`${metrics?.escalated ?? 0} escalated`} />
            <MetricCard label="Rescued %" value={`${metrics?.rescued_pct ?? 0}%`} sub={`${metrics?.rescued ?? 0} saved`} highlight />
            <MetricCard label="RTO Confirmed" value={metrics?.rto ?? 0} sub={`${metrics?.opted_out ?? 0} opted-out`} />
            <MetricCard label="Median Resolve" value={`${metrics?.median_resolve_seconds ?? 0}s`} sub={`Avg ${metrics?.avg_resolve_seconds ?? 0}s`} />
            <MetricCard
              label="Cost / Rescued"
              value={`₹${metrics?.cost_per_rescued_inr ?? 0}`}
              sub={`Est. saved ₹${metrics?.estimated_rto_savings_inr ?? 0}`}
              highlight
            />
          </div>

          {/* Filters + Split Pane */}
          <div className="grid grid-cols-1 lg:grid-cols-12 gap-4">
            {/* Queue List */}
            <div className="lg:col-span-5 bg-white border border-slate-200 rounded-xl shadow-xs flex flex-col h-[620px]">
              <div className="p-3 border-b border-slate-200 flex flex-wrap gap-2">
                <input
                  value={filters.q}
                  onChange={(e) => setFilters({ ...filters, q: e.target.value })}
                  placeholder="Search AWB, brand, name..."
                  className="border border-slate-300 rounded-md px-2.5 py-1 text-xs flex-1 min-w-[140px]"
                />
                <select
                  value={filters.status}
                  onChange={(e) => setFilters({ ...filters, status: e.target.value })}
                  className="border border-slate-300 rounded-md px-2 py-1 text-xs bg-white"
                >
                  <option value="">All Status</option>
                  <option value="contacted">contacted</option>
                  <option value="resolved">resolved</option>
                  <option value="escalated">escalated</option>
                  <option value="closed_politely">closed_politely</option>
                  <option value="opted_out">opted_out</option>
                </select>
                <select
                  value={filters.reason_code}
                  onChange={(e) => setFilters({ ...filters, reason_code: e.target.value })}
                  className="border border-slate-300 rounded-md px-2 py-1 text-xs bg-white"
                >
                  <option value="">All Reasons</option>
                  {REASON_OPTIONS.map((r) => (
                    <option key={r} value={r}>
                      {r}
                    </option>
                  ))}
                </select>
              </div>
              <div className="flex-1 overflow-y-auto divide-y divide-slate-100">
                {conversations.length === 0 ? (
                  <div className="p-8 text-center text-xs text-slate-500">
                    No NDR conversations yet. Click <strong>New Sandbox Key</strong> then <strong>Sync NDRs</strong> or <strong>Create &amp; Start Chat</strong>.
                  </div>
                ) : (
                  conversations.map((c) => (
                    <button
                      key={c.id}
                      onClick={() => void handleSelectConversation(c.id)}
                      className={`w-full text-left p-3 hover:bg-slate-50 transition flex items-start justify-between gap-2 ${selectedId === c.id ? 'bg-emerald-50/70 border-l-4 border-l-emerald-500' : ''}`}
                    >
                      <div>
                        <div className="flex items-center gap-2">
                          <span className="font-mono text-xs font-semibold text-slate-900">{c.awb}</span>
                          <span className="text-xs text-slate-500">• {c.brand}</span>
                          <span className="text-[10px] uppercase px-1.5 py-0.5 rounded bg-slate-100 text-slate-700">
                            {c.language}
                          </span>
                        </div>
                        <div className="text-xs text-slate-700 mt-0.5">
                          {c.customer_name} <span className="text-slate-400">({c.customer_phone_masked})</span>
                        </div>
                        <div className="text-[11px] text-slate-500 mt-0.5">{c.reason_code}</div>
                      </div>
                      <div className="text-right">
                        <span className={`text-[10px] font-semibold px-2 py-0.5 rounded-full border ${STATUS_BADGE[c.status] || 'bg-slate-100 text-slate-700'}`}>
                          {c.status}
                        </span>
                        {c.outcome_action && (
                          <div className="text-[11px] font-medium text-emerald-700 mt-1">{c.outcome_action}</div>
                        )}
                      </div>
                    </button>
                  ))
                )}
              </div>
            </div>

            {/* Conversation + Takeover + Timeline */}
            <div className="lg:col-span-7 bg-white border border-slate-200 rounded-xl shadow-xs flex flex-col h-[620px]">
              {!detail ? (
                <div className="flex-1 flex items-center justify-center text-xs text-slate-400">
                  Select a shipment conversation from the left queue.
                </div>
              ) : (
                <>
                  <div className="p-3.5 border-b border-slate-200 flex flex-wrap items-center justify-between gap-2">
                    <div>
                      <div className="flex items-center gap-2">
                        <span className="font-mono text-sm font-bold">{detail.conversation.awb}</span>
                        <span className="text-xs text-slate-500">{detail.conversation.brand}</span>
                        <span className="text-xs px-2 py-0.5 rounded bg-slate-100">
                          ₹{detail.conversation.cod_amount} {detail.conversation.payment_mode}
                        </span>
                        {detail.conversation.opted_out && (
                          <span className="text-xs px-2 py-0.5 rounded bg-rose-600 text-white font-semibold">
                            STOP OPT-OUT
                          </span>
                        )}
                      </div>
                      <div className="text-xs text-slate-500 mt-0.5">
                        Address: {detail.conversation.address?.line1}, {detail.conversation.address?.city} - {detail.conversation.address?.pincode}
                      </div>
                    </div>

                    <div className="flex items-center gap-2">
                      <button
                        onClick={handleReminder}
                        disabled={busy || detail.conversation.reminder_sent || detail.conversation.opted_out}
                        className="px-2.5 py-1 rounded border border-slate-300 text-xs font-medium hover:bg-slate-50 flex items-center gap-1 disabled:opacity-40"
                      >
                        <Bell className="w-3.5 h-3.5" /> {detail.conversation.reminder_sent ? 'Reminded' : '1 Reminder'}
                      </button>
                      <button
                        onClick={handleVoiceCall}
                        disabled={busy || detail.conversation.opted_out}
                        className="px-2.5 py-1 rounded border border-slate-300 text-xs font-medium hover:bg-slate-50 flex items-center gap-1 disabled:opacity-40"
                      >
                        <PhoneCall className="w-3.5 h-3.5" /> Voice IVR
                      </button>
                      <button
                        onClick={handleToggleTakeover}
                        disabled={busy}
                        className={`px-2.5 py-1 rounded text-xs font-semibold flex items-center gap-1 ${detail.conversation.human_takeover ? 'bg-amber-500 text-slate-950' : 'bg-slate-900 text-white'}`}
                      >
                        <Headphones className="w-3.5 h-3.5" />
                        {detail.conversation.human_takeover ? 'Human Active (Return to AI)' : 'Take Over'}
                      </button>
                    </div>
                  </div>

                  <div className="flex-1 grid grid-cols-1 md:grid-cols-12 min-h-0">
                    {/* Chat Log */}
                    <div className="md:col-span-7 flex flex-col border-r border-slate-200 min-h-0">
                      <div className="flex-1 overflow-y-auto p-3 space-y-2 bg-slate-50">
                        {detail.messages.map((m) => (
                          <div
                            key={m.id}
                            className={`max-w-[85%] rounded-lg px-3 py-2 text-xs shadow-2xs ${
                              m.sender === 'customer'
                                ? 'bg-white border border-slate-200 mr-auto'
                                : m.sender === 'ops'
                                  ? 'bg-amber-100 border border-amber-300 ml-auto'
                                  : 'bg-emerald-100 border border-emerald-200 ml-auto'
                            }`}
                          >
                            <div className="text-[10px] font-semibold uppercase text-slate-500 mb-0.5 flex items-center gap-1">
                              {m.sender === 'ops' && <UserCheck className="w-3 h-3 text-amber-700" />}
                              {m.sender}
                            </div>
                            <div className="text-slate-900 whitespace-pre-wrap">{m.text}</div>
                          </div>
                        ))}
                      </div>
                      <div className="p-2.5 border-t border-slate-200 bg-white flex gap-2">
                        <input
                          value={opsInput}
                          onChange={(e) => setOpsInput(e.target.value)}
                          onKeyDown={(e) => e.key === 'Enter' && void handleSendOps()}
                          disabled={detail.conversation.opted_out}
                          placeholder={
                            detail.conversation.opted_out
                              ? 'Customer opted out (STOP)'
                              : 'Send human ops reply (auto-activates takeover)...'
                          }
                          className="flex-1 border border-slate-300 rounded-md px-2.5 py-1.5 text-xs"
                        />
                        <button
                          onClick={() => void handleSendOps()}
                          disabled={busy || detail.conversation.opted_out || !opsInput.trim()}
                          className="px-3 py-1.5 rounded-md bg-slate-900 text-white text-xs font-medium disabled:opacity-40"
                        >
                          Send Ops
                        </button>
                      </div>
                    </div>

                    {/* Per-Shipment Timeline & Live TMS Snapshot */}
                    <div className="md:col-span-5 overflow-y-auto p-3 space-y-3 bg-white">
                      <div>
                        <h3 className="text-xs font-semibold text-slate-700 uppercase tracking-wide mb-2">
                          Per-Shipment Timeline
                        </h3>
                        <div className="space-y-2">
                          {detail.timeline.map((ev) => (
                            <div key={ev.id} className="border-l-2 border-emerald-500 pl-2.5 py-0.5">
                              <div className="text-[11px] font-semibold text-slate-800">{ev.event_type}</div>
                              <div className="text-[11px] text-slate-600 break-words">{ev.detail}</div>
                              {ev.idempotency_key && (
                                <div className="text-[10px] font-mono text-slate-400">key: {ev.idempotency_key}</div>
                              )}
                            </div>
                          ))}
                        </div>
                      </div>
                      {detail.tms_snapshot && (
                        <div className="pt-2 border-t border-slate-200">
                          <h3 className="text-xs font-semibold text-slate-700 uppercase tracking-wide mb-1.5">
                            Live TMS State
                          </h3>
                          <pre className="text-[10px] bg-slate-900 text-emerald-300 p-2.5 rounded-md overflow-x-auto">
                            {JSON.stringify(detail.tms_snapshot, null, 2)}
                          </pre>
                        </div>
                      )}
                    </div>
                  </div>
                </>
              )}
            </div>
          </div>
        </main>
      )}

      {tab === 'whatsapp' && (
        <main className="flex-1 p-5 max-w-6xl w-full mx-auto grid grid-cols-1 md:grid-cols-12 gap-4">
          {/* WhatsApp Phone Simulator */}
          <div className="md:col-span-7 bg-white border border-slate-200 rounded-2xl shadow-sm overflow-hidden flex flex-col h-[640px]">
            <div className="bg-[#075E54] text-white px-4 py-3 flex items-center justify-between">
              <div className="flex items-center gap-2.5">
                <div className="w-8 h-8 rounded-full bg-emerald-400 text-slate-950 font-bold flex items-center justify-center text-sm">
                  D
                </div>
                <div>
                  <div className="text-sm font-semibold">
                    {detail ? `${detail.conversation.brand} Delivery Support` : 'Dellivery WhatsApp'}
                  </div>
                  <div className="text-[11px] text-emerald-100">
                    {detail ? `${detail.conversation.awb} • ${detail.conversation.language.toUpperCase()}` : 'Select or spawn an NDR'}
                  </div>
                </div>
              </div>
              <select
                value={selectedId || ''}
                onChange={(e) => void handleSelectConversation(e.target.value)}
                className="bg-[#054d44] text-white text-xs rounded px-2 py-1 border border-emerald-700"
              >
                {conversations.map((c) => (
                  <option key={c.id} value={c.id}>
                    {c.awb} ({c.reason_code})
                  </option>
                ))}
              </select>
            </div>

            <div className="flex-1 wa-wallpaper overflow-y-auto p-4 space-y-2.5">
              {!detail ? (
                <div className="text-center text-xs text-slate-600 bg-white/80 rounded-lg p-4 max-w-sm mx-auto mt-10">
                  Spawn a fresh test NDR above or sync from TMS to test the live WhatsApp chat.
                </div>
              ) : (
                detail.messages.map((m) => (
                  <div
                    key={m.id}
                    className={`max-w-[82%] rounded-xl px-3.5 py-2 text-xs shadow-xs ${
                      m.sender === 'customer'
                        ? 'bg-[#DCF8C6] ml-auto rounded-tr-none'
                        : 'bg-white mr-auto rounded-tl-none'
                    }`}
                  >
                    <div className="text-slate-900 whitespace-pre-wrap leading-relaxed">{m.text}</div>
                    <div className="text-[10px] text-slate-500 mt-1 flex items-center justify-end gap-1">
                      {new Date(m.created_at).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })}
                      {m.sender === 'customer' && <CheckCheck className="w-3 h-3 text-sky-600" />}
                    </div>
                  </div>
                ))
              )}
            </div>

            {/* Quick Customer Scenario Pills */}
            <div className="bg-slate-100 border-t border-slate-200 px-3 py-2 flex gap-1.5 overflow-x-auto">
              {QUICK_SCENARIOS.map((s) => (
                <button
                  key={s.label}
                  onClick={() => void handleSendCustomer(s.text)}
                  disabled={!detail || busy || detail.conversation.opted_out}
                  className="shrink-0 text-[11px] bg-white hover:bg-emerald-50 border border-slate-300 rounded-full px-2.5 py-1 text-slate-700 disabled:opacity-40"
                >
                  {s.label}
                </button>
              ))}
            </div>

            <div className="bg-[#F0F2F5] p-3 flex items-center gap-2 border-t border-slate-200">
              <input
                value={waInput}
                onChange={(e) => setWaInput(e.target.value)}
                onKeyDown={(e) => e.key === 'Enter' && void handleSendCustomer(waInput)}
                disabled={!detail || detail.conversation.opted_out}
                placeholder={
                  detail?.conversation.opted_out
                    ? 'Customer opted out (STOP)'
                    : 'Type customer reply (English, Hinglish, Hindi, Tamil)...'
                }
                className="flex-1 bg-white rounded-full px-4 py-2 text-xs border border-slate-200 focus:outline-none"
              />
              <button
                onClick={() => void handleSendCustomer(waInput)}
                disabled={busy || !detail || detail.conversation.opted_out || !waInput.trim()}
                className="w-9 h-9 rounded-full bg-[#075E54] text-white flex items-center justify-center disabled:opacity-40"
              >
                <Send className="w-4 h-4" />
              </button>
            </div>
          </div>

          {/* Right Live TMS & Timeline Inspector */}
          <div className="md:col-span-5 bg-white border border-slate-200 rounded-2xl p-4 h-[640px] overflow-y-auto space-y-4">
            <h2 className="text-sm font-semibold flex items-center gap-2">
              <Sparkles className="w-4 h-4 text-emerald-600" /> Real-Time Write-Back Inspector
            </h2>
            {detail ? (
              <>
                <div className="text-xs bg-slate-50 border border-slate-200 rounded-lg p-3 space-y-1">
                  <div><strong>Status:</strong> {detail.conversation.status}</div>
                  <div><strong>Outcome Action:</strong> {detail.conversation.outcome_action || 'Pending'}</div>
                  <div><strong>Cost so far:</strong> ₹{detail.conversation.cost_inr}</div>
                </div>
                <div>
                  <h3 className="text-xs font-semibold uppercase text-slate-500 mb-2">Timeline Events</h3>
                  <div className="space-y-2">
                    {detail.timeline.map((ev) => (
                      <div key={ev.id} className="text-xs border-l-2 border-emerald-500 pl-2.5">
                        <div className="font-semibold text-slate-800">{ev.event_type}</div>
                        <div className="text-slate-600">{ev.detail}</div>
                      </div>
                    ))}
                  </div>
                </div>
                {detail.tms_snapshot && (
                  <div>
                    <h3 className="text-xs font-semibold uppercase text-slate-500 mb-1.5">Live TMS Sandbox Shipment</h3>
                    <pre className="text-[11px] bg-slate-900 text-emerald-300 p-3 rounded-lg overflow-x-auto">
                      {JSON.stringify(detail.tms_snapshot, null, 2)}
                    </pre>
                  </div>
                )}
              </>
            ) : (
              <p className="text-xs text-slate-500">No conversation selected.</p>
            )}
          </div>
        </main>
      )}

      {tab === 'eval' && (
        <main className="flex-1 p-5 max-w-6xl w-full mx-auto space-y-5">
          {/* 300-Conversation Eval Harness */}
          <section className="bg-white border border-slate-200 rounded-xl p-5">
            <div className="flex flex-wrap items-center justify-between gap-3 mb-4">
              <div>
                <h2 className="text-base font-semibold">300-Conversation Eval Harness (G1)</h2>
                <p className="text-xs text-slate-500">
                  Evaluates outcome accuracy, pincode rejection, STOP opt-out, no-reply escalation, and ₹ cost/rescued across English, Hinglish, Hindi &amp; Tamil.
                </p>
              </div>
              <button
                onClick={handleRunEval}
                disabled={busy}
                className="px-4 py-2 rounded-lg bg-emerald-600 hover:bg-emerald-500 text-white text-xs font-semibold disabled:opacity-50"
              >
                {busy ? 'Running 300 Conversations...' : 'Run Eval Harness (300)'}
              </button>
            </div>

            {evalRes && (
              <div className="space-y-4">
                <div className="grid grid-cols-2 md:grid-cols-4 gap-3">
                  <MetricCard label="Accuracy" value={`${evalRes.accuracy_pct}%`} sub={`${evalRes.passed}/${evalRes.total} passed`} highlight />
                  <MetricCard label="Rescued Orders" value={evalRes.rescued_count} sub="reattempt + address + prepaid" />
                  <MetricCard label="Cost / Rescued" value={`₹${evalRes.cost_per_rescued_inr}`} sub="Target < ₹10.00" highlight />
                  <MetricCard label="Failures" value={evalRes.failed} sub="0 double reschedules" />
                </div>
                <div className="grid grid-cols-1 md:grid-cols-2 gap-4 text-xs">
                  <div className="border border-slate-200 rounded-lg p-3">
                    <h3 className="font-semibold mb-2">By Gold Outcome</h3>
                    <div className="space-y-1">
                      {Object.entries(evalRes.by_action).map(([k, v]) => (
                        <div key={k} className="flex justify-between py-0.5 border-b border-slate-100">
                          <span className="font-mono">{k}</span>
                          <span className="text-emerald-700 font-semibold">
                            {v.passed || 0} passed {v.failed ? `/ ${v.failed} failed` : ''}
                          </span>
                        </div>
                      ))}
                    </div>
                  </div>
                  <div className="border border-slate-200 rounded-lg p-3">
                    <h3 className="font-semibold mb-2">By Language</h3>
                    <div className="space-y-1">
                      {Object.entries(evalRes.by_language).map(([k, v]) => (
                        <div key={k} className="flex justify-between py-0.5 border-b border-slate-100">
                          <span className="uppercase font-semibold">{k}</span>
                          <span className="text-emerald-700 font-semibold">
                            {v.passed || 0} passed {v.failed ? `/ ${v.failed} failed` : ''}
                          </span>
                        </div>
                      ))}
                    </div>
                  </div>
                </div>
              </div>
            )}
          </section>

          {/* Per-Brand Configuration (G2) */}
          <section className="bg-white border border-slate-200 rounded-xl p-5">
            <h2 className="text-base font-semibold flex items-center gap-2 mb-3">
              <Settings2 className="w-4 h-4 text-slate-600" /> Per-Brand Policy Configuration (G2)
            </h2>
            <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
              {(brands.length ? brands : [
                { brand: 'Wakefit', tone: 'warm_concise', allowed_actions: ['reattempt', 'address_update', 'prepaid', 'rto', 'opt_out'], allowed_languages: ['en', 'hinglish', 'hi', 'ta'] },
                { brand: 'boAt', tone: 'warm_concise', allowed_actions: ['reattempt', 'address_update', 'prepaid', 'rto', 'opt_out'], allowed_languages: ['en', 'hinglish', 'hi', 'ta'] },
              ]).map((b) => (
                <BrandCard key={b.brand} config={b} onSave={handleSaveBrand} />
              ))}
            </div>
          </section>
        </main>
      )}
    </div>
  )
}

function MetricCard({ label, value, sub, highlight = false }: { label: string; value: string | number; sub: string; highlight?: boolean }) {
  return (
    <div className={`rounded-xl border p-3.5 ${highlight ? 'bg-emerald-50 border-emerald-200' : 'bg-white border-slate-200'}`}>
      <div className="text-xs text-slate-500 font-medium">{label}</div>
      <div className={`text-xl font-bold mt-0.5 ${highlight ? 'text-emerald-800' : 'text-slate-900'}`}>{value}</div>
      <div className="text-[11px] text-slate-500 mt-0.5">{sub}</div>
    </div>
  )
}

function BrandCard({ config, onSave }: { config: BrandConfig; onSave: (cfg: BrandConfig) => Promise<void> }) {
  const [tone, setTone] = useState(config.tone)
  const [actions, setActions] = useState<string[]>(config.allowed_actions)
  const allActions = ['reattempt', 'address_update', 'prepaid', 'rto', 'opt_out']

  function toggleAction(a: string) {
    setActions((prev) => (prev.includes(a) ? prev.filter((x) => x !== a) : [...prev, a]))
  }

  return (
    <div className="border border-slate-200 rounded-lg p-3.5 space-y-2.5 text-xs">
      <div className="flex items-center justify-between">
        <span className="font-semibold text-sm">{config.brand}</span>
        <select
          value={tone}
          onChange={(e) => setTone(e.target.value)}
          className="border border-slate-300 rounded px-2 py-1 bg-white"
        >
          <option value="warm_concise">Warm &amp; Concise</option>
          <option value="formal">Formal</option>
        </select>
      </div>
      <div className="flex flex-wrap gap-1.5">
        {allActions.map((a) => (
          <button
            key={a}
            onClick={() => toggleAction(a)}
            className={`px-2 py-0.5 rounded border ${actions.includes(a) ? 'bg-slate-900 text-white border-slate-900' : 'bg-white text-slate-600 border-slate-300'}`}
          >
            {a}
          </button>
        ))}
      </div>
      <button
        onClick={() => void onSave({ ...config, tone, allowed_actions: actions })}
        className="px-3 py-1 rounded bg-emerald-600 text-white font-medium hover:bg-emerald-500"
      >
        Save Brand Policy
      </button>
    </div>
  )
}
