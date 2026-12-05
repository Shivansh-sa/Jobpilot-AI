import { Check, Copy, Download, ExternalLink, FileText, LoaderCircle, X } from 'lucide-react'
import { useCallback, useEffect, useState } from 'react'
import type { FormEvent } from 'react'
import { apiRequest, downloadFile } from '../api/client'
import { ErrorNotice, Loading } from '../components/Feedback'
import type { Application, BrowserApplyBatchResponse, BrowserApplyResponse, ColdMailBatchResponse, DailyLogResponse } from '../types'

interface ListResponse<T> { total: number; items: T[] }
const visibleStatuses = new Set(['Shortlisted', 'Pending Approval', 'Applied', 'Interview', 'Rejected', 'Selected'])
const postStatusOptions: Record<string, string[]> = {
  Applied: ['Application Failed', 'Interview', 'Rejected', 'Selected', 'Withdrawn'],
  'HR Contacted': ['Application Failed', 'Interview', 'Rejected', 'Selected', 'Withdrawn'],
  Interview: ['Rejected', 'Selected', 'Withdrawn'],
}
const channelLabel = (channel: string) => channel === 'auto_email' ? 'Auto Email' : channel === 'browser_agent' ? 'Browser Agent' : channel === 'cold_email' ? 'Cold Email' : 'Portal'

function ChromeDebuggingHint() {
  return (
    <details className="mt-3 rounded-lg border border-white/[0.08] bg-white/[0.02] px-3 py-2 text-xs text-slate-400">
      <summary className="cursor-pointer font-medium text-slate-300">Use your logged-in Chrome session</summary>
      <p className="mt-2 leading-5">Launch this dedicated Chrome profile with remote debugging, then sign in to the job boards in that window:</p>
      <code className="mt-2 block overflow-x-auto rounded bg-black/20 p-2 text-[11px] text-acid">chrome.exe --remote-debugging-port=9222 --user-data-dir="C:\chrome-jobpilot"</code>
    </details>
  )
}

