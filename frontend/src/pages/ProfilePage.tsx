import { Check, Code2, FileText, Save } from 'lucide-react'
import { useEffect, useState } from 'react'
import { apiRequest } from '../api/client'
import { ErrorNotice, Loading } from '../components/Feedback'
import type { Profile } from '../types'

function toMarkdown(profile: Profile) {
  return `# Master profile\n\nThis profile is stored as structured data by the JobPilot API. Edit the JSON block below; the Markdown wrapper is for editor context only.\n\n\`\`\`json\n${JSON.stringify(profile, null, 2)}\n\`\`\`\n`
}

function parseProfile(markdown: string): Profile {
  const match = markdown.match(/```json\s*([\s\S]*?)\s*```/i)
  if (!match) throw new Error('Add a fenced ```json block containing the complete profile object.')
  return JSON.parse(match[1]) as Profile
}

export default function ProfilePage() {
  const [markdown, setMarkdown] = useState('')
  const [profile, setProfile] = useState<Profile | null>(null)
  const [loading, setLoading] = useState(true)
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')

  async function loadProfile() {
    setLoading(true); setError('')
    try {
      const data = await apiRequest<Profile>('/profile')
      setProfile(data); setMarkdown(toMarkdown(data))
    } catch (reason) { setError(reason instanceof Error ? reason.message : 'Could not load master profile.') }
    finally { setLoading(false) }
  }
  useEffect(() => { void loadProfile() }, [])

  async function saveProfile() {
    setSaving(true); setError(''); setNotice('')
    try {
      const candidate = parseProfile(markdown)
      const saved = await apiRequest<Profile>('/profile', { method: 'PUT', body: JSON.stringify(candidate) })
      setProfile(saved); setMarkdown(toMarkdown(saved)); setNotice('Master profile saved and activated.')
    } catch (reason) { setError(reason instanceof Error ? reason.message : 'Could not save profile.') }
    finally { setSaving(false) }
  }

  return (
    <div className="page-wrap py-9 sm:py-12">
      <div className="flex flex-wrap items-end justify-between gap-5"><div><p className="eyebrow">Private workspace / source of truth</p><h1 className="page-title mt-2">Master profile</h1><p className="mt-2 text-sm text-slate-400">Verified candidate facts used for matching and document generation.</p></div>{profile && <div className="rounded-xl border border-acid/15 bg-acid/[0.04] px-4 py-3"><p className="inline-flex items-center gap-2 text-xs font-medium text-acid"><Check size={14} /> Active profile</p><p className="mt-1 text-[10px] text-slate-500">{profile.skills.length} skills · {profile.experience.length} roles · {profile.projects.length} projects</p></div>}</div>
      {notice && <p role="status" className="mt-5 rounded-lg border border-acid/15 bg-acid/[0.05] px-4 py-3 text-sm text-acid">{notice}</p>}
      {error && <div className="mt-4"><ErrorNotice message={error} /></div>}
      {loading ? <Loading label="Loading master profile" /> : <div className="mt-7 grid gap-5 xl:grid-cols-[1fr_320px]">
        <section className="panel-card overflow-hidden">
          <div className="flex flex-wrap items-center justify-between gap-3 border-b border-white/[0.07] px-5 py-4"><div className="flex items-center gap-2 text-sm font-medium text-white"><FileText size={16} className="text-acid" /> Profile source editor</div><span className="inline-flex items-center gap-1.5 rounded-md bg-white/[0.04] px-2 py-1 text-[10px] text-slate-500"><Code2 size={12} /> Markdown + JSON</span></div>
          <textarea aria-label="Master profile Markdown editor" spellCheck={false} value={markdown} onChange={(event) => setMarkdown(event.target.value)} className="min-h-[560px] w-full resize-y bg-[#0b1118] px-5 py-5 font-mono text-[12px] leading-6 text-slate-300 outline-none placeholder:text-slate-700 focus:ring-1 focus:ring-inset focus:ring-acid/30" />
          <div className="flex flex-wrap items-center justify-between gap-3 border-t border-white/[0.07] px-5 py-4"><p className="text-[11px] text-slate-600">Save archives the previous active version. API accepts a structured Profile object.</p><button disabled={saving} onClick={() => void saveProfile()} className="button-primary disabled:opacity-50"><Save size={15} /> {saving ? 'Saving…' : 'Save & activate profile'}</button></div>
        </section>
        <aside className="space-y-4">
          <div className="panel-card p-5"><p className="panel-kicker">Verified skills</p><div className="mt-4 flex flex-wrap gap-2">{profile?.skills.map((skill) => <span key={skill} className="skill-tag">{skill}</span>)}</div>{!profile?.skills.length && <p className="mt-3 text-xs text-slate-500">No skills are currently listed.</p>}</div>
          <div className="panel-card p-5"><p className="panel-kicker">Profile sections</p><div className="mt-4 space-y-3">{[['Target roles', profile?.target_roles.length], ['Experience', profile?.experience.length], ['Projects', profile?.projects.length], ['Education', profile?.education.length], ['Certifications', profile?.certifications.length]].map(([label, count]) => <div key={String(label)} className="flex justify-between text-xs"><span className="text-slate-400">{label}</span><span className="text-slate-300">{count}</span></div>)}</div></div>
          <div className="rounded-xl border border-amber-300/10 bg-amber-300/[0.035] p-4 text-[11px] leading-5 text-slate-500">Keep every item factual and verifiable. This profile grounds job scoring, resume tailoring, and outreach generation.</div>
        </aside>
      </div>}
    </div>
  )
}
