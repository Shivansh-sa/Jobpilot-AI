import { ArrowUpRight, Building2, CircleCheck, CircleX, Filter, LoaderCircle, MapPin, RefreshCw, Search, Sparkles } from 'lucide-react'
import { useCallback, useEffect, useMemo, useState } from 'react'
import { apiRequest } from '../api/client'
import { ErrorNotice, Loading } from '../components/Feedback'
import type { Application, Job } from '../types'

interface ListResponse<T> { total: number; items: T[] }

interface AnalysisStatus {
  pending_count: number
  analyzed_count: number
  shortlisted_count: number
  is_running: boolean
}

const REGION_OPTIONS = ['All Regions', 'Lucknow', 'India Remote', 'Worldwide Remote'] as const
const ROLE_OPTIONS = ['All Roles', 'Software Developer', 'Python / Backend', 'Full Stack', 'AI / ML'] as const
const SORT_OPTIONS = [
  { value: 'match_score', label: 'Highest Match Score' },
  { value: 'newest', label: 'Newest First' },
  { value: 'pending', label: 'Pending First' },
] as const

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
  const [fresherOnly, setFresherOnly] = useState(false)
  const [region, setRegion] = useState<string>('All Regions')
  const [roleCategory, setRoleCategory] = useState<string>('All Roles')
  const [eligibleOnly, setEligibleOnly] = useState(false)
  const [sortBy, setSortBy] = useState('match_score')
  const [analysisStatus, setAnalysisStatus] = useState<AnalysisStatus | null>(null)

  const loadData = useCallback(async (silent = false) => {
    if (!silent) setLoading(true)
    setError('')
    try {
      const params = new URLSearchParams({ limit: '100', sort_by: sortBy })
      if (region !== 'All Regions') params.set('region', region)
      if (roleCategory !== 'All Roles') params.set('role_category', roleCategory)
      if (remoteOnly) params.set('is_remote', 'true')
      if (fresherOnly) params.set('fresher_only', 'true')
      if (eligibleOnly) params.set('eligible_only', 'true')
      const [jobData, applicationData] = await Promise.all([
        apiRequest<ListResponse<Job>>(`/jobs?${params.toString()}`),
        apiRequest<ListResponse<Application>>('/applications'),
      ])
      setJobs(jobData.items)
      setTotal(jobData.total)
      setApplications(applicationData.items)
    } catch (reason) {
      if (!silent) setError(reason instanceof Error ? reason.message : 'Could not load jobs.')
    } finally {
      if (!silent) setLoading(false)
    }
  }, [eligibleOnly, fresherOnly, region, remoteOnly, roleCategory, sortBy])

  const loadStatus = useCallback(async () => {
    try {
      setAnalysisStatus(await apiRequest<AnalysisStatus>('/jobs/analysis-status'))
    } catch {
      // Status is informational; keep the current value on transient errors.
    }
  }, [])

  useEffect(() => {
    void loadData()
    void loadStatus()
  }, [loadData, loadStatus])

  const pendingCount = analysisStatus?.pending_count ?? 0
  useEffect(() => {
    if (pendingCount <= 0) return
    const timer = window.setInterval(() => {
      void loadData(true)
      void loadStatus()
    }, 5000)
    return () => window.clearInterval(timer)
  }, [pendingCount, loadData, loadStatus])

  const appByJob = useMemo(() => new Map(applications.map((application) => [application.job_id, application])), [applications])
  const filteredJobs = jobs.filter((job) => {
    const query = search.trim().toLowerCase()
    return !query || `${job.job_title} ${job.company_name} ${job.source}`.toLowerCase().includes(query)
  })

  async function runAction(action: 'discover' | 'analyze') {
    setBusy(action)
    setNotice('')
    setError('')
    try {
      const result = await apiRequest<{ inserted?: number; analyzed_count?: number; shortlisted_count?: number }>(`/jobs/${action}`, { method: 'POST' })
      setNotice(action === 'discover'
        ? `Discovery finished${result.inserted != null ? ` — ${result.inserted} new jobs` : ''}.`
        : `Analysis finished — ${result.analyzed_count ?? 0} analyzed, ${result.shortlisted_count ?? 0} shortlisted.`)
      await Promise.all([loadData(true), loadStatus()])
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
        <div className="flex flex-wrap items-center gap-2">
          {analysisStatus && <span className={`inline-flex items-center gap-1.5 rounded-full border px-3 py-1 text-[11px] ${analysisStatus.is_running ? 'border-acid/25 bg-acid/[0.06] text-acid' : 'border-white/[0.08] bg-white/[0.02] text-slate-400'}`}>{analysisStatus.is_running && <LoaderCircle size={12} className="animate-spin" />}Pending: {analysisStatus.pending_count} <span className="text-slate-600">|</span> Analyzed: {analysisStatus.analyzed_count}</span>}
          <button disabled={Boolean(busy)} onClick={() => void runAction('discover')} className="button-secondary disabled:opacity-50"><RefreshCw size={15} className={busy === 'discover' ? 'animate-spin' : ''} /> Run discovery</button>
          <button disabled={Boolean(busy)} onClick={() => void runAction('analyze')} className="button-primary disabled:opacity-50">{busy === 'analyze' ? <><LoaderCircle size={15} className="animate-spin" /> Analyzing jobs…</> : <><Sparkles size={15} /> Analyze pending</>}</button>
        </div>
      </div>
      <div className="mt-8 border-y border-white/[0.07] py-4">
        <div className="flex flex-wrap items-center gap-3">
          <label className="search-field"><Search size={15} /><input placeholder="Search role, company, source…" value={search} onChange={(event) => setSearch(event.target.value)} /></label>
          <div className="flex flex-wrap items-center gap-1 rounded-lg border border-white/[0.08] bg-white/[0.02] p-1">
            {REGION_OPTIONS.map((option) => (
              <button
                key={option}
                type="button"
                onClick={() => setRegion(option)}
                className={`rounded-md px-2.5 py-1 text-[11px] transition ${region === option ? 'bg-acid font-medium text-black' : 'text-slate-400 hover:text-white'}`}
              >
                {option}
              </button>
            ))}
          </div>
          <select
            aria-label="Role category"
            value={roleCategory}
            onChange={(event) => setRoleCategory(event.target.value)}
            className="rounded-lg border border-white/[0.08] bg-transparent px-2.5 py-1.5 text-xs text-slate-300 outline-none focus:border-white/20"
          >
            {ROLE_OPTIONS.map((option) => <option key={option} value={option} className="bg-slate-950">{option}</option>)}
          </select>
          <select
            aria-label="Sort jobs"
            value={sortBy}
            onChange={(event) => setSortBy(event.target.value)}
            className="rounded-lg border border-white/[0.08] bg-transparent px-2.5 py-1.5 text-xs text-slate-300 outline-none focus:border-white/20"
          >
            {SORT_OPTIONS.map((option) => <option key={option.value} value={option.value} className="bg-slate-950">{option.label}</option>)}
          </select>
          <label className="inline-flex cursor-pointer items-center gap-2 text-xs text-slate-400"><input type="checkbox" checked={eligibleOnly} onChange={(event) => setEligibleOnly(event.target.checked)} className="accent-lime-300" /><Filter size={14} /> Eligible only</label>
          <label className="inline-flex cursor-pointer items-center gap-2 text-xs text-slate-400"><input type="checkbox" checked={fresherOnly} onChange={(event) => setFresherOnly(event.target.checked)} className="accent-lime-300" /><Filter size={14} /> Fresher / Intern only</label>
          <label className="inline-flex cursor-pointer items-center gap-2 text-xs text-slate-400"><input type="checkbox" checked={remoteOnly} onChange={(event) => setRemoteOnly(event.target.checked)} className="accent-lime-300" /><Filter size={14} /> Remote only</label>
        </div>
        <div className="mt-3 flex flex-wrap items-center justify-between gap-2">
          <span className="text-xs text-slate-500">{total.toLocaleString()} roles total <span className="mx-1.5 text-slate-700">·</span>{filteredJobs.length} shown</span>
          <button type="button" onClick={() => { setRegion('All Regions'); setRoleCategory('All Roles'); setEligibleOnly(false); setFresherOnly(false); setRemoteOnly(false); setSortBy('match_score'); setSearch('') }} className="text-[11px] text-slate-500 transition hover:text-white">Reset filters</button>
        </div>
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
                  <div className="min-w-0"><div className="flex flex-wrap items-center gap-2"><h2 className="truncate text-base font-semibold text-white">{job.job_title}</h2><span className={`tier-pill ${tierClass(job.match_tier)}`}>{job.match_tier ?? 'Not analyzed'}</span></div><p className="mt-1 text-sm text-slate-400">{job.company_name}</p><div className="mt-3 flex flex-wrap gap-x-4 gap-y-2 text-[11px] text-slate-500"><span className="inline-flex items-center gap-1.5"><MapPin size={13} />{job.location_raw || 'Location not listed'}</span><span className="rounded-md border border-white/[0.08] px-2 py-0.5">{job.source}</span>{job.is_remote && <span className="rounded-md border border-blue-300/15 bg-blue-300/[0.05] px-2 py-0.5 text-blue-200">Remote</span>}{job.is_fresher && <span className="rounded-md border border-lime-300/15 bg-lime-300/[0.05] px-2 py-0.5 text-lime-200">Fresher / Intern</span>}{job.region !== 'Other' && <span className="rounded-md border border-violet-300/15 bg-violet-300/[0.05] px-2 py-0.5 text-violet-200">{job.region}</span>}{job.role_category !== 'Other' && <span className="rounded-md border border-cyan-300/15 bg-cyan-300/[0.05] px-2 py-0.5 text-cyan-200">{job.role_category}</span>}</div></div>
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
