import { ArrowUpRight, Check, Mail, Send, ShieldCheck } from 'lucide-react'
import { useCallback, useEffect, useState } from 'react'
import type { FormEvent } from 'react'
import { apiRequest } from '../api/client'
import { ErrorNotice, Loading } from '../components/Feedback'
import type { Application, OutreachDraft } from '../types'

interface ListResponse<T> { total: number; items: T[] }

function quotaKey() {
  return `jobpilot-outreach-sent-${new Date().toISOString().slice(0, 10)}`
}

export default function OutreachPage() {
  const [applications, setApplications] = useState<Application[]>([])
  const [drafts, setDrafts] = useState<OutreachDraft[]>([])
  const [loading, setLoading] = useState(true)
  const [busy, setBusy] = useState('')
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [sentEstimate, setSentEstimate] = useState(() => Number(localStorage.getItem(quotaKey()) ?? 0))
  const [applicationId, setApplicationId] = useState('')
  const [hrName, setHrName] = useState('')
  const [hrRole, setHrRole] = useState('')
  const [hrEmail, setHrEmail] = useState('')
  const [verification, setVerification] = useState('')

  const loadApplications = useCallback(async () => {
    setLoading(true); setError('')
    try {
      const result = await apiRequest<ListResponse<Application>>('/applications')
      const eligible = result.items.filter((application) => ['Shortlisted', 'Pending Approval', 'Applied', 'HR Contacted', 'Interview'].includes(application.status))
      setApplications(eligible)
      if (!applicationId && eligible.length) setApplicationId(eligible[0].id)
    } catch (reason) { setError(reason instanceof Error ? reason.message : 'Could not load applications.') }
    finally { setLoading(false) }
  }, [applicationId])
  useEffect(() => { void loadApplications() }, [loadApplications])

  async function createDraft(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    setBusy('draft'); setError(''); setNotice('')
    try {
      const draft = await apiRequest<OutreachDraft>('/outreach/draft', { method: 'POST', body: JSON.stringify({ application_id: applicationId, hr_name: hrName, hr_role: hrRole || null, hr_email: hrEmail, source_verification: verification }) })
      setDrafts((existing) => [draft, ...existing])
      setNotice('Draft created. It is saved in this session; the API does not provide an outreach history endpoint.')
      setHrName(''); setHrRole(''); setHrEmail(''); setVerification('')
    } catch (reason) { setError(reason instanceof Error ? reason.message : 'Could not create outreach draft.') }
    finally { setBusy('') }
  }

  async function approveAndSend(draft: OutreachDraft) {
    setBusy(draft.id); setError(''); setNotice('')
    try {
      if (draft.email_status === 'Draft') {
        const approved = await apiRequest<OutreachDraft>(`/outreach/${draft.id}/approve`, { method: 'POST' })
        setDrafts((existing) => existing.map((item) => item.id === approved.id ? approved : item))
        draft = approved
      }
      const sent = await apiRequest<OutreachDraft>(`/outreach/${draft.id}/send`, { method: 'POST' })
      setDrafts((existing) => existing.map((item) => item.id === sent.id ? sent : item))
      const updatedCount = sentEstimate + 1
      setSentEstimate(updatedCount); localStorage.setItem(quotaKey(), String(updatedCount))
      setNotice('Approved draft sent through Gmail.')
    } catch (reason) { setError(reason instanceof Error ? reason.message : 'Could not send outreach email.') }
    finally { setBusy('') }
  }

  return (
    <div className="page-wrap py-9 sm:py-12">
      <div className="flex flex-wrap items-end justify-between gap-5"><div><p className="eyebrow">Private workspace / verified contacts</p><h1 className="page-title mt-2">HR outreach</h1><p className="mt-2 text-sm text-slate-400">Draft personalized messages from verified profile and job data. Review and approve before sending.</p></div><div className="rounded-xl border border-white/[0.08] bg-white/[0.025] px-4 py-3"><p className="text-[10px] uppercase tracking-wider text-slate-500">Estimated remaining today</p><p className="mt-1 text-xl font-semibold text-white">{Math.max(0, 15 - sentEstimate)}<span className="text-xs font-normal text-slate-500"> / 15</span></p><p className="mt-1 text-[10px] text-slate-600">Local estimate · server enforces the limit</p></div></div>
      {notice && <p role="status" className="mt-5 rounded-lg border border-acid/15 bg-acid/[0.05] px-4 py-3 text-sm text-acid">{notice}</p>}
      {error && <div className="mt-4"><ErrorNotice message={error} /></div>}
      <div className="mt-7 grid gap-5 xl:grid-cols-[.9fr_1.1fr]">
        <form onSubmit={(event) => void createDraft(event)} className="panel-card h-fit p-5 sm:p-7">
          <div className="flex items-center gap-3"><span className="brand-mark !h-9 !w-9"><Mail size={17} /></span><div><h2 className="text-base font-semibold text-white">Create a verified draft</h2><p className="mt-1 text-xs text-slate-500">The email source must be publicly verifiable.</p></div></div>
          {loading ? <Loading label="Loading applications" /> : applications.length === 0 ? <p className="mt-5 text-sm text-slate-500">No applications are available for outreach.</p> : <div className="mt-6 space-y-4">
            <label className="field-label">Application<select required value={applicationId} onChange={(event) => setApplicationId(event.target.value)} className="field-input">{applications.map((application) => <option key={application.id} value={application.id}>{application.job_title} · {application.company_name}</option>)}</select></label>
            <div className="grid gap-4 sm:grid-cols-2"><label className="field-label">HR contact name<input required value={hrName} onChange={(event) => setHrName(event.target.value)} className="field-input" /></label><label className="field-label">Role / title<input value={hrRole} onChange={(event) => setHrRole(event.target.value)} className="field-input" placeholder="Recruiter, Talent Partner…" /></label></div>
            <label className="field-label">Work email<input required type="email" value={hrEmail} onChange={(event) => setHrEmail(event.target.value)} className="field-input" /></label>
            <label className="field-label">Public source verification URL<input required type="url" value={verification} onChange={(event) => setVerification(event.target.value)} className="field-input" placeholder="https://company.com/team/…" /></label>
            <div className="flex gap-2 rounded-lg border border-blue-300/10 bg-blue-300/[0.035] p-3 text-[11px] leading-5 text-slate-400"><ShieldCheck size={15} className="mt-0.5 shrink-0 text-blue-200" /><span>Use a public company page that confirms this contact’s email. Gmail API access is required to send; drafting can still be saved when credentials are not configured.</span></div>
            <button disabled={busy === 'draft' || loading || !applicationId} className="button-primary w-full justify-center disabled:opacity-50">{busy === 'draft' ? 'Generating draft…' : 'Generate email draft'} <ArrowUpRight size={15} /></button>
          </div>}
        </form>
        <div className="panel-card p-5 sm:p-7">
          <div className="flex items-center justify-between"><div><p className="panel-kicker">Session drafts</p><h2 className="mt-1 text-base font-semibold text-white">Review before sending</h2></div><span className="rounded-full border border-white/[0.08] px-2.5 py-1 text-[10px] text-slate-500">{drafts.length} created</span></div>
          {!drafts.length ? <div className="empty-state mt-5 min-h-[220px]"><Mail size={25} className="text-slate-600" /><p className="mt-3 text-sm text-slate-300">Your generated drafts will appear here.</p><p className="mt-1 text-xs text-slate-500">Draft history is not available from the current backend API.</p></div> : <div className="mt-5 space-y-3">{drafts.map((draft) => <article key={draft.id} className="rounded-xl border border-white/[0.08] bg-[#0c131a] p-4">
            <div className="flex flex-wrap items-center justify-between gap-2"><div><p className="text-sm font-medium text-white">{draft.subject || 'Outreach draft'}</p><p className="mt-1 text-[11px] text-slate-500">To: {draft.hr_name} · {draft.hr_email}</p></div><span className={`status-tag status-${draft.email_status.toLowerCase()}`}>{draft.email_status}</span></div>
            <p className="mt-4 whitespace-pre-wrap text-sm leading-6 text-slate-400">{draft.body_text}</p>
            <div className="mt-4 flex flex-wrap items-center justify-between gap-3 border-t border-white/[0.06] pt-3"><span className="text-[10px] text-slate-600">{draft.gmail_draft_id ? 'Gmail draft created' : 'Saved in JobPilot · Gmail is not configured'}</span>{['Draft', 'Approved'].includes(draft.email_status) && <button disabled={Boolean(busy)} onClick={() => void approveAndSend(draft)} className="button-primary !px-3 !py-2 text-xs disabled:opacity-50"><Send size={13} /> {busy === draft.id ? 'Sending…' : draft.email_status === 'Draft' ? 'Approve & send via Gmail' : 'Send approved draft'}</button>}{draft.email_status === 'Sent' && <span className="inline-flex items-center gap-1.5 text-xs text-acid"><Check size={14} /> Sent</span>}</div>
          </article>)}</div>}
        </div>
      </div>
    </div>
  )
}
