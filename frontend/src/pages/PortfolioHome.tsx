import {
  ArrowDown,
  ArrowRight,
  ArrowUpRight,
  Check,
  ChevronRight,
  CircleDot,
  GitBranch,
  LockKeyhole,
  Radar,
  ShieldCheck,
  Sparkles,
  Workflow,
} from 'lucide-react'
import { useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { apiRequest } from '../api/client'
import { useAuth } from '../auth'
import { ErrorNotice, Loading } from '../components/Feedback'
import type { PublicStats } from '../types'

const statCards = [
  { key: 'total_jobs_discovered', label: 'Jobs discovered', suffix: '' },
  { key: 'jobs_analyzed', label: 'Eligibility checked', suffix: '' },
  { key: 'eligible_jobs', label: 'Eligible matches', suffix: '' },
] as const

function formatNumber(value: number | null | undefined) {
  return typeof value === 'number' ? value.toLocaleString() : '—'
}

export default function PortfolioHome() {
  const { token, openLogin } = useAuth()
  const [stats, setStats] = useState<PublicStats | null>(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')

  async function loadStats() {
    setLoading(true)
    setError('')
    try {
      setStats(await apiRequest<PublicStats>('/public/stats'))
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : 'Could not load live metrics.')
    } finally {
      setLoading(false)
    }
  }

  useEffect(() => { void loadStats() }, [])

  const maxSource = Math.max(1, ...Object.values(stats?.source_breakdown ?? {}))
  const funnel = stats?.status_funnel ?? {}
  const funnelItems = [
    ['Discovered', funnel.Discovered ?? 0],
    ['Analyzed', funnel.Analyzed ?? 0],
    ['Shortlisted', funnel.Shortlisted ?? 0],
    ['Pending Approval', funnel['Pending Approval'] ?? 0],
    ['Applied', funnel.Applied ?? 0],
  ] as const

  return (
    <>
      <section className="hero-grid relative overflow-hidden">
        <div className="hero-glow" />
        <div className="page-wrap relative grid min-h-[570px] items-center gap-14 py-20 lg:grid-cols-[1.05fr_.95fr] lg:py-24">
          <div className="max-w-[660px]">
            <div className="mb-7 inline-flex items-center gap-2 rounded-full border border-acid/20 bg-acid/[0.06] px-3 py-1.5 text-[11px] font-medium tracking-wide text-acid"><span className="status-pulse" /> AI systems engineering project</div>
            <h1 className="text-[clamp(2.8rem,6.1vw,5.25rem)] font-semibold leading-[1.03] tracking-[-0.06em] text-white">Job search,<br />with <span className="text-acid">intelligence.</span></h1>
            <p className="mt-7 max-w-[570px] text-base leading-7 text-slate-400 sm:text-lg sm:leading-8">JobPilot AI — Autonomous Job Discovery &amp; Eligibility Engine. A transparent, eligibility-first system that finds relevant roles and keeps every application under human control.</p>
            <div className="mt-9 flex flex-wrap items-center gap-3">
              <a href="#live-metrics" className="button-primary">Explore live system <ArrowDown size={16} /></a>
              {token ? <Link to="/jobs" className="button-secondary">Open workspace <ArrowUpRight size={15} /></Link> : <button onClick={openLogin} className="button-secondary"><LockKeyhole size={15} /> Admin login</button>}
            </div>
            <div className="mt-10 flex flex-wrap gap-x-6 gap-y-3 text-[11px] text-slate-500">
              <span className="inline-flex items-center gap-2"><ShieldCheck size={14} className="text-acid" /> Verified-profile grounding</span>
              <span className="inline-flex items-center gap-2"><CircleDot size={13} className="text-acid" /> Human approval gate</span>
              <span className="inline-flex items-center gap-2"><GitBranch size={14} className="text-acid" /> Dual-provider AI routing</span>
            </div>
          </div>

          <div className="relative mx-auto w-full max-w-[520px]">
            <div className="absolute -inset-8 rounded-full bg-acid/[0.045] blur-3xl" />
            <div className="relative rounded-2xl border border-white/[0.09] bg-[#101820]/90 p-5 shadow-2xl shadow-black/30 sm:p-7">
              <div className="flex items-center justify-between border-b border-white/[0.07] pb-4">
                <div><p className="text-xs font-medium text-white">Decision pipeline</p><p className="mt-1 text-[10px] text-slate-500">Structured signal → trusted action</p></div>
                <span className="rounded-md border border-acid/15 bg-acid/[0.06] px-2 py-1 text-[9px] font-semibold uppercase tracking-wider text-acid">Live architecture</span>
              </div>
              <div className="space-y-3 py-5">
                <div className="pipeline-node"><span className="pipeline-icon text-blue-300"><Radar size={17} /></span><span className="min-w-0 flex-1"><b>Deterministic pre-filter</b><small>Experience · location · work mode</small></span><Check className="text-acid" size={15} /></div>
                <div className="pipeline-connector"><span /></div>
                <div className="pipeline-node"><span className="pipeline-icon text-violet-300"><Sparkles size={17} /></span><span className="min-w-0 flex-1"><b>Dual-AI structured analysis</b><small>Gemini 2.5 Flash · OpenRouter fallback</small></span><Check className="text-acid" size={15} /></div>
                <div className="pipeline-connector"><span /></div>
                <div className="pipeline-node"><span className="pipeline-icon text-amber-300"><Workflow size={17} /></span><span className="min-w-0 flex-1"><b>Human-in-the-loop gate</b><small>Review documents · explicit approval</small></span><LockKeyhole className="text-amber-300" size={14} /></div>
              </div>
              <div className="flex items-center justify-between border-t border-white/[0.07] pt-4 text-[10px] text-slate-500"><span>Automation stops before submission</span><span className="inline-flex items-center gap-1.5 text-acid"><span className="status-pulse" /> System ready</span></div>
            </div>
          </div>
        </div>
      </section>

      <section id="live-metrics" className="page-wrap scroll-mt-24 py-20 sm:py-24">
        <div className="section-heading">
          <div><p className="eyebrow">Public system telemetry</p><h2 className="section-title">Live, aggregate metrics.</h2><p className="mt-3 max-w-[570px] text-sm leading-6 text-slate-400">Counts and distributions only. No candidate profile, contact details, job descriptions, or other personal information is exposed here.</p></div>
          <span className="hidden items-center gap-2 rounded-full border border-white/[0.08] px-3 py-2 text-[10px] text-slate-400 sm:inline-flex"><span className="status-pulse" /> PUBLIC API · /stats</span>
        </div>
        {loading ? <Loading label="Fetching public metrics" /> : error ? <ErrorNotice message={error} onRetry={() => void loadStats()} /> : stats && (
          <>
            <div className="mt-9 grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
              {statCards.map(({ key, label }, index) => (
                <div key={key} className="metric-card">
                  <div className="flex items-center justify-between"><span className="metric-kicker">{label}</span><span className={`metric-dot metric-dot-${index}`} /></div>
                  <p className="mt-4 text-[34px] font-semibold tracking-tight text-white">{formatNumber(stats[key])}</p>
                  <p className="mt-1 text-[11px] text-slate-500">{index === 0 ? 'Across connected discovery sources' : index === 1 ? 'Evaluated against active profile' : 'Passed eligibility rules'}</p>
                </div>
              ))}
              <div className="metric-card">
                <div className="flex items-center justify-between"><span className="metric-kicker">Average match score</span><span className="metric-dot metric-dot-3" /></div>
                <p className="mt-4 text-[34px] font-semibold tracking-tight text-white">{stats.average_match_score == null ? '—' : `${stats.average_match_score.toFixed(1)}%`}</p>
                <p className="mt-1 text-[11px] text-slate-500">Across analyzed job matches</p>
              </div>
            </div>
            <div className="mt-4 grid gap-4 lg:grid-cols-[1.15fr_.85fr]">
              <div className="panel-card p-5 sm:p-7">
                <div className="flex items-start justify-between"><div><p className="panel-kicker">Eligibility split</p><h3 className="mt-1 text-base font-semibold text-white">Qualified vs. filtered out</h3></div><ShieldCheck size={18} className="text-acid" /></div>
                <div className="mt-7 flex flex-wrap items-end justify-between gap-5">
                  <div><p className="text-4xl font-semibold tracking-tight text-acid">{formatNumber(stats.eligible_jobs)}</p><p className="mt-1 text-xs text-slate-400">Eligible</p></div>
                  <div className="mb-1 h-2 flex-1 overflow-hidden rounded-full bg-white/[0.07]"><div className="h-full rounded-full bg-acid transition-all" style={{ width: `${stats.eligible_jobs + stats.ineligible_jobs ? stats.eligible_jobs / (stats.eligible_jobs + stats.ineligible_jobs) * 100 : 0}%` }} /></div>
                  <div className="text-right"><p className="text-4xl font-semibold tracking-tight text-red-300">{formatNumber(stats.ineligible_jobs)}</p><p className="mt-1 text-xs text-slate-400">Ineligible</p></div>
                </div>
                <p className="mt-5 text-[11px] text-slate-500">Ineligible roles are withheld from the application shortlist.</p>
              </div>
              <div className="panel-card p-5 sm:p-7">
                <div className="flex items-start justify-between"><div><p className="panel-kicker">Source distribution</p><h3 className="mt-1 text-base font-semibold text-white">Discovery channels</h3></div><Radar size={18} className="text-blue-300" /></div>
                {Object.keys(stats.source_breakdown).length ? <div className="mt-5 space-y-4">{Object.entries(stats.source_breakdown).map(([source, count]) => (
                  <div key={source}><div className="mb-1.5 flex justify-between text-xs"><span className="text-slate-300">{source}</span><span className="text-slate-500">{formatNumber(count)}</span></div><div className="h-1.5 rounded-full bg-white/[0.07]"><div className="h-full rounded-full bg-blue-400/80" style={{ width: `${Math.max(3, count / maxSource * 100)}%` }} /></div></div>
                ))}</div> : <p className="mt-7 text-sm text-slate-500">No source activity yet.</p>}
              </div>
              <div className="panel-card p-5 sm:p-7 lg:col-span-2">
                <div className="flex items-start justify-between"><div><p className="panel-kicker">Application funnel</p><h3 className="mt-1 text-base font-semibold text-white">Human-gated progress</h3></div><Workflow size={18} className="text-violet-300" /></div>
                <div className="mt-6 grid gap-2 sm:grid-cols-2 lg:grid-cols-5">
                  {funnelItems.map(([label, count], index) => <div key={label} className="funnel-stage"><div className="flex items-center justify-between"><span className="text-[10px] font-medium uppercase tracking-wider text-slate-500">0{index + 1}</span>{index < funnelItems.length - 1 && <ChevronRight className="hidden text-slate-700 lg:block" size={14} />}</div><p className="mt-4 text-2xl font-semibold text-white">{formatNumber(count)}</p><p className="mt-1 text-xs text-slate-400">{label}</p></div>)}
                </div>
                <p className="mt-4 text-[11px] text-slate-600">Funnel counts reflect current application states; discovered and analyzed totals are shown above.</p>
              </div>
            </div>
          </>
        )}
      </section>

      <section className="border-y border-white/[0.06] bg-[#0b1118]">
        <div className="page-wrap grid gap-10 py-16 md:grid-cols-[.8fr_1.2fr] md:items-center">
          <div><p className="eyebrow">Built for responsible automation</p><h2 className="section-title mt-3">Speed without surrendering control.</h2><p className="mt-4 text-sm leading-7 text-slate-400">JobPilot reduces repetitive search and screening work while keeping sensitive actions explicit, reviewable, and human-approved.</p>{token ? <Link to="/jobs" className="button-secondary mt-6">Go to workspace <ArrowRight size={15} /></Link> : <button onClick={openLogin} className="button-secondary mt-6">Explore admin workspace <ArrowUpRight size={15} /></button>}</div>
          <div className="grid gap-3 sm:grid-cols-3">
            {[['01', 'Eligibility first', 'Hard constraints are checked before scoring.'], ['02', 'Evidence grounded', 'Structured outputs use verified profile facts.'], ['03', 'Approval required', 'No application is sent autonomously.']].map(([number, title, copy]) => <div key={number} className="value-card"><span className="text-[10px] font-semibold tracking-[.18em] text-acid">{number}</span><h3 className="mt-5 text-sm font-semibold text-white">{title}</h3><p className="mt-2 text-xs leading-5 text-slate-500">{copy}</p></div>)}
          </div>
        </div>
      </section>
    </>
  )
}
