import { ArrowRight, LockKeyhole, X } from 'lucide-react'
import { useState } from 'react'
import type { FormEvent } from 'react'
import { apiRequest } from '../api/client'

interface LoginModalProps {
  open: boolean
  onClose: () => void
  onSuccess: (token: string) => void
}

export default function LoginModal({ open, onClose, onSuccess }: LoginModalProps) {
  const [username, setUsername] = useState('')
  const [password, setPassword] = useState('')
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)

  if (!open) return null

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    setError('')
    setBusy(true)
    try {
      const result = await apiRequest<{ access_token: string }>('/auth/login', {
        method: 'POST',
        body: JSON.stringify({ username, password }),
      })
      onSuccess(result.access_token)
      onClose()
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : 'Login failed.')
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/70 p-4 backdrop-blur-sm" onMouseDown={(event) => { if (event.target === event.currentTarget) onClose() }}>
      <div className="relative w-full max-w-[420px] rounded-2xl border border-white/10 bg-[#111923] p-7 shadow-2xl shadow-black/50 sm:p-9">
        <button aria-label="Close login" onClick={onClose} className="absolute right-5 top-5 rounded-lg p-2 text-slate-500 hover:bg-white/5 hover:text-white"><X size={18} /></button>
        <span className="brand-mark mb-6"><LockKeyhole size={19} /></span>
        <p className="eyebrow">Private workspace</p>
        <h2 className="mt-2 text-2xl font-semibold tracking-tight text-white">Admin sign in</h2>
        <p className="mt-2 text-sm leading-6 text-slate-400">Authenticate to manage matching, approvals, and outreach.</p>
        <form onSubmit={submit} className="mt-7 space-y-4">
          <label className="field-label">Username<input autoComplete="username" required value={username} onChange={(event) => setUsername(event.target.value)} className="field-input" /></label>
          <label className="field-label">Password<input type="password" autoComplete="current-password" required value={password} onChange={(event) => setPassword(event.target.value)} className="field-input" /></label>
          {error && <p role="alert" className="rounded-lg border border-red-400/20 bg-red-400/10 px-3 py-2 text-sm text-red-300">{error}</p>}
          <button disabled={busy} className="button-primary w-full justify-center disabled:cursor-wait disabled:opacity-60">{busy ? 'Signing in…' : 'Continue'} <ArrowRight size={16} /></button>
        </form>
        <p className="mt-5 text-center text-[11px] text-slate-600">Credentials are sent directly to your configured API.</p>
      </div>
    </div>
  )
}
