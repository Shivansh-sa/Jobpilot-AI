import { Check, FileText, LoaderCircle, X } from 'lucide-react'
import { useCallback, useEffect, useState } from 'react'
import type { FormEvent } from 'react'
import { apiRequest } from '../api/client'
import { ErrorNotice, Loading } from '../components/Feedback'
import type { Application } from '../types'

interface ListResponse<T> { total: number; items: T[] }
const visibleStatuses = new Set(['Shortlisted', 'Pending Approval', 'Applied', 'Interview', 'Rejected', 'Selected'])
const postStatusOptions: Record<string, string[]> = {
  Applied: ['Application Failed', 'Interview', 'Rejected', 'Selected', 'Withdrawn'],
  'HR Contacted': ['Application Failed', 'Interview', 'Rejected', 'Selected', 'Withdrawn'],
  Interview: ['Rejected', 'Selected', 'Withdrawn'],
}

export default function ApprovalsPage() {
  const [items, setItems] = useState<Application[]>([])
  const [selected, setSelected] = useState<Application | null>(null)
  const [loading, setLoading] = useState(true)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [confirmation, setConfirmation] = useState('')
  const [notes, setNotes] = useState('')
  const [followUpDate, setFollowUpDate] = useState('')

  const load = useCallback(async () => {
    setLoading(true)
    setError('')
    try {
      const data = await apiRequest<ListResponse<Application>>('/applications')
      setItems(data.items.filter((item) => visibleStatuses.has(item.status)))
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : 'Could not load applications.')
    } finally {
      setLoading(false)
    }
  }, [])
  useEffect(() => { void load() }, [load])

  async function prepare(application: Application) {
    setBusy(true); setError('')
    try {
      const updated = await apiRequest<Application>(`/applications/${application.id}/prepare`, { method: 'POST' })
      setSelected(updated); setNotice('Resume and cover letter prepared. Review carefully before applying.')
      await load()
    } catch (reason) { setError(reason instanceof Error ? reason.message : 'Could not prepare application.') }
    finally { setBusy(false) }
  }

  async function approve(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (!selected) return
    setBusy(true); setError('')
    try {
      const updated = await apiRequest<Application>(`/applications/${selected.id}/approve`, { method: 'POST', body: JSON.stringify({ confirmation_reference: confirmation }) })
      setSelected(updated); setConfirmation(''); setNotice('Application marked as applied.'); await load()
    } catch (reason) { setError(reason instanceof Error ? reason.message : 'Could not approve application.') }
    finally { setBusy(false) }
  }

  async function updateProgress(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (!selected) return
    const payload: { status?: string; notes?: string; follow_up_date?: string | null } = {}
    if (selected.status !== 'Shortlisted' && selected.status !== 'Pending Approval') {
      const form = new FormData(event.currentTarget)
      const status = String(form.get('status') ?? '')
      if (status) payload.status = status
    }
    payload.notes = notes
    payload.follow_up_date = followUpDate || null
    setBusy(true); setError('')
    try {
      const updated = await apiRequest<Application>(`/applications/${selected.id}/status`, { method: 'PATCH', body: JSON.stringify(payload) })
      setSelected(updated); setNotice('Application tracking updated.'); await load()
    } catch (reason) { setError(reason instanceof Error ? reason.message : 'Could not update application.') }
    finally { setBusy(false) }
  }

  function showDetails(application: Application) {
    setSelected(application); setConfirmation(''); setNotes(application.notes ?? ''); setFollowUpDate(application.follow_up_date ?? '')
  }

  return (
    <div className="page-wrap py-9 sm:py-12">
      <div className="flex flex-wrap items-end justify-between gap-5"><div><p className="eyebrow">Private workspace / human gate</p><h1 className="page-title mt-2">Approval queue</h1><p className="mt-2 text-sm text-slate-400">Review every tailored document and explicitly confirm before marking an application as submitted.</p></div><span className="rounded-full border border-amber-300/15 bg-amber-300/[0.05] px-3 py-2 text-[10px] font-medium uppercase tracking-wider text-amber-200">Manual approval required</span></div>
      {notice && <p role="status" className="mt-5 rounded-lg border border-acid/15 bg-acid/[0.05] px-4 py-3 text-sm text-acid">{notice}</p>}
      {error && <div className="mt-4"><ErrorNotice message={error} onRetry={() => void load()} /></div>}
      {loading ? <Loading label="Loading approval queue" /> : items.length === 0 ? <div className="empty-state mt-7"><FileText size={26} className="text-slate-600" /><p className="mt-3 text-sm text-slate-300">No applications in the review funnel yet.</p></div> : (
        <div className="mt-6 overflow-hidden rounded-xl border border-white/[0.08]">
          <div className="hidden grid-cols-[1.5fr_1fr_.7fr_.8fr] gap-4 bg-white/[0.025] px-5 py-3 text-[10px] font-semibold uppercase tracking-[.16em] text-slate-600 md:grid"><span>Role</span><span>Company</span><span>Match</span><span>Status</span></div>
          {items.map((application) => <button key={application.id} onClick={() => showDetails(application)} className="grid w-full grid-cols-1 gap-2 border-t border-white/[0.06] px-5 py-4 text-left transition hover:bg-white/[0.025] md:grid-cols-[1.5fr_1fr_.7fr_.8fr] md:items-center md:gap-4"><span className="font-medium text-white">{application.job_title}</span><span className="text-sm text-slate-400">{application.company_name}</span><span className="text-sm text-slate-300">{application.match_score}/100</span><span><span className={`status-tag status-${application.status.toLowerCase().replace(/ /g, '-')}`}>{application.status}</span></span></button>)}
        </div>
      )}

      {selected && <div className="fixed inset-0 z-40 flex justify-end bg-black/60 backdrop-blur-sm" onMouseDown={(event) => { if (event.target === event.currentTarget) setSelected(null) }}>
        <section aria-label="Application review" className="h-full w-full max-w-[620px] overflow-y-auto border-l border-white/10 bg-[#0d141c] p-5 shadow-2xl sm:p-8">
          <div className="flex items-start justify-between gap-4"><div><p className="eyebrow">Application review</p><h2 className="mt-2 text-xl font-semibold text-white">{selected.job_title}</h2><p className="mt-1 text-sm text-slate-400">{selected.company_name} · {selected.match_score}/100 match</p></div><button aria-label="Close review" onClick={() => setSelected(null)} className="rounded-lg p-2 text-slate-500 hover:bg-white/5 hover:text-white"><X size={18} /></button></div>
          {error && <div className="mt-5"><ErrorNotice message={error} /></div>}
          <div className="mt-6 flex items-center justify-between rounded-xl border border-white/[0.08] bg-white/[0.025] px-4 py-3"><span className="text-xs text-slate-400">Current status</span><span className={`status-tag status-${selected.status.toLowerCase().replace(/ /g, '-')}`}>{selected.status}</span></div>
          {selected.status === 'Shortlisted' && <button disabled={busy} onClick={() => void prepare(selected)} className="button-primary mt-5 w-full justify-center disabled:opacity-50">{busy ? <LoaderCircle size={15} className="animate-spin" /> : <FileText size={15} />} Prepare resume &amp; cover letter</button>}
          {selected.status === 'Pending Approval' && <>
            <div className="mt-6 rounded-xl border border-white/[0.08] bg-white/[0.025] p-4"><div className="flex items-center gap-2 text-xs font-medium text-slate-300"><FileText size={15} className="text-acid" /> Tailored resume PDF</div><p className="mt-2 break-all text-xs leading-5 text-slate-500">{selected.resume_version_path || 'No resume file path returned.'}</p><p className="mt-2 text-[10px] text-slate-600">The API returns a server-side file path; it does not expose a browser preview or download endpoint.</p></div>
            <div className="mt-4 rounded-xl border border-white/[0.08] bg-white/[0.025] p-4"><h3 className="text-xs font-medium text-slate-300">Generated cover letter</h3><p className="mt-3 whitespace-pre-wrap text-sm leading-6 text-slate-400">{selected.cover_letter_text || 'No cover letter available.'}</p></div>
            <form onSubmit={(event) => void approve(event)} className="mt-5 rounded-xl border border-amber-300/15 bg-amber-300/[0.035] p-4"><p className="text-xs font-medium text-amber-100">Confirm submission outside JobPilot</p><p className="mt-1 text-[11px] leading-5 text-slate-500">Only mark this as applied after you have submitted the application yourself.</p><label className="field-label mt-4">Confirmation reference<input required value={confirmation} onChange={(event) => setConfirmation(event.target.value)} className="field-input" placeholder="Application portal reference or confirmation ID" /></label><button disabled={busy} className="button-primary mt-4 w-full justify-center !bg-amber-300 !text-[#18200b] disabled:opacity-50"><Check size={15} /> Confirm &amp; mark applied</button></form>
          </>}
          {!['Shortlisted', 'Pending Approval'].includes(selected.status) && <form onSubmit={(event) => void updateProgress(event)} className="mt-6 space-y-4 rounded-xl border border-white/[0.08] bg-white/[0.025] p-4"><h3 className="text-sm font-medium text-white">Update tracking</h3><label className="field-label">Next status<select name="status" className="field-input"><option value="">Keep {selected.status}</option>{(postStatusOptions[selected.status] ?? []).map((status) => <option key={status} value={status}>{status}</option>)}</select></label><label className="field-label">Notes<textarea rows={3} value={notes} onChange={(event) => setNotes(event.target.value)} className="field-input resize-y" /></label><label className="field-label">Follow-up date<input type="date" value={followUpDate} onChange={(event) => setFollowUpDate(event.target.value)} className="field-input" /></label><button disabled={busy} className="button-secondary w-full justify-center disabled:opacity-50">{busy ? 'Saving…' : 'Save tracking update'}</button></form>}
        </section>
      </div>}
    </div>
  )
}
