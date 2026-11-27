import { AlertCircle, LoaderCircle } from 'lucide-react'

export function Loading({ label = 'Loading data' }: { label?: string }) {
  return <div className="flex items-center gap-3 py-12 text-sm text-slate-400"><LoaderCircle className="animate-spin text-acid" size={18} /> {label}…</div>
}

export function ErrorNotice({ message, onRetry }: { message: string; onRetry?: () => void }) {
  return (
    <div role="alert" className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-red-400/15 bg-red-400/[0.06] px-4 py-3 text-sm text-red-200">
      <span className="flex items-center gap-2"><AlertCircle size={16} /> {message}</span>
      {onRetry && <button className="text-xs font-medium text-red-100 underline underline-offset-4" onClick={onRetry}>Try again</button>}
    </div>
  )
}