export default function ApprovalsPage() {
  const [items, setItems] = useState<Application[]>([])
  const [dailyLog, setDailyLog] = useState<DailyLogResponse | null>(null)
  const [selected, setSelected] = useState<Application | null>(null)
  const [loading, setLoading] = useState(true)
  const [dailyLoading, setDailyLoading] = useState(true)
  const [busy, setBusy] = useState(false)
  const [agentBusy, setAgentBusy] = useState(false)
  const [batchBusy, setBatchBusy] = useState(false)
  const [coldMailBusy, setColdMailBusy] = useState(false)
  const [reportBusy, setReportBusy] = useState(false)
  const [browserPausedApplicationId, setBrowserPausedApplicationId] = useState('')
  const [error, setError] = useState('')
  const [dailyError, setDailyError] = useState('')
  const [notice, setNotice] = useState('')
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
  const loadDailyLog = useCallback(async () => {
    setDailyLoading(true)
    setDailyError('')
    try {
      setDailyLog(await apiRequest<DailyLogResponse>('/applications/daily-log'))
    } catch (reason) {
      setDailyError(reason instanceof Error ? reason.message : 'Could not load today’s application log.')
    } finally {
      setDailyLoading(false)
    }
  }, [])
  useEffect(() => { void load(); void loadDailyLog() }, [load, loadDailyLog])

  async function prepare(application: Application) {
    setBusy(true); setError('')
    try {
      const updated = await apiRequest<Application>(`/applications/${application.id}/prepare`, { method: 'POST' })
      setSelected(updated); setNotice('Resume and cover letter prepared. Review carefully before applying.')
      await load()
    } catch (reason) { setError(reason instanceof Error ? reason.message : 'Could not prepare application.') }
    finally { setBusy(false) }
  }

  async function approve() {
    if (!selected) return
    setBusy(true); setError('')
    try {
      const updated = await apiRequest<Application>(`/applications/${selected.id}/approve`, { method: 'POST', body: JSON.stringify({}) })
      setSelected(updated); setNotice('Application email dispatched and recorded.'); await Promise.all([load(), loadDailyLog()])
    } catch (reason) { setError(reason instanceof Error ? reason.message : 'Could not send application email.') }
    finally { setBusy(false) }
  }

  async function markApplied() {
    if (!selected) return
    if (selected.id !== browserPausedApplicationId && selected.apply_url) {
      window.open(selected.apply_url, '_blank', 'noopener,noreferrer')
    }
    setBusy(true); setError('')
    try {
      const updated = await apiRequest<Application>(`/applications/${selected.id}/mark-applied`, { method: 'POST', body: JSON.stringify({}) })
      setSelected(updated); setBrowserPausedApplicationId(''); setNotice('Portal application marked as applied.'); await Promise.all([load(), loadDailyLog()])
    } catch (reason) { setError(reason instanceof Error ? reason.message : 'Could not mark application as applied.') }
    finally { setBusy(false) }
  }

  async function autoApply(application: Application) {
    setAgentBusy(true); setError('')
    try {
      const result = await apiRequest<BrowserApplyResponse>(`/applications/${application.id}/auto-apply-browser`, { method: 'POST' })
      setSelected(result.application)
      if (result.status === 'submitted') {
        setBrowserPausedApplicationId('')
        setNotice('Submitted by Browser Agent and added to Applied Jobs Today.')
        await Promise.all([load(), loadDailyLog()])
      } else {
        setBrowserPausedApplicationId(result.application.id)
        const screenshot = result.screenshot_path ? ` Screenshot: ${result.screenshot_path}` : ''
        setNotice(`Paused for CAPTCHA / Manual Step. ${result.reason ?? 'Complete the application manually.'} Complete it in the browser window on the machine running JobPilot, then mark applied only after successful submission.${screenshot}`)
        await load()
      }
    } catch (reason) { setError(reason instanceof Error ? reason.message : 'Browser Agent could not apply to this job.') }
    finally { setAgentBusy(false) }
  }

  async function autoApplyBatch() {
    setBatchBusy(true); setError('')
    try {
      const result = await apiRequest<BrowserApplyBatchResponse>('/applications/auto-apply-batch', { method: 'POST' })
      const submitted = result.items.filter((item) => item.status === 'submitted').length
      const paused = result.items.find((item) => item.status === 'needs_human_input')
      const failed = result.items.find((item) => item.status === 'error')
      if (paused) {
        setSelected(paused.application)
        setNotes(paused.application.notes ?? '')
        setFollowUpDate(paused.application.follow_up_date ?? '')
        setBrowserPausedApplicationId(paused.application.id)
        setNotice(`Paused for CAPTCHA / Manual Step at ${paused.application.company_name}: ${paused.reason ?? 'Complete the application manually in the opened browser window.'}`)
      } else if (failed && !submitted) {
        setNotice(`Browser Agent stopped at ${failed.application.company_name}: ${failed.reason ?? 'Application could not be completed.'}`)
      } else {
        setNotice(`Browser Agent submitted ${submitted} application${submitted === 1 ? '' : 's'}; ${submitted ? 'they are' : 'no applications were'} added to Applied Jobs Today.${failed ? ` Stopped at ${failed.application.company_name}: ${failed.reason ?? 'manual follow-up required.'}` : ''}`)
      }
      await Promise.all([load(), loadDailyLog()])
    } catch (reason) { setError(reason instanceof Error ? reason.message : 'Browser Agent batch could not run.') }
    finally { setBatchBusy(false) }
  }

  async function sendColdMailBatch() {
    setColdMailBusy(true); setError('')
    try {
      const result = await apiRequest<ColdMailBatchResponse>('/applications/cold-mail-batch?limit=5', { method: 'POST' })
      setNotice(`Cold email sent to ${result.sent} recruiter${result.sent === 1 ? '' : 's'}; ${result.skipped} application${result.skipped === 1 ? '' : 's'} skipped.`)
      await Promise.all([load(), loadDailyLog()])
    } catch (reason) { setError(reason instanceof Error ? reason.message : 'Could not send the cold-email batch.') }
    finally { setColdMailBusy(false) }
  }

  async function emailTodayReport() {
    setReportBusy(true); setDailyError('')
    try {
      const result = await apiRequest<{ status: string; recipient: string; date: string; count: number }>('/applications/daily-log/send-email', { method: 'POST' })
      setNotice(`Today's report emailed to ${result.recipient} (${result.count} application${result.count === 1 ? '' : 's'}).`)
    } catch (reason) { setDailyError(reason instanceof Error ? reason.message : 'Could not email today’s report.') }
    finally { setReportBusy(false) }
  }

  async function downloadAppliedJobsCsv() {
    setDailyError('')
    try {
      await downloadFile('/applications/daily-log/export.csv', 'jobpilot-applied-jobs.csv')
    } catch (reason) { setDailyError(reason instanceof Error ? reason.message : 'Could not download the applied jobs CSV.') }
  }

  async function downloadResume() {
    if (!selected) return
    const filename = `${selected.company_name}_${selected.job_title}_resume.pdf`.replace(/[^A-Za-z0-9._-]+/g, '_')
    setBusy(true); setError('')
    try {
      await downloadFile(`/applications/${selected.id}/resume`, filename)
    } catch (reason) { setError(reason instanceof Error ? reason.message : 'Could not download resume PDF.') }
    finally { setBusy(false) }
  }

  async function copyTodayReport() {
    if (!dailyLog) return
    const today = dailyLog.groups.find((group) => group.date === dailyLog.today)
    const dateLabel = new Intl.DateTimeFormat(undefined, { dateStyle: 'full' }).format(new Date(`${dailyLog.today}T00:00:00`))
    const rows = today?.items ?? []
    const report = [
      `Applied Jobs Today — ${dateLabel}`,
      `Total: ${today?.count ?? 0}`,
      '',
      'Company | Role | Match Score | HR Email | Apply Link | Channel | Time',
      ...rows.map((item) => `${item.company} | ${item.job_title} | ${item.match_score}/100 | ${item.hr_email ?? ''} | ${item.apply_url ?? ''} | ${channelLabel(item.channel)} | ${new Intl.DateTimeFormat(undefined, { hour: 'numeric', minute: '2-digit', timeZone: dailyLog.timezone }).format(new Date(item.applied_at))}`),
    ].join('\n')
    try {
      await navigator.clipboard.writeText(report)
      setNotice("Today's application report copied.")
    } catch {
      setDailyError('Could not copy the report. Clipboard access may be unavailable in this browser.')
    }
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
    setSelected(application); setNotes(application.notes ?? ''); setFollowUpDate(application.follow_up_date ?? '')
  }

  const browserPaused = selected?.id === browserPausedApplicationId
  const todayGroup = dailyLog?.groups.find((group) => group.date === dailyLog.today)
  const todayLabel = dailyLog
    ? new Intl.DateTimeFormat(undefined, { dateStyle: 'full' }).format(new Date(`${dailyLog.today}T00:00:00`))
    : ''

  return (
    <div className="page-wrap py-9 sm:py-12">
      <div className="flex flex-wrap items-end justify-between gap-5"><div><p className="eyebrow">Private workspace / human review</p><h1 className="page-title mt-2">Approval queue</h1><p className="mt-2 text-sm text-slate-400">Review tailored documents, submit manually, or let the Browser Agent apply. CAPTCHA and login steps pause for you.</p></div><div className="flex flex-wrap items-center gap-3"><span className="rounded-full border border-amber-300/15 bg-amber-300/[0.05] px-3 py-2 text-[10px] font-medium uppercase tracking-wider text-amber-200">Human review available</span><button type="button" disabled={batchBusy || agentBusy || coldMailBusy} onClick={() => void autoApplyBatch()} className="button-primary disabled:opacity-50">{batchBusy ? <LoaderCircle size={15} className="animate-spin" /> : <Check size={15} />} {batchBusy ? 'Agent filling forms...' : 'Run Auto-Apply on Shortlisted (Max 3)'}</button><button type="button" disabled={coldMailBusy || batchBusy || agentBusy} onClick={() => void sendColdMailBatch()} className="button-secondary disabled:opacity-50">{coldMailBusy ? <LoaderCircle size={15} className="animate-spin" /> : <ExternalLink size={15} />} {coldMailBusy ? 'Finding HR emails & sending...' : 'Find HR Emails & Send Cold Mail (Batch)'}</button></div></div>
      {notice && <p role="status" className="mt-5 break-all rounded-lg border border-acid/15 bg-acid/[0.05] px-4 py-3 text-sm text-acid">{notice}</p>}
      {error && <div className="mt-4"><ErrorNotice message={error} onRetry={() => void load()} /></div>}
      <section aria-labelledby="applied-today-heading" className="panel-card mt-7 p-5 sm:p-7">
        <div className="flex flex-wrap items-start justify-between gap-4">
          <div><p className="panel-kicker">Daily application activity</p><h2 id="applied-today-heading" className="mt-1 text-lg font-semibold text-white">Applied Jobs Today</h2><p className="mt-1 text-xs text-slate-500">{todayLabel || 'Loading today’s date'}</p></div>
          <div className="flex flex-wrap items-center gap-3"><span className="rounded-lg border border-acid/15 bg-acid/[0.05] px-3 py-2 text-sm font-semibold text-acid">{dailyLoading ? '…' : todayGroup?.count ?? 0} applied</span><button type="button" disabled={dailyLoading || !dailyLog || reportBusy} onClick={() => void emailTodayReport()} className="button-secondary !px-3 !py-2 disabled:opacity-50">{reportBusy ? <LoaderCircle size={14} className="animate-spin" /> : <ExternalLink size={14} />} Email Today’s Report to Me</button><button type="button" disabled={dailyLoading || !dailyLog} onClick={() => void downloadAppliedJobsCsv()} className="button-secondary !px-3 !py-2 disabled:opacity-50"><Download size={14} /> Download Sheet (CSV)</button><button type="button" disabled={dailyLoading || !dailyLog} onClick={() => void copyTodayReport()} className="button-secondary !px-3 !py-2 disabled:opacity-50"><Copy size={14} /> Copy Today’s Report</button></div>
        </div>
        {dailyError && <p role="alert" className="mt-4 text-xs text-red-300">{dailyError}</p>}
        {dailyLoading ? <p className="mt-5 text-sm text-slate-500">Loading today’s applications…</p> : (todayGroup?.items.length ?? 0) === 0 ? <p className="mt-5 text-sm text-slate-500">No applications recorded today.</p> : (
          <div className="mt-5 overflow-x-auto">
            <table className="w-full min-w-[960px] text-left text-xs">
              <thead className="text-[10px] uppercase tracking-wider text-slate-500"><tr><th className="pb-3 pr-4 font-medium">Company</th><th className="pb-3 pr-4 font-medium">Role</th><th className="pb-3 pr-4 font-medium">Match Score</th><th className="pb-3 pr-4 font-medium">Channel</th><th className="pb-3 pr-4 font-medium">HR Email</th><th className="pb-3 pr-4 font-medium">Apply Link</th><th className="pb-3 font-medium">Time</th></tr></thead>
              <tbody>{todayGroup?.items.map((item) => <tr key={item.id} className="border-t border-white/[0.06] text-slate-300"><td className="py-3 pr-4 font-medium text-white">{item.company}</td><td className="py-3 pr-4">{item.job_title}</td><td className="py-3 pr-4">{item.match_score}/100</td><td className="py-3 pr-4">{channelLabel(item.channel)}</td><td className="py-3 pr-4">{item.hr_email || '—'}</td><td className="py-3 pr-4">{item.apply_url ? <a href={item.apply_url} target="_blank" rel="noreferrer" className="text-acid underline decoration-acid/40 underline-offset-2">Open</a> : '—'}</td><td className="py-3">{new Intl.DateTimeFormat(undefined, { hour: 'numeric', minute: '2-digit', timeZone: dailyLog?.timezone }).format(new Date(item.applied_at))}</td></tr>)}</tbody>
            </table>
          </div>
        )}
      </section>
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
          {selected.status === 'Shortlisted' && <><button disabled={busy || agentBusy} onClick={() => void prepare(selected)} className="button-secondary mt-5 w-full justify-center disabled:opacity-50">{busy ? <LoaderCircle size={15} className="animate-spin" /> : <FileText size={15} />} Prepare resume &amp; cover letter</button><button type="button" disabled={busy || agentBusy || batchBusy} onClick={() => void autoApply(selected)} className="button-primary mt-3 w-full justify-center disabled:opacity-50">{agentBusy ? <LoaderCircle size={15} className="animate-spin" /> : <ExternalLink size={15} />} {agentBusy ? 'Agent filling form...' : 'Auto-Apply via Browser Agent'}</button><ChromeDebuggingHint /></>}
          {selected.status === 'Pending Approval' && <>
            <div className="mt-6 rounded-xl border border-white/[0.08] bg-white/[0.025] p-4"><div className="flex items-center gap-2 text-xs font-medium text-slate-300"><FileText size={15} className="text-acid" /> Tailored resume PDF</div><button type="button" disabled={busy || !selected.resume_version_path} onClick={() => void downloadResume()} className="button-secondary mt-3 disabled:opacity-50"><Download size={14} /> Download Resume PDF</button></div>
            <div className="mt-4 rounded-xl border border-white/[0.08] bg-white/[0.025] p-4"><h3 className="text-xs font-medium text-slate-300">Generated cover letter</h3><p className="mt-3 whitespace-pre-wrap text-sm leading-6 text-slate-400">{selected.cover_letter_text || 'No cover letter available.'}</p></div>
            <div className="mt-5 grid gap-3 sm:grid-cols-2"><button type="button" disabled={busy || agentBusy || batchBusy} onClick={() => void approve()} className="button-primary justify-center disabled:opacity-50">{busy ? <LoaderCircle size={15} className="animate-spin" /> : <Check size={15} />} Approve &amp; Auto-Send</button><button type="button" disabled={busy || agentBusy || batchBusy} onClick={() => void markApplied()} className="button-secondary justify-center disabled:opacity-50">{browserPaused ? <Check size={15} /> : <ExternalLink size={15} />} {browserPaused ? 'I submitted manually — Mark Applied' : 'Open Portal & Mark Applied'}</button></div>
            <button type="button" disabled={busy || agentBusy || batchBusy} onClick={() => void autoApply(selected)} className="button-primary mt-3 w-full justify-center disabled:opacity-50">{agentBusy ? <LoaderCircle size={15} className="animate-spin" /> : <ExternalLink size={15} />} {agentBusy ? 'Agent filling form...' : 'Auto-Apply via Browser Agent'}</button>
            <ChromeDebuggingHint />
          </>}
          {!['Shortlisted', 'Pending Approval'].includes(selected.status) && <form onSubmit={(event) => void updateProgress(event)} className="mt-6 space-y-4 rounded-xl border border-white/[0.08] bg-white/[0.025] p-4"><h3 className="text-sm font-medium text-white">Update tracking</h3><label className="field-label">Next status<select name="status" className="field-input"><option value="">Keep {selected.status}</option>{(postStatusOptions[selected.status] ?? []).map((status) => <option key={status} value={status}>{status}</option>)}</select></label><label className="field-label">Notes<textarea rows={3} value={notes} onChange={(event) => setNotes(event.target.value)} className="field-input resize-y" /></label><label className="field-label">Follow-up date<input type="date" value={followUpDate} onChange={(event) => setFollowUpDate(event.target.value)} className="field-input" /></label><button disabled={busy} className="button-secondary w-full justify-center disabled:opacity-50">{busy ? 'Saving…' : 'Save tracking update'}</button></form>}
        </section>
      </div>}
    </div>
  )
}
