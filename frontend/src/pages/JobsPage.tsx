import { ArrowUpRight, Building2, CircleCheck, CircleX, Filter, LoaderCircle, MapPin, RefreshCw, Search, Sparkles } from 'lucide-react'
import { useCallback, useEffect, useMemo, useState } from 'react'
import { apiRequest } from '../api/client'
import { ErrorNotice, Loading } from '../components/Feedback'
import type { Application, Job } from '../types'

interface ListResponse<T> { total: number; items: T[] }

function tierClass(tier: Job['match_tier']) {
  return tier ? `tier-${tier.toLowerCase()}` : 'tier-unknown'
}

export default function JobsPage() {
  const [jobs, setJobs] = useState<Job[]>([])
  const [applications, setApplications] = useState<Application[]>([])
  const [total, setTotal] = useState(0)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState('')
  const [notice, setNotice] = useState('')
  const [search, setSearch] = useState('')
  const [remoteOnly, setRemoteOnly] = useState(false)

  const loadData = useCallback(async () => {
    setLoading(true)
    setError('')
    try {
      const [jobData, applicationData] = await Promise.all([
        apiRequest<ListResponse<Job>>('/jobs?limit=100'),
        apiRequest<ListResponse<Application>>('/applications'),
      ])
      setJobs(jobData.items)
      setTotal(jobData.total)
      setApplications(applicationData.items)
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : 'Could not load jobs.')
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => { void loadData() }, [loadData])

  const appByJob = useMemo(() => new Map(applications.map((application) => [application.job_id, application])), [applications])
  const filteredJobs = jobs.filter((job) => {
    const query = search.trim().toLowerCase()
    return (!query || `${job.job_title} ${job.company_name} ${job.source}`.toLowerCase().includes(query)) && (!remoteOnly || job.is_remote)
  })

  async function runAction(action: 'discover' | 'analyze') {
    setBusy(action)
    setNotice('')
    setError('')
    try {
      const result = await apiRequest<{ discovered_count?: number; analyzed_count?: number; shortlisted_count?: number }>(`/jobs/${action}`, { method: 'POST' })
      setNotice(action === 'discover'
        ? `Discovery finished${result.discovered_count != null ? ` — ${result.discovered_count} new jobs` : ''}.`
        : `Analysis finished — ${result.analyzed_count ?? 0} analyzed, ${result.shortlisted_count ?? 0} shortlisted.`)
      await loadData()
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : `Could not ${action} jobs.`)
    } finally {
      setBusy('')
    }
  }

  async function prepare(application: Application) {
    setBusy(application.id)
    setError('')
    try {
      await apiRequest(`/applications/${application.id}/prepare`, { method: 'POST' })
      setNotice(`${application.job_title} at ${application.company_name} is ready for approval.`)
      await loadData()
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : 'Could not prepare application.')
    } finally {
      setBusy('')
    }
  }

  return (
    <div className="page-wrap py-9 sm:py-12">
      <div className="flex flex-wrap items-end justify-between gap-5">
        <div><p className="eyebrow">Private workspace / pipeline</p><h1 className="page-title mt-2">Jobs &amp; matching</h1><p className="mt-2 text-sm text-slate-400">Discover roles, evaluate eligibility, and prepare shortlisted applications.</p></div>
        <div className="flex flex-wrap gap-2">
          <button disabled={Boolean(busy)} onClick={() => void runAction('discover')} className="button-secondary disabled:opacity-50"><RefreshCw size={15} className={busy === 'discover' ? 'animate-spin' : ''} /> Run discovery</button>
          <button disabled={Boolean(busy)} onClick={() => void runAction('analyze')} className="button-primary disabled:opacity-50"><Sparkles size={15} /> Analyze pending</button>
        </div>
      </div>
      <div className="mt-8 flex flex-wrap items-center justify-between gap-4 border-y border-white/[0.07] py-4">
        <div className="flex flex-wrap items-center gap-3">
          <label className="search-field"><Search size={15} /><input placeholder="Search role, company, source…" value={search} onChange={(event) => setSearch(event.target.value)} /></label>
          <label className="inline-flex cursor-pointer items-center gap-2 text-xs text-slate-400"><input type="checkbox" checked={remoteOnly} onChange={(event) => setRemoteOnly(event.target.checked)} className="accent-lime-300" /><Filter size={14} /> Remote only</label>
        </div>
        <span className="text-xs text-slate-500">{total.toLocaleString()} roles total <span className="mx-1.5 text-slate-700">·</span>{filteredJobs.length} shown</span>
      </div>
      {notice && <p role="status" className="mt-4 rounded-lg border border-acid/15 bg-acid/[0.05] px-4 py-3 text-sm text-acid">{notice}</p>}
      {error && <div className="mt-4"><ErrorNotice message={error} onRetry={() => void loadData()} /></div>}
      {loading ? <Loading label="Loading job feed" /> : filteredJobs.length === 0 ? (
        <div className="empty-state mt-7"><Building2 size={26} className="text-slate-600" /><p className="mt-3 text-sm font-medium text-slate-300">No jobs match these filters.</p><p className="mt-1 text-xs text-slate-500">Try another search or run discovery to find roles.</p></div>
      ) : (
        <div className="mt-5 grid gap-3">
          {filteredJobs.map((job) => {
            const application = appByJob.get(job.id)
            const canPrepare = application?.status === 'Shortlisted'
            return <article key={job.id} className="job-card">
              <div className="flex flex-wrap items-start justify-between gap-4">
                <div className="flex min-w-0 gap-4">
                  <div className="company-avatar"><Building2 size={18} /></div>
                  <div className="min-w-0"><div className="flex flex-wrap items-center gap-2"><h2 className="truncate text-base font-semibold text-white">{job.job_title}</h2><span className={`tier-pill ${tierClass(job.match_tier)}`}>{job.match_tier ?? 'Not analyzed'}</span></div><p className="mt-1 text-sm text-slate-400">{job.company_name}</p><div className="mt-3 flex flex-wrap gap-x-4 gap-y-2 text-[11px] text-slate-500"><span className="inline-flex items-center gap-1.5"><MapPin size={13} />{job.location_raw || 'Location not listed'}</span><span className="rounded-md border border-white/[0.08] px-2 py-0.5">{job.source}</span>{job.is_remote && <span className="rounded-md border border-blue-300/15 bg-blue-300/[0.05] px-2 py-0.5 text-blue-200">Remote</span>}</div></div>
                </div>
                <div className="ml-auto flex items-center gap-4">
                  <div className="text-right"><p className="text-2xl font-semibold tracking-tight text-white">{job.match_score == null ? '—' : `${job.match_score}`}</p><p className="text-[10px] uppercase tracking-wider text-slate-600">match / 100</p></div>
                  <a href={job.job_url} target="_blank" rel="noreferrer" aria-label={`Open ${job.job_title} listing`} className="rounded-lg border border-white/[0.08] p-2 text-slate-400 transition hover:border-white/20 hover:text-white"><ArrowUpRight size={16} /></a>
                </div>
              </div>
              <div className="mt-4 flex flex-wrap items-center justify-between gap-3 border-t border-white/[0.06] pt-3">
                <div className="flex items-center gap-2 text-xs">
                  {job.is_eligible === true ? <CircleCheck size={14} className="text-acid" /> : job.is_eligible === false ? <CircleX size={14} className="text-red-300" /> : <LoaderCircle size={14} className="text-slate-600" />}
                  <span className={job.is_eligible === false ? 'text-red-200' : job.is_eligible ? 'text-acid' : 'text-slate-500'}>{job.is_eligible === true ? 'Eligibility passed' : job.is_eligible === false ? 'Not eligible' : 'Awaiting analysis'}</span>
                  {application && <span className="ml-1 text-[11px] text-slate-600">Application: {application.status}</span>}
                </div>
                {canPrepare ? <button disabled={Boolean(busy)} onClick={() => void prepare(application)} className="button-primary !px-3 !py-2 text-xs disabled:opacity-50">{busy === application.id ? 'Preparing…' : 'Prepare application'} <ArrowUpRight size={14} /></button> : application?.status === 'Pending Approval' ? <span className="text-xs text-amber-200">Prepared · awaiting approval</span> : application ? <span className="text-xs text-slate-500">{application.status}</span> : null}
              </div>
              {(job.matched_skills.length > 0 || job.missing_skills.length > 0 || job.score_explanation || job.ineligibility_reasons.length > 0) && <div className="mt-4 grid gap-3 border-t border-white/[0.06] pt-4 sm:grid-cols-2">
                {job.matched_skills.length > 0 && <div><p className="text-[10px] font-semibold uppercase tracking-wider text-emerald-200/70">Matched skills</p><div className="mt-2 flex flex-wrap gap-1.5">{job.matched_skills.map((skill) => <span key={skill} className="skill-tag">{skill}</span>)}</div></div>}
                {job.missing_skills.length > 0 && <div><p className="text-[10px] font-semibold uppercase tracking-wider text-amber-200/70">Skills to develop</p><div className="mt-2 flex flex-wrap gap-1.5">{job.missing_skills.map((skill) => <span key={skill} className="rounded-md border border-amber-200/10 bg-amber-200/[0.03] px-2 py-1 text-[10px] text-slate-400">{skill}</span>)}</div></div>}
                {(job.score_explanation || job.ineligibility_reasons.length > 0) && <div className="sm:col-span-2"><p className="text-[10px] font-semibold uppercase tracking-wider text-slate-500">{job.ineligibility_reasons.length ? 'Eligibility reasoning' : 'Match reasoning'}</p><p className="mt-1 text-xs leading-5 text-slate-400">{[...job.ineligibility_reasons, ...(job.score_explanation ? [job.score_explanation] : [])].join(' ')}</p></div>}
              </div>}
            </article>
          })}
        </div>
      )}
    </div>
  )
}
